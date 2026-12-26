"""Guards for work that must not cost extra model calls or repeated context."""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import textwrap
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import backend_runner
import code_quality
import codex_launch
import eng
import orchestration as orch
import session_store
import task_runtime
import test_v36
import verification_mcp as vm

SESSION = '01a2b077-426d-7b61-9aa5-666f7415e280'


def probe(version):
    return {'exit_code': 0, 'stdout': f'codex-cli {version}\n'}


class CodexWaitTests(unittest.TestCase):
    def setUp(self):
        codex_launch.codex_version.cache_clear()
        self.addCleanup(codex_launch.codex_version.cache_clear)

    def test_one_script_cell_outlasts_the_whole_builder_wait(self):
        with patch.object(codex_launch, '_run_codex_probe', return_value=probe('0.180.0')):
            args = codex_launch.builder_wait_args('/project')
        self.assertEqual(args[0], '-c')
        name, value = args[1].split('=')
        self.assertEqual(name, 'features.code_mode.default_exec_yield_time_ms')
        self.assertGreater(int(value), task_runtime.BUILDER_WAIT_SECONDS * 1000)

    def test_versions_that_would_refuse_the_setting_never_receive_it(self):
        for answer in (probe('0.147.9'), probe('0.130.0'), {'exit_code': 0, 'stdout': 'unknown'},
                       {'exit_code': 1, 'stdout': 'codex-cli 0.180.0'}, {'exit_code': None, 'reason': 'cli_unavailable'}):
            with self.subTest(answer=answer), patch.object(codex_launch, '_run_codex_probe', return_value=answer):
                codex_launch.codex_version.cache_clear()
                self.assertEqual(codex_launch.builder_wait_args('/project'), [])


APP_SERVER = '''
import json, pathlib, sys
mode, home = sys.argv[1], pathlib.Path(sys.argv[2])
log = open(home / 'requests.jsonl', 'w')
for line in sys.stdin:
    request = json.loads(line)
    log.write(line); log.flush()
    if 'id' not in request:
        continue
    print(json.dumps({'method': 'thread/status/changed', 'params': {}}), flush=True)
    if mode == 'refuse' and request['method'] == 'thread/inject_items':
        print(json.dumps({'id': request['id'], 'error': {'message': 'unknown method'}}), flush=True)
        continue
    if mode == 'hang' and request['method'] == 'thread/start':
        continue
    if mode == 'exit':
        sys.exit(3)
    result = {'thread': {'id': 'SESSION'}} if request['method'] == 'thread/start' else {}
    if request['method'] == 'thread/inject_items' and mode != 'unsaved':
        folder = home / 'sessions/2026/12/26'; folder.mkdir(parents=True)
        (folder / 'rollout-2026-12-26T00-00-00-SESSION.jsonl').write_text(line)
    print(json.dumps({'id': request['id'], 'result': result}), flush=True)
'''.replace('SESSION', SESSION)


class CodexSessionTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        (self.home / 'server.py').write_text(APP_SERVER, encoding='utf8')

    def create(self, mode, *, supported=True, shim=False):
        command = [sys.executable, str(self.home / 'server.py'), mode, str(self.home)]
        with patch.object(codex_launch, 'supported', return_value=supported), \
                patch.dict(os.environ, {'CODEX_HOME': str(self.home)}), \
                patch.object(codex_launch, 'SESSION_TIMEOUT_SECONDS', 3), \
                patch('platform_compat.prepare_subprocess', return_value=(command, None, shim)) as prepare:
            created = codex_launch.create_session('LEAD ROLE BRIEF é', cwd=self.home, model='gpt-x')
        if prepare.called:
            self.assertEqual(prepare.call_args.args[0], ['codex', 'app-server'])
        return created

    def test_role_instructions_are_saved_without_starting_a_turn(self):
        self.assertEqual(self.create('normal'), SESSION)
        requests = [json.loads(line) for line in (self.home / 'requests.jsonl').read_text(encoding='utf8').splitlines()]
        self.assertEqual([r['method'] for r in requests],
                         ['initialize', 'initialized', 'thread/start', 'thread/inject_items'])
        self.assertEqual(requests[2]['params'], {'cwd': str(self.home), 'model': 'gpt-x'})
        item = requests[3]['params']['items'][0]
        self.assertEqual((item['role'], item['content'][0]['text']), ('developer', 'LEAD ROLE BRIEF é'))

    def test_any_doubt_returns_to_the_ordinary_first_turn(self):
        for mode in ('refuse', 'exit', 'hang', 'unsaved'):
            with self.subTest(mode=mode):
                self.assertIsNone(self.create(mode))
        self.assertIsNone(self.create('normal', supported=False))
        self.assertIsNone(self.create('normal', shim=True))

    def test_enrollment_binds_the_saved_session_once(self):
        entries = {}
        store = SimpleNamespace(
            locked=lambda *a: contextlib.nullcontext(), get=lambda provider, role: entries.get((provider, role)),
            bind=lambda provider, sid, role: entries.__setitem__((provider, role), {'id': sid}))
        with patch.object(eng, 'SESSIONS', store), patch.object(eng, 'lead_runtime_brief', return_value='BRIEF'), \
                patch.object(codex_launch, 'create_session', return_value=SESSION) as create:
            self.assertTrue(eng.create_codex_lead_session('gpt-x'))
            self.assertTrue(eng.create_codex_lead_session('gpt-x'))
        create.assert_called_once()
        self.assertIn('BRIEF', create.call_args.args[0])
        self.assertEqual(entries, {('codex', 'reviewer'): {'id': SESSION}})


