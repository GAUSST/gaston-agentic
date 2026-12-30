"""Acceptance compares tests with those before the work, and the developer decides the rest."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import acceptance_audit
import before_after
import code_quality
import developer_exceptions
import eng
import native_test_runner
import orchestration as orch
import result_formats
import verification_mcp as vm

TASK = 'task-12345678'
GATE = 'native_unit'
CONTRACT = {'argv': ['make', 'test'], 'reports': ['out.xml'], 'timeout_seconds': 600}


def outcomes(**tests):
    return {name: {outcome: 1} for name, outcome in tests.items()}


class AcceptanceCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.folder = self.task(TASK)
        self.plan = {'selected_checks': [{'name': GATE, 'cwd': '.', 'native_contract': CONTRACT}], 'missing_gates': []}

    def task(self, name):
        folder = self.root/'.agentic/runs'/name
        folder.mkdir(parents=True)
        orch.put(folder/'task.json', {'goal': 'Add a price', 'write_scope': ['app.py']})
        orch.put(folder/'build.json', {'changed_files': ['app.py']})
        (self.root/'app.py').write_text('1', encoding='utf-8')
        return folder

    def before(self, tests, folder=None):
        orch.put((folder or self.folder)/before_after.BEFORE,
                 {GATE+':.': {'recorded_at': 1, 'outcomes': tests}})

    def run_checks(self, tests, status=None, **extra):
        """Record a finished run of the whole suite, as the real runner reports it."""
        results = result_formats.Results()
        for name, row in tests.items():
            results.add(name, next(iter(row)))
        name = native_test_runner.save_outcomes(self.root, results)
        status = status or ('fail' if results.failures else 'pass')
        acceptance_audit.record(self.folder, 'native_unit', {
            'status': status, 'native_tests': True, 'network_enforced': True, 'tests': results.total, 'skipped': results.skipped,
            'failures': results.failures, 'outcomes_file': name, **({'reason': 'Tests failed'} if status == 'fail' else {}), **extra},
            parameters={'project': '.', 'native_command': CONTRACT['argv'], 'native_reports': CONTRACT['reports'],
                        'native_timeout': CONTRACT['timeout_seconds']})
        return self.assess()

    def assess(self):
        self.plan.pop('accepted_exceptions', None)
        return acceptance_audit.assess(self.folder, self.plan)[1]


class ClearAnswerTests(AcceptanceCase):
    def test_an_unreadable_declaration_is_named_with_the_expected_format(self):
        (self.root/'gaston-native-tests.json').write_text('{"native_unit":{"argv":["make"],"reports":["o.xml"]}}', encoding='utf-8')
        self.plan = {'selected_checks': [], 'missing_gates': ['native_unit:. (gaston-native-tests.json)']}
        step = self.assess()['next_steps'][0]['set_up']
        self.assertIn('exists but is ignored', step)
        self.assertIn('"checks"', step)

    def test_a_missing_declaration_shows_the_format(self):
        self.plan = {'selected_checks': [], 'missing_gates': ['native_unit:. (gaston-native-tests.json)']}
        step = self.assess()['next_steps'][0]['set_up']
        self.assertIn('Declare the test command', step)
        self.assertIn('timeout_seconds', step)

    def test_a_command_that_ran_no_test_is_not_called_a_failed_test(self):
        summary = self.run_checks({}, status='fail')
        self.assertIn('before any test ran', summary['next_steps'][0]['why'])

    def test_source_review_ignores_changed_configuration_and_names_strangers(self):
        orch.put(self.folder/'build.json', {'changed_files': ['app.py', 'package.json']})
        with patch.object(code_quality.acceptance_audit, 'revision_fingerprint', return_value=None):
            with self.assertRaisesRegex(ValueError, 'Cannot bind review'):
                code_quality.record(self.folder, {'app.py': 'Clear.', 'package.json': 'One script.'}, [])
        with self.assertRaisesRegex(ValueError, 'did not change: other.py'):
            code_quality.record(self.folder, {'app.py': 'Clear.', 'other.py': 'Fine.'}, [])


class ComparisonTests(AcceptanceCase):
    def test_a_test_that_already_failed_does_not_hold_the_work_back(self):
        self.before(outcomes(new='pass', old='fail'))
        summary = self.run_checks(outcomes(new='pass', old='fail'))
        self.assertEqual(summary['status'], 'pass', summary)
        self.assertEqual(summary['test_comparison'][GATE]['already_failing'], ['old'])

    def test_a_new_failure_does(self):
        self.before(outcomes(new='pass', old='fail'))
        summary = self.run_checks(outcomes(new='fail', old='fail'))
        self.assertEqual(summary['status'], 'fail')
        self.assertEqual(summary['test_comparison'][GATE]['new_failures'], ['new'])
        self.assertIn('did not fail before', summary['next_steps'][0]['why'])

    def test_without_an_earlier_run_a_failure_counts(self):
        summary = self.run_checks(outcomes(new='pass', old='fail'))
        self.assertEqual(summary['status'], 'fail')
        self.assertIn('accept_without_check', summary['next_steps'][0]['why'])

    def test_a_crash_is_never_a_known_failure(self):
        self.before(outcomes(new='pass', old='fail'))
        self.assertEqual(self.run_checks(outcomes(new='pass', old='fail'), broken_outside_tests=1)['status'], 'fail')

    def test_a_failure_for_lack_of_docker_excuses_nothing(self):
        self.before(outcomes(a='pass', db='fail'))
        summary = self.run_checks(outcomes(a='pass', db='fail'), docker_allowed=True)
        self.assertEqual(summary['status'], 'fail')
        self.assertEqual(summary['test_comparison'][GATE]['failing_tests'], ['db'])
        self.assertIn('no Docker', summary['next_steps'][0]['why'])
        rows = acceptance_audit.current(self.folder)
        self.assertEqual(developer_exceptions.failing_tests(rows, self.plan, GATE), ['db'])

    def test_only_failures_prove_nothing(self):
        self.before(outcomes(old='fail'))
        self.assertEqual(self.run_checks(outcomes(old='fail'))['status'], 'fail')

    def test_skipped_and_removed_tests_need_a_reason(self):
        self.before(outcomes(a='pass', skipped='pass', removed='pass'))
        summary = self.run_checks(outcomes(a='pass', skipped='skip'))
        self.assertEqual(summary['status'], 'incomplete')
        self.assertEqual(summary['test_comparison'][GATE]['unexplained_tests'], ['removed', 'skipped'])
        self.assertEqual(acceptance_audit.pending_calls(TASK, self.plan, summary), [])
        self.assertEqual(developer_exceptions.outstanding(summary), {GATE: 'some tests no longer run'})
        with self.assertRaises(ValueError):
            before_after.explain(self.root, self.folder, ['a'], 'It still runs')
        before_after.explain(self.root, self.folder, ['removed', 'skipped'], 'The feature was removed as requested')
        self.assertEqual(self.assess()['status'], 'pass')

    def test_tests_that_were_always_skipped_are_fine(self):
        self.before(outcomes(a='pass', later='skip'))
        self.assertEqual(self.run_checks(outcomes(a='pass', later='skip'))['status'], 'pass')

    def test_a_combined_check_compares_with_the_start_of_the_first_task(self):
        first = self.task('task-first-123')
        self.before(outcomes(a='pass', b='pass'), first)
        orch.put(self.folder/'task.json', {'goal': 'x', 'source_tasks': ['task-first-123']})
        self.assertEqual(self.run_checks(outcomes(a='pass'))['test_comparison'][GATE]['unexplained_tests'], ['b'])


class CaptureTests(AcceptanceCase):
    def setUp(self):
        super().setUp()
        self.source = 'one'
        self.runs = 0

        def run(root, kind, project, check, seconds, docker):
            self.runs += 1
            self.docker = docker
            results = result_formats.Results()
            results.add('a', 'pass')
            return {'status': 'pass', 'docker_allowed': docker, 'outcomes_file': native_test_runner.save_outcomes(root, results)}
        for patched in (patch.object(before_after, 'targets', return_value=[(GATE, '.', CONTRACT)]),
                        patch.object(before_after, '_source', side_effect=lambda root: self.source),
                        patch.object(before_after, '_run', side_effect=run)):
            patched.start()
            self.addCleanup(patched.stop)

    def test_a_run_on_the_same_files_is_reused(self):
        self.assertEqual(before_after.capture(self.root, self.folder), [])
        self.assertEqual(before_after.capture(self.root, self.task('task-second-12')), [])
        self.assertEqual(self.runs, 1)
        self.source = 'two'
        third = self.task('task-third-123')
        before_after.capture(self.root, third)
        self.assertEqual(self.runs, 2)
        self.assertEqual(before_after.before(third, GATE, '.')['outcomes'], outcomes(a='pass'))

    def test_a_slow_suite_does_not_delay_the_work(self):
        before_after.remember(self.root, GATE, '.', {'outcomes_file': 'x.json', 'seconds': 900}, 'older')
        notes = before_after.capture(self.root, self.folder)
        self.assertEqual(self.runs, 0)
        self.assertIn('take longer', notes[0])
        # The developer hears that nothing was compared.
        self.assertEqual(before_after.not_recorded(self.folder), notes)

    def test_docker_is_used_where_the_last_checks_needed_it(self):
        before_after.remember(self.root, GATE, '.', {'outcomes_file': 'x.json', 'docker_allowed': True}, 'older')
        before_after.capture(self.root, self.folder)
        self.assertTrue(self.docker)
        self.assertTrue(before_after.before(self.folder, GATE, '.')['access']['docker'])

    def test_the_first_state_is_kept(self):
        before_after.capture(self.root, self.folder)
        self.source = 'changed by the Builder'
        before_after.capture(self.root, self.folder)
        self.assertEqual(self.runs, 1)


class DeveloperDecisionTests(AcceptanceCase):
    """Only the developer's own answer to the exact question counts."""

    def setUp(self):
        super().setUp()
        import token_intelligence as ti
        from session_store import Store
        self.plan = {'selected_checks': [], 'missing_gates': ['web_e2e:.']}
        self.transcript = self.root/'native.jsonl'
        self.clock = 0

        def report(task_id):
            plan = {k: v for k, v in self.plan.items() if k != 'accepted_exceptions'}
            summary = acceptance_audit.assess(self.folder, plan)[1]
            orch.put(self.folder/'verification-plan-lead.json', plan)
            return {'status': 'ready', 'acceptance': summary}
        for patched in (patch.object(vm, 'ROOT', self.root), patch.object(vm, 'LIVE_SERVER', True),
                        patch.object(vm, '_authorized_delegate', return_value=True),
                        patch.object(vm, 'task_acceptance_report', side_effect=report),
                        patch.object(Store, 'get', return_value={'id': '12345678-1234-1234-1234-123456789abc'}),
                        patch.object(ti, '_native_file', return_value=self.transcript),
                        patch.dict(os.environ, {'GASTON_LEAD_PROVIDER': 'codex'})):
            patched.start()
            self.addCleanup(patched.stop)
        self.says('user_message', 'Add a button')

    def says(self, kind, text):
        self.clock += 1
        with self.transcript.open('a', encoding='utf-8') as out:
            out.write(json.dumps({'type': 'event_msg', 'timestamp': str(self.clock), 'payload': {'type': kind, 'message': text}}) + '\n')

    def ask(self, gate='web_e2e:.', reply=None, **extra):
        return vm.accept_without_check(TASK, [gate], 'This site has no browser tests yet', reply, **extra)

    def agree(self, gate='web_e2e:.', reply='yes, fine without', **extra):
        self.says('agent_message', self.ask(gate)['approval_prompt'])
        self.says('user_message', reply)
        return self.ask(gate, reply, **extra)

    def test_accepted_work_still_names_the_missing_check(self):
        self.assertEqual(self.assess()['status'], 'incomplete')
        out = self.agree()
        self.assertEqual((out['status'], out.get('accepted_without')), ('ready', ['Browser tests for this project']), out)
        summary = self.assess()
        self.assertEqual((summary['status'], summary['coverage']), ('pass', 'accepted_with_exceptions'))
        self.assertEqual(summary['accepted_without']['web_e2e:.']['state'], 'not set up')
        self.assertIn('- Browser tests for this project: not set up. You accepted the work without it', eng.acceptance_lines(self.folder, self.plan))

    def test_the_question_stays_readable_on_windows(self):
        with patch('platform_compat.protect_private_path') as protect:
            self.ask()
        self.assertEqual([call.args[0].suffix for call in protect.call_args_list], ['', '.json'])

    def test_nobody_else_can_answer(self):
        question = self.ask()['approval_prompt']
        self.assertEqual(self.ask(reply='yes')['status'], 'blocked')          # Invented reply.
        self.says('user_message', 'yes')
        self.assertEqual(self.ask(reply='yes')['status'], 'blocked')          # The question was never shown.
        question = self.ask()['approval_prompt']
        self.says('agent_message', question)
        self.says('user_message', 'no')
        self.assertEqual(self.ask(reply='no')['status'], 'blocked')           # Refused.
        self.assertEqual(self.assess()['status'], 'incomplete')

    def test_an_answer_covers_only_what_was_asked(self):
        self.plan['missing_gates'].append('native_unit:. (gaston-native-tests.json)')
        out = self.agree()
        self.assertEqual(out['status'], 'ready', out)
        self.assertEqual(self.ask('native_unit:. (gaston-native-tests.json)', 'yes, fine without')['status'], 'blocked')
        self.assertEqual(self.assess()['missing_configured_gates'], ['native_unit:. (gaston-native-tests.json)'])

    def test_a_check_that_is_not_open_cannot_be_waived(self):
        self.assertEqual(self.ask('backend_verify')['status'], 'blocked')

    def test_always_covers_later_tasks_until_asked_again(self):
        self.agree(reply='always', remember=True)
        self.folder = self.task('task-later-123')
        self.assertEqual(self.assess()['status'], 'pass')
        developer_exceptions.forget(self.folder, self.plan, ['web_e2e:.'])
        self.assertEqual(self.assess()['status'], 'incomplete')

    def test_without_always_the_next_task_asks_again(self):
        self.agree()
        self.folder = self.task('task-later-123')
        self.assertEqual(self.assess()['status'], 'incomplete')

    def test_an_accepted_failure_does_not_cover_another_one(self):
        self.plan = {'selected_checks': [{'name': GATE, 'cwd': '.', 'native_contract': CONTRACT}], 'missing_gates': []}
        self.run_checks(outcomes(a='pass', b='fail'))
        self.assertIn('(b)', self.ask(GATE)['approval_prompt'])
        out = self.agree(GATE)
        self.assertEqual(out['status'], 'ready', out)
        self.assertEqual(self.assess()['status'], 'pass')
        self.assertEqual(self.run_checks(outcomes(a='fail', b='fail'))['status'], 'fail')


