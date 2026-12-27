"""The developer sees what a running Builder is doing."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import eng
import live_builder_worker
import task_runtime
from builder_activity import Activity


class ActivityTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.run = self.root/'.gaston/runs/task-12345678'
        self.run.mkdir(parents=True)

    def log(self, *events, name='build.log'):
        with (self.run/name).open('a', encoding='utf-8') as out:
            out.writelines((json.dumps(e) if isinstance(e, dict) else e) + '\n' for e in events)

    def codex(self, kind, state='item.completed', **item):
        return {'type': state, 'item': {'type': kind, **item}}

    def claude(self, name, **given):
        return {'type': 'assistant', 'message': {'content': [{'type': 'tool_use', 'name': name, 'input': given}]}}

    def test_nothing_known_repeats_the_stage(self):
        activity = Activity(self.run)
        self.assertEqual(activity.describe('implementing'), 'implementing')
        self.log('plain text', '{broken', {'type': 'turn.started'})
        self.assertEqual(activity.describe('implementing'), 'implementing')
        self.assertEqual(activity.describe('queued_for_builder'), 'queued_for_builder')

    def test_codex(self):
        activity = Activity(self.run)
        self.log(self.codex('command_execution', 'item.started', command="/bin/bash -lc 'API_KEY=secret npm test'"))
        self.assertEqual(activity.describe('implementing'), 'running npm test')
        self.log(self.codex('file_change', status='completed', changes=[{'path': str(self.root/'src/a.py')}, {'path': str(self.root/'src/b.py')}]))
        self.assertEqual(activity.describe('implementing'), 'editing src/b.py, 2 files changed so far')
        self.log(self.codex('file_change', status='failed', changes=[{'path': 'src/c.py'}]))
        self.assertEqual(activity.describe('implementing'), 'editing src/b.py, 2 files changed so far')

    def test_claude(self):
        activity = Activity(self.run)
        self.log(self.claude('Write', file_path=str(self.root/'src/a.py'), content='x'))
        self.assertEqual(activity.describe('implementing'), 'editing src/a.py, 1 file changed so far')
        self.log(self.claude('Bash', command='pytest -q'))
        self.assertEqual(activity.describe('implementing'), 'running pytest -q, 1 file changed so far')

    def test_values_before_a_command_are_not_shown(self):
        activity = Activity(self.run)
        for command in ('TOKEN=abc deploy', 'export TOKEN="a b"; deploy', "A='1' TOKEN=abc deploy"):
            with self.subTest(command=command):
                self.log(self.claude('Bash', command=command))
                self.assertEqual(activity.describe('implementing'), 'running deploy')

    def test_unfinished_line_and_new_attempt(self):
        activity = Activity(self.run)
        line = json.dumps(self.claude('Edit', file_path=str(self.root/'a.py')))
        with (self.run/'build.log').open('w', encoding='utf-8') as out:
            out.write(line[:20])
        self.assertEqual(activity.describe('implementing'), 'implementing')
        with (self.run/'build.log').open('a', encoding='utf-8') as out:
            out.write(line[20:] + '\n')
        self.assertEqual(activity.describe('implementing'), 'editing a.py, 1 file changed so far')

    def test_tests_before_the_work_are_announced(self):
        (self.run/'activity.json').write_text('{"text":"running the tests of api before the work starts"}', encoding='utf-8')
        self.assertEqual(Activity(self.run).describe('queued_for_builder'), 'running the tests of api before the work starts')

    def test_waiting_reports_it(self):
        self.log(self.claude('Bash', command='pytest'))
        (self.run/'state.json').write_text('{"stage":"implementing"}', encoding='utf-8')
        clock = iter(range(0, 10000, 25))
        seen = []
        with patch.object(task_runtime.time, 'monotonic', side_effect=lambda: next(clock)), \
             patch.object(task_runtime.time, 'sleep'), patch.object(task_runtime, 'worker_ownership', return_value=('live', False)):
            task_runtime.wait_worker(self.run, timeout_seconds=200, progress=lambda seconds, text: seen.append(text))
        self.assertEqual(set(seen), {'running pytest'})


class ClaudeStreamTests(unittest.TestCase):
    RESULT = {'type': 'result', 'subtype': 'success', 'structured_output': {'status': 'done'}}

    def test_result_is_found_in_a_stream_or_alone(self):
        stream = '\n'.join(map(json.dumps, ({'type': 'system'}, {'type': 'assistant', 'message': {}}, self.RESULT)))
        self.assertEqual(eng.claude_result(stream), self.RESULT)
        self.assertEqual(eng.claude_result(json.dumps(self.RESULT)), self.RESULT)
        self.assertEqual(eng.claude_result('{"structured_output":{}}'), {'structured_output': {}})
        with self.assertRaises(ValueError):
            eng.claude_result(json.dumps({'type': 'assistant'}))

    def test_the_work_itself_is_not_a_usage_limit(self):
        work = [{'type': 'user', 'message': {'content': 'rate limit exceeded, try again'}},
                {'type': 'assistant', 'message': {'content': [{'type': 'text', 'text': 'I add a rate limit'}]}},
                {'type': 'rate_limit_event', 'rate_limit_info': {'status': 'allowed'}}]
        self.assertEqual(live_builder_worker.provider_messages('\n'.join(map(json.dumps, work))), '')
        stop = {'type': 'result', 'is_error': True, 'result': "You've hit your usage limit"}
        rejected = {'type': 'rate_limit_event', 'rate_limit_info': {'status': 'rejected'}}
        kept = live_builder_worker.provider_messages('\n'.join(map(json.dumps, (*work, stop, rejected))) + '\n[stderr] rate limit')
        self.assertEqual(len(kept.splitlines()), 3)


if __name__ == '__main__':
    unittest.main()
