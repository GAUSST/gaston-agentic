"""Offline signed-payload staging, activation and rollback safety tests."""
from __future__ import annotations

from importlib import metadata
import hashlib
import io
from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import central_update
import gaston_cli


def candidate(tag="v7.8.9"):
    files = {
        ".agentic/__init__.py": b"# package\n",
        ".agentic/eng.py": b"# engine\n",
        "gaston_cli.py": b"def main():\n    return 57\n",
        "AGENTS.md": b"Source-checkout maintainer fixture\n",
        "CLAUDE.md": b"Source-checkout provider fixture\n"
    }
    manifest = {
        "version":1, "release":tag, "build":tag[1:],
        "files":{key:hashlib.sha256(value).hexdigest() for key,value in files.items()}
    }
    data = json.dumps(manifest, sort_keys=True).encode()
    return manifest, {**{name:(blob,0o644) for name,blob in files.items()},
                      ".agentic/manifest.json":(data,0o644)}


class CentralUpdaterTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()

    def test_stage_activate_and_dispatch_real_global_pointer(self):
        manifest, payload = candidate()
        target = central_update.stage_verified_release(self.root, "v7.8.9", payload, manifest)
        identity = hashlib.sha256(payload[".agentic/manifest.json"][0]).hexdigest()
        central_update.activate(self.root, "v7.8.9", expected_manifest_sha256=identity)
        self.assertEqual(central_update.active_path(self.root), target)
        with patch.dict(os.environ, {"GASTON_GLOBAL_HOME":str(self.root)}, clear=False):
            os.environ.pop("GASTON_ACTIVE_VERSION", None)
            self.assertEqual(gaston_cli._managed_bootstrap(), 57)
        self.assertTrue((target / "gaston_engine/eng.py").is_file())
        for document in ("AGENTS.md","CLAUDE.md"):
            self.assertFalse((target/document).exists())
            self.assertFalse((target/"gaston_engine"/document).exists())

    def test_corrupt_engine_fails_closed(self):
        manifest, payload = candidate()
        target=central_update.stage_verified_release(self.root, "v7.8.9", payload, manifest)
        central_update.activate(self.root,"v7.8.9",
             expected_manifest_sha256=hashlib.sha256(payload[".agentic/manifest.json"][0]).hexdigest())
        (target/"gaston_engine/eng.py").write_text("tampered")
        with patch.dict(os.environ, {"GASTON_GLOBAL_HOME":str(self.root)}, clear=False):
            os.environ.pop("GASTON_ACTIVE_VERSION", None)
            with self.assertRaises(RuntimeError):
                gaston_cli._managed_bootstrap()

    def test_refuses_unsafe_archive_paths(self):
        manifest,payload=candidate()
        manifest["files"][".agentic/../../escape.py"]="0"*64
        payload[".agentic/../../escape.py"]=(b"fake",0o644)
        with self.assertRaises(central_update.CentralUpdateError):
            central_update.stage_verified_release(self.root,"v7.8.9",payload,manifest)
        self.assertFalse((self.root/"escape.py").exists())

    def test_installed_version_is_reused_only_when_it_matches_the_release(self):
        manifest,payload=candidate()
        def stage():
            return central_update.stage_verified_release(self.root,"v7.8.9",payload,manifest)
        target=stage()
        engine=target/"gaston_engine/eng.py"
        written=engine.stat().st_mtime_ns
        cache=target/"gaston_engine/__pycache__"
        cache.mkdir()
        (cache/"eng.cpython-311.pyc").write_bytes(b"written by Python when the engine ran")
        self.assertEqual(stage(),target)
        self.assertEqual(engine.stat().st_mtime_ns,written)
        original=engine.read_bytes()
        def modified(): engine.write_bytes(b"tampered")
        def missing(): engine.unlink()
        def unexpected(): (target/"gaston_engine/json.py").write_bytes(b"")
        for change in (modified,missing,unexpected):
            with self.subTest(change=change.__name__):
                change()
                before=sorted((p,p.read_bytes()) for p in target.rglob("*") if p.is_file())
                with self.assertRaisesRegex(central_update.CentralUpdateError,"differ from the signed release"):
                    stage()
                self.assertEqual(sorted((p,p.read_bytes()) for p in target.rglob("*") if p.is_file()),before)
                engine.write_bytes(original)
                (target/"gaston_engine/json.py").unlink(missing_ok=True)
        self.assertEqual(list((self.root/"versions").iterdir()),[target])

    def test_update_again_after_rollback(self):
        releases={}
        def update(tag):
            manifest,payload=releases.setdefault(tag,candidate(tag))
            with patch("updater.latest",return_value={"tag":tag}), \
                 patch("updater.signed_release_commit",return_value="a"*40), \
                 patch("updater._download",return_value=b"archive"), \
                 patch("updater._validate_candidate",return_value=(manifest,payload)):
                self.assertEqual(central_update.command([],confirm=lambda _:""),0)
        def rollback(tag):
            self.assertEqual(central_update.command(["--rollback"],confirm=lambda _:"ROLLBACK "+tag),0)
        def active():
            return central_update.active_path(self.root).name
        with patch.dict(os.environ,{"GASTON_GLOBAL_HOME":str(self.root)}), \
             patch("importlib.metadata.version",return_value="7.7.0"):
            update("v7.8.0")
            rollback("v7.7.0")
            self.assertFalse(central_update.pointer_file(self.root).exists())
            update("v7.8.0")
            update("v7.9.0")
            rollback("v7.8.0")
            update("v7.9.0")
            self.assertEqual(active(),"v7.9.0")
            rollback("v7.8.0")
            self.assertEqual(active(),"v7.8.0")

    def test_only_a_newer_published_release_is_reported(self):
        with patch("central_update.current_version", return_value="v1.6.12"), \
             patch("updater.latest", return_value={"tag": "v1.6.13"}):
            self.assertEqual(central_update.newer_release(), ("v1.6.13", "v1.6.12"))
        with patch("central_update.current_version", return_value="v1.6.13"), \
             patch("updater.latest", return_value={"tag": "v1.6.13"}):
            self.assertIsNone(central_update.newer_release())
        with patch("updater.latest", side_effect=RuntimeError("offline")):
            self.assertIsNone(central_update.newer_release())

    def test_a_slow_update_check_never_holds_setup_back(self):
        import threading
        answer = threading.Event()
        done = threading.Event()

        def slow():
            answer.wait(10)
            done.set()
            return ("v9.0.0", "v1.0.0")

        with patch("central_update.newer_release", side_effect=slow):
            result = central_update.check_in_background()
            self.assertIsNone(result())
            answer.set()
            self.assertTrue(done.wait(10))
            for _ in range(100):
                if result():
                    break
                threading.Event().wait(.02)
        self.assertEqual(result(), ("v9.0.0", "v1.0.0"))

    def test_global_update_authenticates_through_signed_archive_activation(self):
        import updater
        import zipfile
        from test_updater import ReleaseKey, signed_tag
        from urllib.error import HTTPError
        from unittest.mock import MagicMock
        tag = "v7.8.9"
        manifest, payload = candidate(tag)
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w") as bundle:
            for rel, (data, _) in payload.items():
                bundle.writestr("release/" + rel, data)
        prefix = "https://api.github.com/repos/GAUSST/gaston-agentic/"
        sha, signed_sha = "a"*40, "b"*40
        key = ReleaseKey("release")
        responses = {
            prefix+"releases/latest": {"tag_name":tag, "published_at":"2026-12-01T00:00:00Z"},
            prefix+"git/ref/tags/"+tag: {"object":{"type":"tag","sha":signed_sha}},
            prefix+"git/tags/"+signed_sha: signed_tag(key, tag, sha),
            prefix+"zipball/"+sha: archive.getvalue(),
        }
        seen = []
        def open_request(request, **kwargs):
            url = request.full_url
            seen.append(url)
            if request.get_header("Authorization") != "Bearer fixture_token":
                raise HTTPError(url, 403, "rate limit exceeded", {"X-RateLimit-Remaining":"0"}, io.BytesIO())
            value = responses[url]
            data = value if isinstance(value, bytes) else json.dumps(value).encode()
            response = MagicMock()
            response.__enter__.return_value = response
            response.geturl.return_value = url
            response.headers = {}
            response.read.return_value = data
            return response
        with patch.dict(os.environ, {"GASTON_GLOBAL_HOME":str(self.root)}), \
             patch("importlib.metadata.version", return_value="2.3.7"), \
             patch.object(updater, "_github_token", return_value="fixture_token"), \
             patch.object(updater, "TRUSTED_RELEASE_KEYS", key.trusted()), \
             patch.object(updater, "build_opener") as build, \
             patch("central_update._refresh_project_hooks"):
            build.return_value.open.side_effect = open_request
            prompts = []
            self.assertEqual(central_update.command([], confirm=lambda q: prompts.append(q) or "n"), 0)
            self.assertFalse(central_update.pointer_file(self.root).exists())
            self.assertEqual(seen, list(responses))
            seen.clear()
            self.assertEqual(central_update.command([], confirm=lambda q: prompts.append(q) or ""), 0)
            self.assertEqual(seen, list(responses))
            self.assertEqual(len(prompts), 2)
            self.assertEqual(central_update.active_path(self.root), self.root / "versions" / tag)

            # A newer release from an untrusted key changes nothing, and rolling
            # back stays available because it only uses installed versions.
            newer = "v7.9.0"
            responses[prefix+"releases/latest"] = {"tag_name":newer, "published_at":"2026-12-02T00:00:00Z"}
            responses[prefix+"git/ref/tags/"+newer] = {"object":{"type":"tag","sha":signed_sha}}
            responses[prefix+"git/tags/"+signed_sha] = signed_tag(ReleaseKey("someone else"), newer, sha)
            seen.clear()
            with self.assertRaisesRegex(updater.UpdateError, "not a Gaston release key"):
                central_update.command([], confirm=lambda _: self.fail("unexpected prompt"))
            self.assertNotIn(prefix+"zipball/"+sha, seen)
            self.assertEqual(central_update.active_path(self.root), self.root / "versions" / tag)
            self.assertEqual(central_update.command(
                ["--rollback"], confirm=lambda _: "ROLLBACK v2.3.7"), 0)
            self.assertFalse(central_update.pointer_file(self.root).exists())

    def test_global_update_default_yes_and_no(self):
        manifest, payload = candidate()
        for answer in ("n", ""):
            prompts = []
            def confirm(prompt):
                prompts.append(prompt)
                return answer
            with patch.dict(os.environ, {"GASTON_GLOBAL_HOME":str(self.root)}), \
                 patch("updater.latest", return_value={"tag":"v7.8.9"}), \
                 patch("updater.signed_release_commit", return_value="a"*40), \
                 patch("updater._download", return_value=b"archive"), \
                 patch("updater._validate_candidate", return_value=(manifest,payload)), \
                 patch("central_update._refresh_project_hooks") as refresh:
                # Simulate redirected Windows stdout on every OS. Strict
                # encoding catches unsupported CLI glyphs before activation.
                with io.TextIOWrapper(io.BytesIO(), encoding="cp1252", errors="strict") as console:
                    with redirect_stdout(console):
                        self.assertEqual(central_update.command(
                            [], root=self.root, confirm=confirm
                        ), 0)
                    console.flush()
                    self.assertIn(b" to v7.8.9", console.buffer.getvalue())
            self.assertEqual(len(prompts), 1)
            self.assertIn("[default: Yes]", prompts[0])
            self.assertEqual(central_update.pointer_file(self.root).exists(), answer == "")
            if answer == "":
                self.assertEqual(refresh.call_args.args[0], self.root)
                self.assertEqual(
                    refresh.call_args.args[1],
                    self.root / "versions/v7.8.9/gaston_engine/native_hooks.py"
                )
            else:
                refresh.assert_not_called()

    def test_current_global_update_never_prompts_and_repairs_hooks(self):
        script = self.root / "gaston_engine/native_hooks.py"
        script.parent.mkdir(parents=True)
        script.write_text("# active hooks", encoding="utf-8")
        with patch.dict(os.environ, {"GASTON_GLOBAL_HOME":str(self.root)}), \
             patch("updater.latest", return_value={"tag":"v"+metadata.version("gaston-agentic-cli")}), \
             patch("central_update._current_hook_script", return_value=script), \
             patch("central_update._refresh_project_hooks") as refresh:
            self.assertEqual(central_update.command(
                [], root=self.root,
                confirm=lambda _: self.fail("unexpected prompt")
            ), 0)
        refresh.assert_called_once()
        self.assertEqual(refresh.call_args.args, (self.root, script))

    def test_update_keeps_project_files_and_does_not_scan_project_state(self):
        project = self.root / "project"
        global_home = self.root / "global"
        (project / ".gaston").mkdir(parents=True)
        marker = project / ".gaston/project.json"
        marker.write_text('{"schema":1,"kind":"gaston-project"}', encoding="utf-8")
        legacy = project / ".agentic"
        legacy.mkdir()
        legacy_file = legacy / "launcher.py"
        legacy_file.write_text("keep legacy installed files", encoding="utf-8")
        local = project / ".gaston/local/playwright-tests/node_modules/.bin"
        local.mkdir(parents=True)
        outside = self.root / "playwright-core-target"
        outside.write_text("target remains unchanged", encoding="utf-8")
        link = local / "playwright-core"
        try:
            link.symlink_to(outside)
        except (OSError, NotImplementedError) as exc:
            self.skipTest("Symlinks unavailable: " + str(exc))
        manifest, payload = candidate()
        output = []
        with patch.dict(os.environ, {"GASTON_GLOBAL_HOME":str(global_home)}), \
             patch("updater.latest", return_value={"tag":"v7.8.9"}), \
             patch("updater.signed_release_commit", return_value="a"*40), \
             patch("updater._download", return_value=b"archive"), \
             patch("updater._validate_candidate", return_value=(manifest,payload)), \
             patch("central_update._refresh_project_hooks") as refresh:
            self.assertEqual(central_update.command(
                [], root=project, confirm=lambda _: "", output=output.append
            ), 0)
        self.assertTrue(legacy_file.is_file())
        self.assertEqual(legacy_file.read_text(encoding="utf-8"), "keep legacy installed files")
        self.assertEqual(marker.read_text(encoding="utf-8"), '{"schema":1,"kind":"gaston-project"}')
        self.assertTrue(link.is_symlink())
        self.assertEqual(link.resolve(strict=True), outside)
        self.assertEqual(outside.read_text(encoding="utf-8"), "target remains unchanged")
        refresh.assert_called_once()

    def test_project_hook_refresh_retargets_only_managed_claude_and_codex_hooks(self):
        import native_hooks
        project = self.root / "project"
        (project / ".gaston").mkdir(parents=True)
        (project / ".gaston/project.json").write_text("{}", encoding="utf-8")
        global_home = self.root / "global"
        old = global_home / "versions/v1.6.8/gaston_engine/native_hooks.py"
        current = global_home / "versions/v7.8.9/gaston_engine/native_hooks.py"
        base = global_home / "bootstrap/site-packages/gaston_engine/native_hooks.py"
        for path in (old, current, base):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# hook fixture", encoding="utf-8")

        events = ("SessionStart", "SessionEnd", "PreToolUse", "Stop")
        configs = {}
        for provider, relative in (
            ("claude", Path(".claude") / "settings.local.json"),
            ("codex", Path(".codex") / "hooks.json"),
        ):
            path = project / relative
            path.parent.mkdir(parents=True)
            hooks = {
                event: [{"hooks": [native_hooks.hook_def(provider, event, str(old))]}]
                for event in events
            }
            hooks["SessionStart"].append({
                "hooks": [{"type": "command", "command": "unrelated-provider-hook"}]
            })
            path.write_text(json.dumps({"hooks": hooks}), encoding="utf-8")
            configs[provider] = path

        class Distribution:
            def locate_file(self, name):
                if name != "gaston_engine/native_hooks.py":
                    raise AssertionError(name)
                return base

        output = []
        previous_mode = os.environ.get("GASTON_ENGINE_MODE")
        previous_project = os.environ.get("GASTON_ENGINE_PROJECT")
        with patch.dict(os.environ, {"GASTON_GLOBAL_HOME":str(global_home)}), \
             patch("importlib.metadata.distribution", return_value=Distribution()):
            refreshed = central_update._refresh_project_hooks(
                project, current, output=output.append
            )
        self.assertEqual(refreshed, {"claude": True, "codex": True})
        self.assertEqual(os.environ.get("GASTON_ENGINE_MODE"), previous_mode)
        self.assertEqual(os.environ.get("GASTON_ENGINE_PROJECT"), previous_project)
        for provider, path in configs.items():
            data = json.loads(path.read_text(encoding="utf-8"))["hooks"]
            for event in events:
                commands = [
                    hook["command"]
                    for group in data[event]
                    for hook in group.get("hooks", [])
                    if hook.get("type") == "command"
                ]
                managed = [
                    command for command in commands
                    if (lambda args: len(args) == 3 and args[-1] == provider)(
                        native_hooks._hook_command_args(command, provider)
                    )
                ]
                self.assertEqual(len(managed), 1, (provider, event, commands))
                self.assertEqual(
                    Path(native_hooks._hook_command_args(managed[0], provider)[1]),
                    current
                )
            self.assertIn("unrelated-provider-hook", [
                hook.get("command")
                for group in data["SessionStart"]
                for hook in group.get("hooks", [])
            ])

    def test_check_only_flag_is_not_a_supported_update_mode(self):
        with self.assertRaises(SystemExit) as raised:
            central_update.command(["--check"])
        self.assertEqual(raised.exception.code, 2)

    def test_rollback_to_base_keeps_global_tool_installation(self):
        manifest,payload=candidate()
        central_update.stage_verified_release(self.root,"v7.8.9",payload,manifest)
        central_update.activate(self.root,"v7.8.9",
             expected_manifest_sha256=hashlib.sha256(payload[".agentic/manifest.json"][0]).hexdigest())
        pointer=central_update.pointer_file(self.root)
        state=json.loads(pointer.read_text())
        previous="v"+metadata.version("gaston-agentic-cli")
        state["previous"]=previous
        pointer.write_text(json.dumps(state))
        with patch.dict(os.environ, {"GASTON_GLOBAL_HOME":str(self.root)}):
            output=[]
            result=central_update.command(["--rollback"],
                  confirm=lambda prompt:"ROLLBACK "+previous,output=output.append)
        self.assertEqual(result,0)
        self.assertFalse(pointer.exists())
        self.assertTrue((self.root/"versions/v7.8.9/gaston_engine/eng.py").exists())


if __name__ == "__main__":
    unittest.main()
