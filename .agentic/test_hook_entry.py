"""One Codex approval stays valid while signed updates replace the hooks behind it."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import central_update
import native_hooks

ENTRY = Path(native_hooks.__file__).with_name('hook_entry.py')
ENGINE = ('import json, sys\nimport sibling\n'
          'print(json.dumps([sibling.TAG, sys.argv[1:], json.load(sys.stdin)["hook_event_name"]]))\n')


class HookEntryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.home = self.top/'gaston home'
        self.project = self.top/'project'
        (self.project/'.codex').mkdir(parents=True)
        (self.project/'.gaston').mkdir()
        (self.project/'.gaston/project.json').write_text('{}', encoding='utf-8')
        self.config = self.project/'.codex/hooks.json'
        self.old = self.release('v2.7.0', entry=False)
        self.new = self.release('v2.8.0')
        self.next = self.release('v2.9.0')
        environment = patch.dict(os.environ, {'GASTON_GLOBAL_HOME': str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('GASTON_ACTIVE_VERSION', None)
        self.config.write_text(json.dumps({'hooks': {event: [{'hooks': [
            native_hooks.hook_def('codex', event, str(self.old))]}]
            for event in ('SessionStart', 'SessionEnd', 'PreToolUse', 'Stop')}}), encoding='utf-8')

    def release(self, tag, entry=True):
        engine = self.home/'versions'/tag/'gaston_engine'
        engine.mkdir(parents=True)
        files = {'native_hooks.py': ENGINE, 'sibling.py': f'TAG = {tag!r}\n'}
        if entry:
            files['hook_entry.py'] = ENTRY.read_text(encoding='utf-8')
        for name, text in files.items():
            (engine/name).write_bytes(text.encode())
        (engine/'manifest.json').write_text(json.dumps({'release': tag, 'files': {
            '.agentic/' + name: hashlib.sha256(text.encode()).hexdigest() for name, text in files.items()}}),
            encoding='utf-8')
        return engine/'native_hooks.py'

    def switch(self, script):
        """What dev update and its rollback do to the pointer and to this project."""
        manifest = script.with_name('manifest.json').read_bytes()
        self.home.joinpath('current.json').write_text(json.dumps({
            'tag': script.parent.parent.name, 'manifest_sha256': hashlib.sha256(manifest).hexdigest()}),
            encoding='utf-8')
        central_update._refresh_project_hooks(self.project, script, output=lambda _: None)
        return self.config.read_bytes()

    def run_hook(self, event='PreToolUse', **environment):
        command = json.loads(self.config.read_text(encoding='utf-8'))['hooks'][event][0]['hooks'][0]['command']
        args = native_hooks._hook_command_args(command, 'codex')
        return subprocess.run(args, input=json.dumps({'hook_event_name': event}), cwd=self.project, text=True,
                              capture_output=True, env={**os.environ, **environment}, timeout=30)

    def answer(self, **environment):
        result = self.run_hook(**environment)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_an_update_changes_the_hooks_but_not_what_codex_approved(self):
        approved = self.switch(self.new)
        self.assertEqual(self.answer(), ['v2.8.0', ['codex'], 'PreToolUse'])
        self.assertEqual(self.switch(self.next), approved)
        self.assertEqual(self.answer(), ['v2.9.0', ['codex'], 'PreToolUse'])

    def test_rollback_to_a_release_without_the_entry_and_back(self):
        approved = self.switch(self.new)
        self.switch(self.old)
        self.assertIn(b'v2.7.0', self.config.read_bytes())
        self.assertEqual(self.answer()[0], 'v2.7.0')
        self.assertEqual(self.switch(self.new), approved)

    def test_releases_before_the_entry_recognize_its_path(self):
        # v2.7.0 and older retarget and uninstall hooks by this exact shape.
        self.assertRegex(native_hooks.STABLE_HOOK_ENTRY.as_posix(),
                         r'^versions/v\d+\.\d+\.\d+/gaston_engine/native_hooks\.py$')

    def test_an_open_conversation_keeps_the_hooks_it_started_with(self):
        self.switch(self.next)
        self.assertEqual(self.answer(GASTON_ACTIVE_VERSION='v2.8.0')[0], 'v2.8.0')

    def test_a_changed_engine_blocks_tools_but_lets_the_conversation_end(self):
        self.switch(self.new)
        self.new.with_name('sibling.py').write_text('TAG = "changed"\n', encoding='utf-8')
        for environment in ({}, {'GASTON_ACTIVE_VERSION': 'v2.8.0'}):
            refused = self.run_hook(**environment)
            self.assertEqual((refused.returncode, refused.stdout), (2, ''))
            self.assertIn('cannot verify the installed Gaston version', refused.stderr)
        self.assertEqual(self.run_hook('Stop').returncode, 1)

    def test_a_damaged_entry_is_repaired_and_a_link_is_refused(self):
        self.switch(self.new)
        entry = self.home/native_hooks.STABLE_HOOK_ENTRY
        entry.write_text('damaged', encoding='utf-8')
        self.assertEqual(native_hooks.stable_hook_script(self.new), entry)
        self.assertEqual(entry.read_bytes(), ENTRY.read_bytes())
        entry.unlink()
        try:
            entry.symlink_to(self.new)
        except (OSError, NotImplementedError) as exc:
            self.skipTest('Symlinks unavailable: ' + str(exc))
        with self.assertRaisesRegex(OSError, 'Refusing linked'):
            native_hooks.stable_hook_script(self.new)

    def test_an_engine_outside_the_version_store_keeps_its_own_path(self):
        self.assertEqual(native_hooks.stable_hook_script(ENTRY.with_name('native_hooks.py')),
                         ENTRY.with_name('native_hooks.py'))
        self.assertFalse((self.home/native_hooks.STABLE_HOOK_ENTRY).exists())


if __name__ == '__main__':
    unittest.main()