class ClaudeLeadCacheTests(unittest.TestCase):
    def environment(self, role, **variables):
        # The lookup also reads the developer's Claude settings. Point it at an empty
        # folder: Windows can't name a home folder once the environment is cleared.
        with tempfile.TemporaryDirectory() as settings, \
                patch.dict(os.environ, {**variables, 'CLAUDE_CONFIG_DIR': settings}, clear=True):
            return eng.claude_role_env(role)

    def test_only_the_waiting_lead_uses_the_longer_cache(self):
        self.assertEqual(self.environment('reviewer').get('ENABLE_PROMPT_CACHING_1H'), '1')
        self.assertNotIn('ENABLE_PROMPT_CACHING_1H', self.environment('builder'))

    def test_a_builder_started_by_the_lead_does_not_inherit_gastons_default(self):
        self.assertNotIn('ENABLE_PROMPT_CACHING_1H', self.environment('builder', **self.environment('reviewer')))
        self.assertEqual(self.environment('builder', ENABLE_PROMPT_CACHING_1H='1')['ENABLE_PROMPT_CACHING_1H'], '1')
        resumed = self.environment('reviewer', **self.environment('reviewer'))
        self.assertNotIn('ENABLE_PROMPT_CACHING_1H', self.environment('builder', **resumed))

    def test_an_explicit_developer_choice_wins(self):
        self.assertEqual(self.environment('reviewer', ENABLE_PROMPT_CACHING_1H='0')['ENABLE_PROMPT_CACHING_1H'], '0')
        for name in ('FORCE_PROMPT_CACHING_5M', 'DISABLE_PROMPT_CACHING', 'DISABLE_PROMPT_CACHING_OPUS'):
            with self.subTest(name=name):
                self.assertNotIn('ENABLE_PROMPT_CACHING_1H', self.environment('reviewer', **{name: '1'}))


