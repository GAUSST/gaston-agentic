"""Work is only accepted when nothing is left open without a decision."""
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import acceptance_audit
import completion
import eng
import housekeeping
import live_builder_worker
import orchestration as orch
import test_model_call_savings
import verification_mcp as vm
from project_layout import project_state

TASK = 'completion-task-1'


class Project(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='gaston completion ')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()/'project'
        self.root.mkdir()
        self.evidence = []
        current = patch.object(acceptance_audit, 'current', side_effect=lambda folder: self.evidence)
        current.start()
        self.addCleanup(current.stop)

    def write(self, name, text):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def task(self, name=TASK, *, remember=True, criteria=('Refunds are rounded down',), goal='Add refunds', **task):
        folder = project_state(self.root)/'runs'/name
        folder.mkdir(parents=True)
        orch.put(folder/'task.json', {'goal': goal, 'acceptance_criteria': list(criteria), **task})
        orch.put(folder/'state.json', {'stage': 'awaiting_lead_review'})
        if remember:
            completion.remember(self.root, folder)
        return folder

    def build(self, folder, *files, risks=(), attempt=0):
        orch.put(folder/'build.json', {'status': 'done', 'changed_files': list(files), 'remaining_risks': list(risks)})
        orch.put(folder/f'builder-outcome-{attempt}-{"a"*32}.json',
                 {'provider_status': 'done', 'revision': attempt, 'provider_remaining_risks': list(risks)})

    def passed(self, folder, *tests, before=(), kind='native_unit'):
        name = 'outcomes.json'
        orch.put(folder/'test-outcomes'/name, {t: {'pass': 1} for t in tests})
        if before:
            orch.put(folder/'tests-before.json',
                     {f'{kind}:.': {'recorded_at': 1, 'outcomes': {t: {'pass': 1} for t in before}}})
        self.evidence = [{'result': 'pass', 'kind': kind, 'parameters': {'project': '.'}, 'evidence': {'outcomes_file': name}}]

    def kinds(self, folder):
        return sorted(p['kind'] for p in completion.points(self.root, folder))

    def settle(self, folder, **decision):
        point = completion.points(self.root, folder)[0]
        completion.record(self.root, folder, {point['id']: decision})
        return completion.report(self.root, folder)


