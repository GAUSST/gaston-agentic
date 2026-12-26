"""A moved, renamed or copied project recovers through dev init, with consent."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import project_move
import workspace_snapshot
from session_store import Store

LEAD = 'aaaaaaaa-1111-4222-8333-bbbbbbbbbbbb'


class ProjectMoveTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        env = patch.dict(os.environ, {'GASTON_ENGINE_MODE': 'central'}); env.start(); self.addCleanup(env.stop)
        self.old = self.base/'shop'; self.new = self.base/'store'
        (self.old/'src').mkdir(parents=True); (self.old/'src/a.py').write_text('A=1')
        store = Store(self.old); store.bind('claude', LEAD, role='reviewer')
        self.local('setup-status.json', project=str(self.old), ready=True)
        self.local('setup-progress.json', schema=1, workspace=str(self.old), state='ready', approvals={'x': True})
        workspace_snapshot.initialize(self.old, [], [])

    def local(self, name, folder=None, **data):
        path = (folder or self.old)/'.gaston/local'/name
        path.parent.mkdir(parents=True, exist_ok=True); path.write_text(json.dumps(data))
        return path

    def init(self, root, answer='', interactive=True):
        output = io.StringIO()
        with patch('builtins.input', return_value=answer), contextlib.redirect_stdout(output):
            project_move.reconcile(root, interactive=interactive)
        return output.getvalue()

    def test_moved_project_keeps_its_conversation_setup_and_baseline(self):
        self.old.rename(self.new)
        with self.assertRaisesRegex(RuntimeError, 'run dev init'):
            Store(self.new).get('claude', 'reviewer')
        shown = self.init(self.new)
        self.assertIn(str(self.old), shown); self.assertIn(str(self.new), shown)
        self.assertEqual(Store(self.new).get('claude', 'reviewer')['id'], LEAD)
        self.assertEqual(set(workspace_snapshot.load(self.new)), {'src/a.py'})
        progress = json.loads((self.new/'.gaston/local/setup-progress.json').read_text())
        self.assertEqual((progress['workspace'], progress['approvals']), (str(self.new), {'x': True}))
        self.assertIsNone(project_move.previous_folder(self.new))
        with patch('builtins.input', side_effect=AssertionError('asked again')):
            project_move.reconcile(self.new, interactive=True)

    def test_refusal_and_unattended_setup_change_nothing(self):
        self.old.rename(self.new)
        def snapshot(): return {p: p.read_bytes() for p in (self.new/'.gaston').rglob('*.json')}
        before = snapshot()
        for options in ({'answer': 'no'}, {'interactive': False}):
            with self.subTest(options), self.assertRaises(RuntimeError):
                self.init(self.new, **options)
            self.assertEqual(snapshot(), before)

    def test_copy_starts_new_conversations_and_leaves_the_original_alone(self):
        lock = self.old/'.gaston/local/locks/claude-reviewer'; lock.mkdir(parents=True)
        (lock/'owner.json').write_text(json.dumps({'pid': os.getpid()}))
        shutil.copytree(self.old, self.new)
        original = (self.old/'.gaston/local/sessions.json').read_bytes()
        self.assertIn('original still exists', self.ask_text())
        copied = Store(self.new)
        self.assertIsNone(copied.get('claude', 'reviewer'))
        self.assertIn(LEAD, json.dumps(copied.load()['archive']))
        self.assertFalse((self.new/'.gaston/local/locks/claude-reviewer').exists())
        self.assertEqual((self.old/'.gaston/local/sessions.json').read_bytes(), original)
        self.assertTrue(lock.is_dir())
        self.assertEqual(Store(self.old).get('claude', 'reviewer')['id'], LEAD)

    def ask_text(self):
        asked = []
        with patch('builtins.input', side_effect=lambda prompt='': asked.append(prompt) or ''), \
             contextlib.redirect_stdout(io.StringIO()):
            project_move.reconcile(self.new, interactive=True)
        return ' '.join(asked)

    def test_a_conversation_that_is_still_running_blocks_setup(self):
        from session_store import process_identity
        marker = Store(self.old).marker('claude', 'reviewer')
        marker.parent.mkdir(parents=True, exist_ok=True)
        child = subprocess.Popen([sys.executable, '-c', 'input()'], stdin=subprocess.PIPE)
        self.addCleanup(child.communicate, b'\n')
        marker.write_text(json.dumps({'root': str(self.old), 'session_id': LEAD, 'started_at': '2020-01-01T00:00:00+00:00',
                                      'native_process': {'pid': child.pid, **process_identity(child.pid)}}))
        self.old.rename(self.new)
        self.init(self.new)
        self.assertTrue(Store(self.new).active('claude', 'reviewer'))

    def test_unrelated_project_in_the_old_folder_does_not_block_a_move(self):
        self.old.rename(self.new); self.old.mkdir()
        self.assertFalse(project_move.is_copy(self.new, str(self.old)))
        self.init(self.new)
        self.assertEqual(Store(self.new).get('claude', 'reviewer')['id'], LEAD)


if __name__ == '__main__':
    unittest.main()