class SummaryTests(AcceptanceCase):
    def test_the_summary_shows_recorded_checks(self):
        self.before(outcomes(a='pass', old='fail'))
        self.run_checks(outcomes(a='pass', old='fail', later='skip'))
        self.assertEqual(eng.acceptance_lines(self.folder, self.plan), [
            '**Checks:** 1 passed', '- Automated tests for this project: passed, 3 tests (1 skipped)',
            '  - Already failing before this work: old'])

    def test_the_summary_says_what_is_open(self):
        self.before(outcomes(a='pass', b='pass'))
        self.run_checks(outcomes(a='pass'))
        self.assertEqual(eng.acceptance_lines(self.folder, self.plan), [
            '**Checks:** 0 passed, 1 open', '- Automated tests for this project: some tests no longer run',
            '  - Passed before this work and no longer run: b'])

    def test_written_summary_no_longer_denies_the_tests(self):
        orch.put(self.folder/'verification-plan-lead.json', self.plan)
        orch.put(self.folder/'state.json', {'stage': 'ready_for_human_release_review'})
        self.run_checks(outcomes(a='pass'))
        text = eng.make_summary(self.folder)
        self.assertIn('**Checks:** 1 passed', text)
        self.assertNotIn('no completed test evidence', text)


if __name__ == '__main__':
    unittest.main()