class OpenPointTests(Project):
    def test_unfinished_work_is_found_in_the_files_a_task_changed(self):
        folder = self.task()
        self.write('src/pay.py', '# TODO refund\n# good enough for now\nx = 1  # noqa\nraise NotImplementedError\n')
        self.write('tests/pay.spec.ts', "it.skip('refunds', () => {})\n")
        self.write('README.md', '# Pay\n\n## Run\n\n- npm start\n\n## Known limits\n\n- Refunds are lost\n  after a restart.\n\n### More\n\nNo retries.\n\n## Licence\n\nMIT\n')
        self.build(folder, 'src/pay.py', 'tests/pay.spec.ts', 'README.md')
        found = completion.points(self.root, folder)
        self.assertEqual(sorted(p['kind'] for p in found), ['shortcut_comment', 'skipped_test', 'stated_limit', 'stated_limit',
                                                            'switched_off_check', 'unfinished_code', 'unfinished_code'])
        self.assertIn('- Refunds are lost after a restart.', [p['text'] for p in found])

    def test_ordinary_code_and_words_are_not_open_points(self):
        folder = self.task()
        self.write('src/todo.ts', "const title = 'TODO list for now'\nconst status = 'todo'\nexport const url = 'http://x/todo' // the list page\n")
        self.write('docs/API.md', '# API\n\n## Rate limit rules\n\nTen calls.\n')
        self.build(folder, 'src/todo.ts', 'docs/API.md')
        self.assertEqual(self.kinds(folder), ['new_document'])

    def test_a_task_does_not_answer_for_what_was_there_before(self):
        self.write('src/pay.py', '# TODO old\n')
        self.write('README.md', '## Limitations\n\n- Old limit\n')
        folder = self.task()
        self.write('src/pay.py', 'import os\n# TODO old\n# TODO old\n')
        self.write('README.md', 'Intro\n\n## Limitations\n\n- Old limit\n- New limit\n')
        self.build(folder, 'src/pay.py', 'README.md')
        self.assertEqual({p['text'] for p in completion.points(self.root, folder)}, {'# TODO old', '- New limit'})

    def test_french_projects_are_read_too(self):
        folder = self.task(goal='Écrire docs/etat.md')
        self.write('docs/etat.md', '# État\n\n## Limites connues\n\n- Pas de remboursement\n\n## Reste à faire\n\n- Tests\n')
        self.write('src/a.ts', "// solution provisoire\n")
        self.build(folder, 'docs/etat.md', 'src/a.ts')
        self.assertEqual(self.kinds(folder), ['shortcut_comment', 'stated_limit', 'stated_limit'])

    def test_a_new_document_must_be_named_by_the_request(self):
        folder = self.task(goal='Add refunds and describe them in docs/REFUNDS.md')
        for name in ('docs/REFUNDS.md', 'api/README.md', 'STATUS.md', 'docs/MANQUES.md'):
            self.write(name, 'Text about it.\n')
        self.build(folder, 'docs/REFUNDS.md', 'api/README.md', 'STATUS.md', 'docs/MANQUES.md')
        found = [(p['kind'], p['where']) for p in completion.points(self.root, folder)]
        self.assertEqual(sorted(found), [('new_document', 'STATUS.md'), ('new_document', 'docs/MANQUES.md'), ('stated_limit', 'docs/MANQUES.md')])

    def test_remarks_of_every_attempt_stay_open_and_empty_ones_are_ignored(self):
        folder = self.task()
        self.build(folder, risks=['The migration only ran on an empty database.'])
        self.build(folder, risks=['None.', 'No known risks', 'Aucun risque'], attempt=1)
        self.assertEqual([p['text'] for p in completion.points(self.root, folder)], ['The migration only ran on an empty database.'])

    def test_a_remark_repeated_in_other_words_is_asked_once(self):
        folder = self.task()
        self.build(folder, risks=['The page follows the clock of the phone, so a wrong clock marks the wrong booking.', 'Prices ignore holidays.'])
        self.build(folder, risks=['The page follows the clock of the phone, so a wrong clock marks a wrong booking as next.'], attempt=1)
        self.assertEqual([p['text'] for p in completion.points(self.root, folder)],
                         ['Prices ignore holidays.', 'The page follows the clock of the phone, so a wrong clock marks a wrong booking as next.'])

    def test_code_that_only_its_author_reviewed_is_named(self):
        folder = self.task()
        self.build(folder)
        orch.put(folder/'lead-edits.json', {'files': {'shop/total.js': {}, 'shop/tests/total.test.js': {}, 'README.md': {}}})
        told = completion.for_developer(self.root, folder)
        self.assertEqual(told['written_and_reviewed_by_lead'], ['shop/total.js'])
        self.assertIn('nobody else reviewed', told['say'])

    def test_a_point_in_a_file_ends_with_its_correction_not_with_a_claim(self):
        folder = self.task()
        self.write('src/pay.py', '# TODO refund\n')
        self.build(folder, 'src/pay.py')
        with self.assertRaisesRegex(ValueError, 'Correct the file'):
            self.settle(folder, result='done', proof=['src/pay.py::refund'])
        self.write('src/pay.py', 'def refund(): return 1\n')
        self.assertEqual(completion.report(self.root, folder)['status'], 'pass')

    def test_done_needs_proof_that_exists(self):
        folder = self.task()
        self.build(folder, risks=['The reproduction was not rerun.'])
        self.write('tests/test_pay.py', 'def test_forty_bookings(): pass\n')
        for proof in ([], ['tests/test_pay.py::test_other'], ['tests/missing.py::test_x'], ['tests/test_pay.py'], ['../x.py::abc'], [3]):
            with self.subTest(proof=proof), self.assertRaises(ValueError):
                self.settle(folder, result='done', proof=proof)
        self.assertEqual(self.settle(folder, result='done', proof=['tests/test_pay.py::test_forty_bookings'])['status'], 'pass')
        self.write('tests/test_pay.py', 'def test_renamed(): pass\n')
        self.assertEqual(completion.report(self.root, folder)['status'], 'incomplete')

    def test_a_gap_may_stay_only_with_a_reason_and_reaches_the_developer(self):
        folder = self.task()
        self.build(folder, risks=['Not tried on a real phone.'])
        with self.assertRaisesRegex(ValueError, 'note'):
            self.settle(folder, result='left_open', note='later')
        self.assertEqual(self.settle(folder, result='left_open', note='No phone is connected to this computer.')['status'], 'pass')
        told = completion.for_developer(self.root, folder)
        self.assertEqual([p['text'] for p in told['left_open']], ['Not tried on a real phone.'])
        self.assertIn('left_open', told['say'])

    def test_every_correction_leaves_a_check(self):
        folder = self.task()
        self.build(folder)
        orch.put(folder/'revision-request-1.json', {'number': 1, 'feedback': 'A double tap saves twice'})
        orch.put(folder/'revision-request-2.json', {'number': 2, 'feedback': 'Use euros', 'continuation': 'clarification'})
        self.assertEqual(self.kinds(folder), ['correction'])
        self.write('tests/test_save.py', 'def test_double_tap(): pass\n')
        self.assertEqual(self.settle(folder, result='done', proof='tests/test_save.py::test_double_tap')['status'], 'pass')
        self.passed(folder, 'tests.test_save.test_other')
        final = completion.report(self.root, folder, final=True)
        self.assertIn('did not pass in a current check', final['open_points'][0]['needs'])

    def test_work_from_an_earlier_release_keeps_its_rules(self):
        folder = self.task(remember=False)
        self.write('src/pay.py', '# TODO refund\n')
        self.build(folder, 'src/pay.py', risks=['Something'])
        self.assertEqual(completion.report(self.root, folder, final=True), {'status': 'not_required'})
        self.assertEqual(completion.open_work(self.root, folder, None, None, final=True), ([], {}))

    def test_combined_acceptance_reuses_what_the_slices_settled(self):
        slice_one = self.task()
        self.write('src/pay.py', '# TODO refund\n')
        self.build(slice_one, 'src/pay.py', risks=['Not tried on a real phone.'])
        for point in completion.points(self.root, slice_one):
            completion.record(self.root, slice_one, {point['id']: {'result': 'left_open', 'note': 'Needs the developer to decide.'}})
        combined = self.task('completion-check-2', remember=False, checkpoint_acceptance=True, source_tasks=[TASK])
        orch.put(combined/'build.json', {'status': 'done', 'changed_files': ['src/pay.py']})
        report = completion.report(self.root, combined)
        self.assertEqual((report['status'], len(report['left_open'])), ('pass', 2))
        self.write('src/pay.py', '# TODO refund\n# TODO tax\n')
        self.assertEqual(completion.report(self.root, combined)['open_point_count'], 1)


