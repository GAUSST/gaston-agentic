"""A Codex Builder that quits without working: prevention, detection and the message."""
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import eng
import live_builder_worker as worker
import model_menu
import serena_tools
import session_store
import token_intelligence as ti

SID = '11111111-1111-4111-8111-111111111111'
REPORT = {'status': 'done', 'questions': [], 'summary': 'Added {braces}', 'changed_files': ['a.py'], 'remaining_risks': []}


class BuilderReportTests(unittest.TestCase):
    def test_reads_the_report_after_ordinary_text(self):
        for text in (json.dumps(REPORT), 'All done.\n\n' + json.dumps(REPORT, indent=2),
                     '```json\n' + json.dumps(REPORT) + '\n```\n'):
            self.assertEqual(eng.builder_report(text, eng.BUILD_SCHEMA), REPORT)

    def test_uses_the_last_complete_report(self):
        early = {**REPORT, 'status': 'blocked'}
        self.assertEqual(eng.builder_report(json.dumps(early) + '\n' + json.dumps(REPORT), eng.BUILD_SCHEMA), REPORT)

    def test_refuses_missing_or_invalid_reports(self):
        for bad in ({k: v for k, v in REPORT.items() if k != 'questions'}, {**REPORT, 'status': 'finished'},
                    {**REPORT, 'changed_files': 'a.py'}, {**REPORT, 'extra': 1}):
            self.assertIsNone(eng.builder_report(json.dumps(bad), eng.BUILD_SCHEMA))
        for text in ('', 'I will start by reading the code.', '{"status": "do'):
            self.assertIsNone(eng.builder_report(text, eng.BUILD_SCHEMA))


class CodexWorkTurnTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.path = self.root / '.agentic/runs/task/build.json'
        self.path.parent.mkdir(parents=True)
        self.store = session_store.Store(self.root)
        self.calls = []

    def run_builder(self, replies, role='build', codes=()):
        """Each reply is the last message Codex leaves; None means it left none."""
        def execute(cmd, log, **kwargs):
            index = len(self.calls)
            self.calls.append((cmd, kwargs))
            if replies[index] is not None:
                Path(cmd[cmd.index('--output-last-message') + 1]).write_text(replies[index], encoding='utf8')
            out = json.dumps({'type': 'thread.started', 'thread_id': SID}) + '\n'
            log.write_text(out, encoding='utf8')
            code = codes[index] if index < len(codes) else 0
            return subprocess.CompletedProcess(cmd, code, stdout=out, stderr='Timed out' if code == 124 else '')
        with patch.object(eng, 'ROOT', self.root), patch.object(eng, 'SESSIONS', self.store), \
             patch.object(eng, 'command_exists', return_value=True), patch.object(eng, 'load_config', return_value={}), \
             patch.object(eng, 'run_process', side_effect=execute), patch.object(eng, 'codex_effort_args', return_value=[]), \
             patch.object(ti, 'snapshot', return_value=None), patch.object(serena_tools, 'codex_args', return_value=[]):
            return eng.codex_structured('work', eng.BUILD_SCHEMA, self.path, 'gpt-6-luna', 'workspace-write', role=role)

    def test_the_format_does_not_constrain_the_work(self):
        self.assertEqual(self.run_builder(['Finished.\n' + json.dumps(REPORT)]), REPORT)
        self.assertEqual(len(self.calls), 1)
        cmd, kwargs = self.calls[0]
        self.assertNotIn('--output-schema', cmd)
        self.assertIn('Progress messages are plain text', kwargs['stdin'])
        self.assertIn('"remaining_risks"', kwargs['stdin'])
        self.assertEqual(json.loads(self.path.read_text(encoding='utf8')), REPORT)

    def test_a_missing_report_is_requested_once_in_the_same_session(self):
        for first in ('I changed a.py.', None):
            with self.subTest(first=first):
                self.calls.clear()
                self.assertEqual(self.run_builder([first, json.dumps(REPORT)]), REPORT)
                self.assertEqual(len(self.calls), 2)
                cmd, kwargs = self.calls[1]
                self.assertIn('--output-schema', cmd)
                self.assertEqual(cmd[cmd.index('resume') + 1], SID)
                self.assertIn('Do not run commands or edit files now', kwargs['stdin'])
                self.assertNotIn('GASTON_LEAD_TOKEN', kwargs['env'])
        # The extra log is not a second Builder attempt in the task metrics.
        self.assertFalse([p for p in self.path.parent.glob('build*.log') if 'report' in p.name])

    def test_a_failed_turn_is_not_asked_for_a_report(self):
        with self.assertRaises(SystemExit):
            self.run_builder([None], codes=(1,))
        self.assertEqual(len(self.calls), 1)

    def test_a_report_that_never_comes_keeps_the_session(self):
        with self.assertRaisesRegex(SystemExit, 'did not report'):
            self.run_builder(['done', None], codes=(0, 124))
        self.assertEqual(self.store.get('codex', 'builder')['id'], SID)
        self.assertFalse(self.path.exists())

    def test_planning_keeps_the_strict_format(self):
        self.run_builder([json.dumps(REPORT)], role='plan')
        self.assertIn('--output-schema', self.calls[0][0])