class SliceReviewTests(unittest.TestCase):
    """Fewer Lead calls per slice, with the same evidence required."""
    setUp = test_v36.CoordinationTests.setUp
    for _name in ('write', 'call', 'item', 'plan', 'delegate', 'finish_worker'):
        locals()[_name] = getattr(test_v36.CoordinationTests, _name)
    del _name

    def finished_slice(self):
        plan = self.plan(self.item('admin', 'builder', self.source))
        task = self.delegate(plan)['task_id']
        return task, self.finish_worker(task, [self.source, self.source2])

    def review(self, task, **fields):
        return self.call('review_work_slice', task_id=task, review_notes='Read both services',
                         documentation_reviews={}, documentation_gaps=[], **fields)

    def test_wait_names_the_files_and_one_call_accepts_the_reviewed_slice(self):
        task, folder = self.finished_slice()
        finished = {'status': 'ready', 'stage': 'awaiting_lead_review', 'builder_finished': True, 'questions': []}
        with patch('task_runtime.wait_worker', return_value=finished), patch('runtime_recovery.recover', return_value=[]), \
                patch('wait_guard.attach', return_value='a'), patch('wait_guard.finish'):
            waited = vm.wait_for_builder(task)
        self.assertEqual(waited['review']['source_files'], sorted([self.source, self.source2]))
        self.assertIn('review_work_slice', waited['review']['next_step'])
        accepted = self.review(task, code_review={'review_summary': 'Clear responsibilities, correct access rule',
                                                  'reviewed_paths': waited['review']['source_files'], 'findings': []})
        self.assertEqual(accepted['status'], 'pass', accepted)
        saved = orch.read_record(folder / code_quality.RECORD)
        self.assertEqual(set(saved['files']), {self.source, self.source2})
        self.assertTrue(saved['revision_fingerprint'])

    def test_missing_partial_or_negative_reviews_still_block(self):
        task, folder = self.finished_slice()
        self.assertEqual(self.review(task)['status'], 'blocked')
        partial = self.review(task, code_review={'review_summary': 'Read it', 'reviewed_paths': [self.source], 'findings': []})
        self.assertEqual(partial['code_review']['missing_files'], [self.source2])
        for bad in ({'review_summary': 'Read it', 'reviewed_paths': ['other.java'], 'findings': []},
                    {'reviews': {self.source: ' '}, 'findings': []}, {'review_summary': 'x', 'reviewed_paths': [self.source]}):
            with self.subTest(bad=bad):
                self.assertEqual(self.review(task, code_review=bad)['status'], 'blocked')
        found = self.review(task, code_review={'review_summary': 'Access rule is inverted',
                                               'reviewed_paths': [self.source, self.source2], 'findings': ['Inverted rule']})
        self.assertEqual((found['status'], found['code_review']['open_findings']), ('blocked', ['Inverted rule']))
        self.assertNotEqual(orch.read_record(folder / 'state.json')['stage'], 'slice_reviewed')

    def test_a_review_of_older_source_does_not_accept_new_source(self):
        task, _ = self.finished_slice()
        self.call('record_code_review', task_id=task, review_summary='Read both', findings=[],
                  reviewed_paths=[self.source, self.source2])
        self.write(self.source, 'class IdentityService { int changed; }')
        self.assertEqual(self.review(task)['status'], 'blocked')


class ResponseSizeTests(unittest.TestCase):
    GOAL = 'Keep every numbered requirement. ' * 200

    def plan(self):
        return {'status': 'ready', 'plan_id': 'p', 'goal': self.GOAL, 'items': []}

    def test_routine_results_do_not_repeat_the_request(self):
        for name in ('plan_work', 'work_plan_status', 'extend_work_plan'):
            with self.subTest(name=name):
                goal = vm.compact_tool_response(name, self.plan(), {})['goal']
                self.assertLess(len(goal), 450)
                self.assertIn('work_plan_status(detailed=true)', goal)
        for name in ('delegate_to_builder', 'review_work_slice'):
            with self.subTest(name=name):
                self.assertLess(len(vm.compact_tool_response(name, {'work_plan': self.plan()}, {})['work_plan']['goal']), 450)

    def test_final_acceptance_and_detailed_status_keep_the_whole_request(self):
        out = vm.compact_tool_response('prepare_checkpoint_acceptance', {'work_plan': self.plan()}, {})
        self.assertEqual(out['work_plan']['goal'], self.GOAL)
        self.assertEqual(vm.compact_tool_response('work_plan_status', self.plan(), {'detailed': True})['goal'], self.GOAL)

    def test_wait_result_keeps_zeros_and_facts_and_drops_unmeasured_fields(self):
        out = vm.compact_tool_response('wait_for_builder', {
            'status': 'blocked', 'questions': [], 'implementation_outcome': {'classification': 'no_change', 'provider_summary': ''},
            'metrics': {'builder_attempts': 2, 'correction_rounds': 0, 'lead_verification': None,
                        'lead_takeover': False, 'note': 'kept',
                        'provider_usage': {'model_calls': 4, 'tool_calls': None}}}, {})
        self.assertEqual(out['implementation_outcome'], {'classification': 'no_change'})
        self.assertIn('task_metrics', out['metrics'].pop('omitted'))
        self.assertEqual(out['metrics'], {'builder_attempts': 2, 'correction_rounds': 0, 'lead_takeover': False,
                                          'provider_usage': {'model_calls': 4}, 'note': 'kept'})
        self.assertEqual((out['status'], out['questions']), ('blocked', []))