class RequirementTests(Project):
    def give(self, folder, **proof):
        completion.record(self.root, folder, None, {'1': proof})
        return completion.report(self.root, folder, final=True)

    def test_a_requirement_needs_a_test_that_passed_and_shows_the_change(self):
        folder = self.task()
        self.build(folder, 'src/pay.py')
        self.write('tests/test_pay.py', 'def test_refund(): pass\ndef test_total(): pass\n')
        self.assertEqual(completion.report(self.root, folder, final=True)['requirements_without_proof'][0]['number'], 1)
        self.passed(folder, 'tests.test_pay.test_total', before=['tests.test_pay.test_total'])
        self.assertIn('did not pass', self.give(folder, proof=['tests/test_pay.py::test_refund'])['requirements_without_proof'][0]['needs'])
        self.assertIn('before this work', self.give(folder, proof=['tests/test_pay.py::test_total'])['requirements_without_proof'][0]['needs'])
        self.assertEqual(self.give(folder, proof=['test_total'], seen='Totals had to stay as they were.')['status'], 'pass')
        self.passed(folder, 'tests.test_pay.test_total', 'tests.test_pay.test_refund', before=['tests.test_pay.test_total'])
        self.assertEqual(self.give(folder, proof=['tests/test_pay.py::test_refund'])['requirements_tested'], 1)

    def test_an_edited_test_can_show_the_change(self):
        folder = self.task()
        self.build(folder, 'src/pay.py', 'tests/test_pay.py')
        self.write('tests/test_pay.py', 'def test_total(): pass\n')
        self.passed(folder, 'tests.test_pay.test_total', before=['tests.test_pay.test_total'])
        self.assertEqual(self.give(folder, proof=['tests/test_pay.py::test_total'])['status'], 'pass')

    def test_browser_suites_without_test_names_count_for_their_own_files(self):
        folder = self.task()
        self.build(folder)
        self.write('web/tests/pay.spec.ts', "test('refund is shown', () => {})\n")
        proof = {'proof': ['web/tests/pay.spec.ts::refund is shown']}
        for project, chosen, status in (('web', None, 'pass'), ('admin', None, 'incomplete'), ('web', 'pay.spec', 'pass'),
                                        ('web', 'title:refund', 'pass'), ('web', 'login.spec', 'incomplete')):
            self.evidence = [{'result': 'pass', 'kind': 'web', 'parameters': {'project': project, 'test_filter': chosen}, 'evidence': {}}]
            with self.subTest(project=project, chosen=chosen):
                self.assertEqual(self.give(folder, **proof)['status'], status)

    def test_what_was_only_inspected_is_named(self):
        folder = self.task()
        self.build(folder)
        with self.assertRaisesRegex(ValueError, 'requirement 1'):
            self.give(folder, seen='ok')
        with self.assertRaisesRegex(ValueError, 'no such number'):
            completion.record(self.root, folder, None, {'7': {'seen': 'Looked at the running page.'}})
        report = self.give(folder, seen='Opened the page and saw the refund.')
        self.assertEqual((report['status'], report['requirements_tested'], len(report['requirements_only_inspected'])), ('pass', 0, 1))
        self.assertIn('0 proven by a passing test, 1 only inspected', '\n'.join(completion.summary_lines(self.root, folder)))

    def test_the_developer_hears_which_checks_the_lead_narrowed(self):
        folder = self.task()
        self.build(folder)
        self.give(folder, seen='Opened the page and saw the refund.')
        self.assertNotIn('checked_in_part', completion.for_developer(self.root, folder, {}))
        told = completion.for_developer(self.root, folder, {
            'focused_checks': {'web_e2e': {'project': 'shop', 'reason': 'Only refunds changed', 'selections': []}},
            'excluded_client_checks': [{'name': 'flutter_tests', 'project': 'app', 'reason': 'It does not use refunds'}]})
        self.assertEqual([(r['check'], r['ran']) for r in told['checked_in_part']],
                         [('web_e2e', 'only selected tests'), ('flutter_tests', 'nothing')])
        self.assertIn('checked_in_part', told['say'])

    def test_the_whole_goal_needs_no_separate_proof_beside_its_criteria(self):
        goal = completion.WHOLE_GOAL[0]+'Add refunds'
        self.assertEqual(list(completion.requirements(self.task(criteria=[goal, 'Rounded down']))), [2])
        self.assertEqual(list(completion.requirements(self.task('completion-task-2', criteria=[goal]))), [1])


