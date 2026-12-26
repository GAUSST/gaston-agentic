"""Gaston's guards follow a registered conversation into project subfolders."""
import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import native_hooks as hooks

SID = 'aaaaaaaa-1111-4222-8333-bbbbbbbbbbbb'


class HookWorkspaceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base/'app'
        for folder in ('app/backend/src', 'app/.claude/worktrees/agent-1', 'app-copy/backend'):
            (self.base/folder).mkdir(parents=True)
        stack = contextlib.ExitStack(); self.addCleanup(stack.close)
        stack.enter_context(patch.dict(os.environ, {'GASTON_ENGINE_MODE': 'central'}))
        os.environ.pop('GASTON_SESSION_LEASE', None); os.environ.pop('GASTON_BUILDER_TASK_ID', None)
        stack.enter_context(patch.object(hooks, 'ROOT', self.root))
        stack.enter_context(patch.object(hooks, 'LOCAL', self.root/'.gaston/local/native-hooks'))
        stack.enter_context(patch.object(hooks, 'REGISTRY', self.root/'.gaston/local/sessions.json'))
        self.errors = stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
        from session_store import Store
        self.store = Store(self.root)
        self.bind('reviewer')

    def bind(self, role):
        other = 'builder' if role == 'reviewer' else 'reviewer'
        state = self.root/'.gaston'; state.mkdir(exist_ok=True)
        (state/'config.json').write_text(json.dumps({'preferences': {role: 'claude', other: 'codex'}}))
        (state/'local/sessions.json').unlink(missing_ok=True)
        self.store.bind('claude', SID, status='ready', role=role)

    def event(self, folder, target, **changes):
        return {'hook_event_name': 'PreToolUse', 'session_id': SID, 'cwd': str(folder), 'tool_name': 'Write',
                'tool_input': {'file_path': str(target), 'content': 'x'}, **changes}

    def assert_blocked(self, event):
        with self.assertRaises(SystemExit) as caught:
            hooks.receive('claude', event)
        self.assertEqual(caught.exception.code, 2)

    def test_private_state_stays_protected_in_every_project_folder(self):
        for role in ('reviewer', 'builder'):
            self.bind(role)
            for folder in (self.root, self.root/'backend', self.root/'backend/src'):
                for target in (self.root/'.gaston/config.json', self.root/'.env'):
                    with self.subTest(role=role, folder=folder.name, target=target.name):
                        self.assertEqual(hooks.registered_role('claude', self.event(folder, target)), role)
                        self.assert_blocked(self.event(folder, target))
                hooks.receive('claude', self.event(folder, self.root/'backend/src/A.java'))

    def test_relative_paths_are_read_from_the_reported_folder(self):
        self.bind('builder')
        self.assert_blocked(self.event(self.root/'backend', '../.gaston/config.json'))
        self.assert_blocked(self.event(self.root/'backend', '../../outside.txt'))
        hooks.receive('claude', self.event(self.root/'backend', 'src/A.java'))
        hooks.receive('claude', self.event(self.root/'backend/src', '../pom.xml'))

    @unittest.skipIf(os.name == 'nt', 'Creating links needs extra Windows rights')
    def test_linked_project_folder_is_the_same_project(self):
        (self.base/'link').symlink_to(self.root)
        self.assertEqual(hooks.registered_role('claude', self.event(self.base/'link/backend', 'x')), 'reviewer')

    def test_other_folders_and_conversations_are_not_managed(self):
        private = self.root/'.gaston/config.json'
        for folder in (self.base/'app-copy', self.base/'app-copy/backend', self.base, self.root/'.claude/worktrees/agent-1'):
            with self.subTest(folder=folder):
                self.assertIsNone(hooks.registered_role('claude', self.event(folder, private)))
        other = self.event(self.root/'backend', private, session_id='cccccccc-1111-4222-8333-dddddddddddd')
        self.assertIsNone(hooks.registered_role('claude', other))
        self.assertIsNone(hooks.registered_role('claude', self.event(self.root, private, cwd=None)))

    def test_finishing_in_a_subfolder_closes_the_activity_record(self):
        self.assertEqual(hooks.receive('claude', {'hook_event_name': 'SessionStart', 'session_id': SID, 'cwd': str(self.root)}), 'registered')
        self.assertTrue(hooks.active_file('claude', 'reviewer').is_file())
        self.assertEqual(hooks.receive('claude', {'hook_event_name': 'SessionEnd', 'session_id': SID, 'cwd': str(self.root/'backend')}), 'closed')
        self.assertFalse(hooks.active_file('claude', 'reviewer').exists())


if __name__ == '__main__':
    unittest.main()