@unittest.skipIf(os.name == 'nt', 'uses a POSIX fixture compiler')
class JavaDiscoveryTests(unittest.TestCase):
    def test_each_jdk_is_asked_once_until_it_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            (home / 'bin').mkdir()
            calls = home / 'calls'

            def install(version, code=0):
                for name in ('java', 'javac'):
                    tool = home / 'bin' / name
                    tool.unlink(missing_ok=True)
                    tool.write_text(textwrap.dedent(f'''\
                        #!/bin/sh
                        echo x >> "{calls}"
                        echo "javac {version}"
                        exit {code}
                        '''), encoding='utf8')
                    tool.chmod(0o755)
            install('17.0.1', code=1)
            self.assertIsNone(backend_runner._jdk_version(home))
            self.assertIsNone(backend_runner._jdk_version(home))
            self.assertEqual(calls.read_text().count('x'), 2, 'a failed start must not be remembered')
            install('21.0.10')
            self.assertEqual([backend_runner._jdk_version(home) for _ in range(3)], [21, 21, 21])
            self.assertEqual(calls.read_text().count('x'), 3)
            install('25.0.1-replacement')
            self.assertEqual(backend_runner._jdk_version(home), 25)


class SlowJavaStartTests(unittest.TestCase):
    """A cold start took over 5 seconds on hosted Windows machines."""

    def discover(self, seconds_needed):
        asked = []

        def start(argv, **options):
            asked.append(argv)
            if options['timeout'] < seconds_needed:
                raise subprocess.TimeoutExpired(argv, options['timeout'])
            return subprocess.CompletedProcess(argv, 0, 'javac 17.0.21', '')

        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder).resolve() / 'jdk'
            (home / 'bin').mkdir(parents=True)
            suffix = '.exe' if os.name == 'nt' else ''
            tools = {name: home / 'bin' / (name + suffix) for name in ('java', 'javac')}
            for tool in tools.values():
                tool.write_bytes(b'')
            with patch.dict(os.environ, {'JAVA_HOME': str(home)}), \
                    patch.object(backend_runner.shutil, 'which', side_effect=lambda name: str(tools[name])), \
                    patch.object(backend_runner.subprocess, 'run', side_effect=start):
                found = [jdk['version'] for jdk in backend_runner.installed_jdks() if jdk['home'] == str(home)]
            return found, sum(argv[0] == str(tools['javac']) for argv in asked)

    def test_slow_first_start_is_still_found(self):
        self.assertEqual(self.discover(seconds_needed=15), ([17], 1))

    def test_jdk_that_never_answers_is_asked_once_per_lookup(self):
        self.assertEqual(self.discover(seconds_needed=float('inf')), ([], 1))


@unittest.skipIf(os.name == 'nt', 'POSIX process groups')
class ProviderExitTests(unittest.TestCase):
    def run_provider(self, store, helper_seconds):
        with store.locked('codex', 'reviewer'):
            process = subprocess.Popen(['/bin/sh', '-c', f'sleep {helper_seconds} & exit 0'],
                                       start_new_session=True)
            self.addCleanup(self.stop_group, process.pid)
            store.record_child(process.pid, isolated_group=True)
            process.wait(timeout=10)

    @staticmethod
    def stop_group(group):
        with contextlib.suppress(OSError):
            os.killpg(group, signal.SIGKILL)

    def test_helper_that_is_still_closing_does_not_block_the_next_step(self):
        with tempfile.TemporaryDirectory() as folder:
            store = session_store.Store(Path(folder))
            self.run_provider(store, 0.5)
            with store.locked('codex', 'reviewer'):
                pass

    def test_helper_that_stays_alive_still_protects_the_session(self):
        with tempfile.TemporaryDirectory() as folder, \
                patch.object(session_store, 'PROVIDER_EXIT_GRACE_SECONDS', 0.2):
            store = session_store.Store(Path(folder))
            self.run_provider(store, 60)
            with self.assertRaisesRegex(RuntimeError, 'active or ownership is uncertain'):
                with store.locked('codex', 'reviewer'):
                    pass


if __name__ == '__main__':
    unittest.main()