class LeadCallTests(unittest.TestCase):
    """The same rules through the calls the Lead really makes."""
    setUp = test_model_call_savings.SliceReviewTests.setUp
    for _name in ('write', 'call', 'item', 'plan', 'delegate', 'finish_worker', 'review', 'finished_slice'):
        locals()[_name] = getattr(test_model_call_savings.SliceReviewTests, _name)
    del _name

    def test_a_slice_with_an_unsettled_remark_is_refused_and_then_accepted(self):
        task, folder = self.finished_slice()
        build = orch.read_record(folder/'build.json')
        orch.put(folder/'build.json', {**build, 'remaining_risks': ['The reproduction was not rerun.']})
        listed = vm._pending_review(folder)['open_points']
        read = {'review_summary': 'Clear and correct', 'reviewed_paths': [self.source, self.source2], 'findings': []}
        refused = self.review(task, code_review=read)
        self.assertEqual(refused['status'], 'blocked')
        self.assertIn('open_points', ' '.join(refused['still_needed']))
        accepted = self.review(task, open_points={listed[0]['id']: {'result': 'fine', 'note': 'Covered by the repeated booking test.'}})
        self.assertEqual(accepted['status'], 'pass', accepted)

    def test_the_tools_describe_the_decisions(self):
        tools = {t['name']: t['inputSchema']['properties'] for t in vm.TOOLS}
        self.assertIn('open_points', tools['review_work_slice'])
        self.assertNotIn('requirements', tools['review_work_slice'])
        self.assertLessEqual({'open_points', 'requirements'}, set(tools['finalize_delegated_task']))


