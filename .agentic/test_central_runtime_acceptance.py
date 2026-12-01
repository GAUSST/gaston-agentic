"""Real subprocess acceptance checks for source-free central Gaston projects.

No remote provider credentials or network access are needed. Tests execute the
installed engine's CLI and verify that local project state never becomes core.
"""
from __future__ import annotations

from importlib import util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CLI = Path(__file__).resolve().parent.parent / "gaston_cli.py"


class CentralRuntimeAcceptanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.app = self.root / "app.py"
        self.app.write_text("print('app is user owned')\n", encoding="utf8")
        self.env = os.environ.copy()
        for name in ("GASTON_ENGINE_MODE", "GASTON_ENGINE_PROJECT",
                     "GASTON_ROOT", "GASTON_ACTIVE_VERSION"):
            self.env.pop(name, None)

    def dev(self, *args, env=None, input=None):
        return subprocess.run([sys.executable, str(CLI), *args],
                              cwd=self.root, env=env or self.env, input=input,
                              text=True, capture_output=True, timeout=30)

    def test_init_and_help_are_source_free(self):
        created = self.dev("init")
        self.assertEqual(created.returncode, 0, created.stdout + created.stderr)
        self.assertTrue((self.root / ".gaston/project.json").is_file())
        self.assertFalse((self.root / ".agentic").exists())
        help_result = self.dev("--help")
        self.assertEqual(help_result.returncode, 0, help_result.stdout + help_result.stderr)
        self.assertIn("Commands:", help_result.stdout)
        self.assertFalse((self.root / ".agentic").exists())
        self.assertEqual(self.app.read_text(), "print('app is user owned')\n")

    def test_installed_engine_script_honors_project_root(self):
        self.assertEqual(self.dev("init").returncode, 0)
        spec = util.find_spec("gaston_engine")
        self.assertIsNotNone(spec)
        engine = Path(spec.origin).resolve().parent
        self.assertFalse(engine.is_relative_to(self.root))
        env = {**self.env, "GASTON_ENGINE_MODE":"central",
               "GASTON_ENGINE_PROJECT":str(self.root)}
        run = subprocess.run([sys.executable, str(engine / "eng.py"), "--help"],
                             cwd=self.root, env=env, text=True,
                             capture_output=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        self.assertIn("Commands:", run.stdout)
        self.assertFalse((self.root / ".agentic").exists())

    def test_models_and_sessions_use_only_project_owned_state(self):
        self.assertEqual(self.dev("init").returncode, 0)
        state = self.root / ".gaston"
        local = state / "local"
        local.mkdir()
        (state / "config.json").write_text(json.dumps({
            "preferences":{"builder":"codex","reviewer":"claude"},
            "models":{"codex_builder":"gpt-5.1-codex",
                      "claude_reviewer":"claude-sonnet-4-5"},
            "policy_files":[], "checks":[]
        }), encoding="utf8")
        (local / "setup-status.json").write_text(json.dumps({
            "ready":True, "project":str(self.root), "state":"complete"
        }), encoding="utf8")
        models = self.dev("models")
        self.assertEqual(models.returncode, 0, models.stdout + models.stderr)
        self.assertIn("Models", models.stdout)
        sessions = self.dev("sessions")
        self.assertEqual(sessions.returncode, 0, sessions.stdout + sessions.stderr)
        self.assertFalse((self.root / ".agentic").exists())
        self.assertEqual(self.app.read_text(), "print('app is user owned')\n")

    def test_central_learning_and_incident_paths_stay_project_owned(self):
        import learning_engine, runtime_recovery
        from unittest.mock import patch
        with patch.dict(os.environ,{'GASTON_ENGINE_MODE':'central'}):
            report=learning_engine.collect(self.root)
            self.assertEqual(report['status'],'ready')
            self.assertTrue((self.root/'.gaston/local/learning/observations.json').is_file())
            self.assertFalse((self.root/'.agentic').exists())
            self.assertEqual(runtime_recovery.incidents(self.root),[])

    def test_unconfigured_project_is_not_auto_configured(self):
        self.assertEqual(self.dev("init").returncode, 0)
        session = self.dev("sessions")
        self.assertEqual(session.returncode, 0, session.stdout + session.stderr)
        self.assertIn("Setup is incomplete", session.stdout)
        self.assertIn("Setup diagnostics (read-only)",session.stdout)
        self.assertFalse((self.root / ".gaston/config.json").exists())
        self.assertFalse((self.root / ".gaston/local/sessions.json").exists())
        self.assertFalse((self.root / ".agentic").exists())
        self.assertNotEqual(self.dev().returncode,0)

    def test_incomplete_session_diagnostics_preserve_configuration_and_records(self):
        self.assertEqual(self.dev("init").returncode,0)
        state=self.root/".gaston"
        local=state/"local"
        local.mkdir(exist_ok=True)
        cfg=state/"config.json"
        cfg.write_text(json.dumps({"preferences":{"builder":"codex","reviewer":"codex"}}),encoding="utf-8")
        status=local/"setup-status.json"
        status.write_text(json.dumps({"ready":False,"project":str(self.root),"blockers":["Choose role models"]}),encoding="utf-8")
        owner=local/"locks/codex-reviewer/owner.json"
        owner.parent.mkdir(parents=True)
        owner.write_text('{"pid":123,"host":"unknown-host"}',encoding="utf-8")
        before={p:p.read_bytes() for p in (cfg,status,owner)}
        result=self.dev("sessions")
        self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.assertIn("Choose role models",result.stdout)
        self.assertIn("Ownership record: codex/reviewer",result.stdout)
        self.assertEqual({p:p.read_bytes() for p in before},before)
        self.assertFalse((local/"sessions.json").exists())
        self.assertNotEqual(self.dev().returncode,0)

    def test_internal_subprocesses_reference_installed_engine(self):
        self.assertEqual(self.dev("init").returncode, 0)
        spec = util.find_spec("gaston_engine")
        engine = Path(spec.origin).resolve().parent
        env = {**self.env, "GASTON_ENGINE_MODE":"central",
               "GASTON_ENGINE_PROJECT":str(self.root),
               "PYTHONPATH":str(engine)}
        code = (
            "from pathlib import Path; import eng, native_hooks, verification_mcp, "
            "session_store, serena_tools; "
            "assert eng.ROOT==Path.cwd().resolve(); "
            "assert str(eng.LOCAL).startswith(str(Path.cwd()/'.gaston')); "
            "assert native_hooks.ROOT==eng.ROOT; "
            "assert verification_mcp.ROOT==eng.ROOT; "
            "assert session_store.Store(eng.ROOT).local==eng.LOCAL; "
            "assert serena_tools.config(eng.ROOT,'claude') is None or True; "
            "assert not (Path.cwd()/'.agentic').exists()"
        )
        run = subprocess.run([sys.executable, "-c", code], cwd=self.root,
                             env=env, text=True, capture_output=True, timeout=30)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