class StopMessageTests(unittest.TestCase):
    def outcome(self, model, commands, changed=()):
        with tempfile.TemporaryDirectory() as folder:
            rd = Path(folder)
            (rd / 'build.log').write_text('\n'.join(json.dumps(
                {'type': 'item.completed', 'item': {'type': 'command_execution', 'command': c, 'exit_code': 0}}) for c in commands),
                encoding='utf8')
            (rd / 'build.usage.json').write_text(json.dumps({'requested_options': {'model': model}}), encoding='utf8')
            return worker.implementation_outcome(rd, {**REPORT, 'changed_files': list(changed)}, {}, {c: 'x' for c in changed}, [],
                                                 provider='codex', revision=0, attempt='local', elapsed=1)

    def test_counts_only_empty_commands(self):
        result = self.outcome('gpt-6-luna', ["/bin/bash -lc ''", 'bash -c ""', "powershell.exe -Command ''", '',
                                             "/bin/bash -lc 'git status'", "/bin/bash -lc \"echo ''\""])
        self.assertEqual(result['native_log_observations']['events']['command_execution_empty'], 4)
        self.assertIn('(gpt-6-luna) stopped without reporting any change, after running 4 empty commands.', result['developer_message'])
        self.assertIn('Sol', result['developer_message'])

    def test_other_models_are_not_blamed_for_the_luna_problem(self):
        message = self.outcome('gpt-6.2-sol', ["bash -lc 'ls'"])['developer_message']
        self.assertEqual(message, 'The Builder (gpt-6.2-sol) stopped without reporting any change.')

    def test_real_work_has_no_message(self):
        self.assertNotIn('developer_message', self.outcome('gpt-6-luna', ["bash -lc ''"], changed=['a.py']))


class WorkspaceFactsTests(unittest.TestCase):
    def test_names_nested_repositories_only_when_the_root_is_not_one(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            self.assertIn('Work without Git', worker.workspace_facts(root, {}))
            for name in ('backend', 'apps/web'):
                (root / name).mkdir(parents=True)
                subprocess.run(['git', 'init', '-q', str(root / name)], check=True)
            facts = worker.workspace_facts(root, {})
            self.assertIn('Run Git only inside: apps/web, backend.', facts)
            self.assertIn('Serena is optional', facts)
            subprocess.run(['git', 'init', '-q', str(root)], check=True)
            self.assertNotIn('not a Git repository', worker.workspace_facts(root, {}))


class RecommendedBuilderTests(unittest.TestCase):
    def test_sol_is_recommended_and_a_saved_luna_is_kept(self):
        catalog = {'gpt-6-luna': ('low',), 'gpt-6.2-sol': ('low',)}
        self.assertEqual(model_menu.recommended_model('codex', 'builder', catalog=catalog), 'gpt-6.2-sol')
        with patch('builtins.input', return_value=''):
            self.assertEqual(model_menu.pick_model('codex', 'builder', 'gpt-6-luna', catalog=catalog), 'gpt-6-luna')


if __name__ == '__main__':
    unittest.main()