class InstructionTests(unittest.TestCase):
    def test_the_builder_is_told_to_finish_instead_of_explaining(self):
        prompt = eng.build_prompt({'goal': 'Add refunds'}, {})
        self.assertIn(eng.FINISH_GUIDANCE, prompt)
        self.assertNotIn('remaining implementation risks', prompt)
        self.assertIn('lint rule', live_builder_worker.CORRECTION_GUIDANCE)
        self.assertIn(eng.LEAD_FINISH_GUIDANCE, eng.lead_runtime_brief())


class HousekeepingTests(Project):
    def test_generated_summaries_go_and_everything_else_stays(self):
        folder = self.task()
        (folder/'SUMMARY.md').write_text('# Add refunds\n**Status:** implementing\n', encoding='utf-8')
        other = self.task('completion-task-2')
        (other/'SUMMARY.md').write_text('My own notes\n', encoding='utf-8')
        self.write('docs/SUMMARY.md', '# Mine\n**Status:** draft\n')
        self.assertEqual(housekeeping.remove_summaries(self.root), 1)
        self.assertFalse((folder/'SUMMARY.md').exists())
        self.assertTrue((other/'SUMMARY.md').exists() and (self.root/'docs/SUMMARY.md').exists() and (folder/'task.json').exists())

    def test_saving_a_state_writes_no_document(self):
        folder = self.task()
        with patch('builtins.print'):
            eng.save_state(folder, 'implementing')
        self.assertEqual(list(project_state(self.root).rglob('*.md')), [])

    def test_only_old_browser_runs_beyond_the_newest_are_removed(self):
        traces = project_state(self.root)/'local/browser-traces'
        old = time.time()-3*housekeeping.TRACE_AGE_SECONDS
        for number in range(8):
            run = traces/f'run-old0000{number}'
            (run/'a-test').mkdir(parents=True)
            (run/'a-test/error-context.md').write_text('page', encoding='utf-8')
            os.utime(run, (old+number, old+number))
        (traces/'my-files').mkdir()
        self.assertEqual(housekeeping.tidy_traces(self.root), 3)
        self.assertEqual(sorted(p.name for p in traces.iterdir()), ['my-files']+[f'run-old0000{n}' for n in range(3, 8)])
        self.assertEqual(len(list(traces.rglob('error-context.txt'))), 5)
        self.assertEqual(list(traces.rglob('*.md')), [])

    def test_recent_runs_are_never_removed(self):
        traces = project_state(self.root)/'local/browser-traces'
        for number in range(8):
            (traces/f'run-new0000{number}').mkdir(parents=True)
        self.assertEqual(housekeeping.tidy_traces(self.root), 0)


if __name__ == '__main__':
    unittest.main()
