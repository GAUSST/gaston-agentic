"""Faults seen in a real six-part project without Git: PHP, Android, Node, Python and web."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import code_quality
import live_builder_worker as worker
import orchestration as orch
import stack_inventory
import verification_mcp as vm
import workspace_git
import workspace_snapshot
from project_layout import project_state


class Project(unittest.TestCase):
    """A workspace without a Git repository, as `dev` creates it in an empty folder."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='gaston trial ')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()/'project'
        self.root.mkdir()

    def write(self, name, text='x\n'):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def git(self, *args, cwd=None):
        subprocess.run(['git', '-c', 'user.name=T', '-c', 'user.email=t@example.invalid', *args],
                       cwd=cwd or self.root, check=True, capture_output=True)

    def start(self):
        workspace_git.prepare_tracking(self.root)

    def changed(self):
        return workspace_git.changed_paths(self.root)

    def composer(self, folder='api/vendor'):
        self.write(folder+'/autoload.php', '<?php\n')
        self.write(folder+'/composer/installed.json', '{}')
        self.write(folder+'/laravel/framework/src/App.php', '<?php\n')
        self.write(folder+'/laravel/framework/README.md', '# Laravel\n')

    def task(self, name='trial-task-1', *, scope=('api',), stage='awaiting_lead_review', **build):
        folder = project_state(self.root)/'runs'/name
        folder.mkdir(parents=True)
        orch.put(folder/'task.json', {'owner': 'builder', 'write_scope': list(scope), 'code_review_policy': 38})
        orch.put(folder/'worker.json', {'attempt': 'a'*32, 'started_at': 1})
        orch.put(folder/'worker-finished.json', {'finished_at': 2})
        orch.put(folder/'state.json', {'stage': stage})
        orch.put(folder/'build.json', {'status': 'done', 'questions': [], 'changed_files': [], **build})
        return folder


class InstalledPackages(Project):
    def test_composer_packages_are_not_the_builders_work(self):
        self.start()
        self.composer()
        self.write('api/app/Booking.php', '<?php\n')
        self.assertEqual(self.changed(), ['api/app/Booking.php'])

    def test_package_folders_are_recognized_by_what_the_tools_write(self):
        self.write('go/go.mod'); self.write('go/vendor/modules.txt'); self.write('go/vendor/x/x.go')
        self.write('rb/vendor/bundle/ruby/3.4.0/gems/a/a.rb')
        self.write('ios/Pods/Manifest.lock')
        self.write('ex/mix.exs'); self.write('ex/deps/plug/mix.exs')
        self.write('shop/vendor/Supplier.php')  # An ordinary folder that happens to be called vendor.
        for name, expected in {'go/vendor': True, 'rb/vendor/bundle': True, 'ios/Pods': True,
                               'ex/deps': True, 'shop/vendor': False}.items():
            with self.subTest(name=name):
                self.assertIs(stack_inventory.is_dependency_folder(self.root/name), expected)

    def test_git_projects_skip_new_packages_but_show_committed_ones(self):
        self.write('api/index.php')
        self.git('init', '-q'); self.git('add', '.'); self.git('commit', '-qm', 'start')
        self.composer()
        self.assertEqual(self.changed(), [])
        self.git('add', '-f', 'api/vendor'); self.git('commit', '-qm', 'commit the packages')
        self.write('api/vendor/laravel/framework/src/App.php', '<?php // patched\n')
        self.write('api/vendor/laravel/framework/src/New.php', '<?php\n')
        self.assertEqual(self.changed(), ['api/vendor/laravel/framework/src/App.php',
                                          'api/vendor/laravel/framework/src/New.php'])

    def test_a_task_recorded_by_an_older_release_can_be_reviewed_again(self):
        self.start()
        self.composer()
        self.write('api/.gitignore', '/reports/\n')
        self.write('api/reports/unit.xml')
        self.write('api/app/Booking.php', '<?php\n')
        self.write('api/README.md', '# API\n')
        folder = self.task(changed_files=['api/app/Booking.php', 'api/README.md', 'api/reports/unit.xml',
                                          'api/vendor/laravel/framework/README.md', 'api/vendor/laravel/framework/src/App.php'])
        with patch.object(vm, 'ROOT', self.root):
            self.assertEqual(vm._task_folder(folder.name), folder)
            review = vm._pending_review(folder)
        self.assertEqual(review['source_files'], ['api/app/Booking.php'])
        self.assertEqual(review['documents'], ['api/README.md'])

    def test_the_entry_page_of_a_php_application_is_not_a_second_project(self):
        self.write('api/composer.json', '{}'); self.write('api/artisan'); self.write('api/public/index.php')
        self.write('plain/index.php')
        self.assertEqual([row['path'] for row in stack_inventory.discover(self.root)], ['api', 'plain'])


class ProjectIgnoreRules(Project):
    def test_a_project_without_git_follows_its_gitignore_files(self):
        self.start()
        self.write('web/.gitignore', 'reports/\n*.tmp\n!keep.tmp\n')
        for name in ('web/reports/e2e.xml', 'web/a.tmp', 'web/keep.tmp', 'web/src/app.ts', 'api/reports/x.xml'):
            self.write(name)
        self.assertEqual(self.changed(), ['api/reports/x.xml', 'web/.gitignore', 'web/keep.tmp', 'web/src/app.ts'])
        self.assertFalse((self.root/'.git').exists())

    def test_a_new_rule_cannot_hide_an_existing_file(self):
        source = self.write('src/pay.py', 'fee = 1\n')
        self.start()
        self.write('.gitignore', 'src/\n')
        source.write_text('fee = 2\n')
        self.assertEqual(self.changed(), ['.gitignore', 'src/pay.py'])
        self.assertEqual(workspace_git.ignored_names(self.root, ['src/pay.py', 'src/other.py']), {'src/other.py'})

    def test_an_older_snapshot_forgets_packages_and_ignored_files_once(self):
        self.write('.gitignore', 'reports/\n')
        self.write('src/a.py')
        self.start()
        path = workspace_snapshot.path_for(self.root)
        row = json.loads(path.read_text(encoding='utf-8'))
        self.composer()
        old = {'value': '0'*64, 'mode': 420}
        row['files'].update({'reports/unit.xml': old, 'api/vendor/laravel/framework/src/App.php': old})
        del row['project_ignores']
        path.write_text(json.dumps(row), encoding='utf-8')
        self.write('reports/unit.xml')
        self.start()
        self.assertEqual(self.changed(), [])
        self.assertIn('src/a.py', json.loads(path.read_text(encoding='utf-8'))['files'])

    def test_a_repository_below_an_ignored_name_keeps_its_own_rules(self):
        self.start()
        self.write('.gitignore', 'backend/\n')
        self.write('backend/.gitignore', 'out/\n')
        self.git('init', '-q', cwd=self.root/'backend')
        self.write('backend/main.py'); self.write('backend/out/x.py')
        self.assertEqual(self.changed(), ['.gitignore', 'backend/.gitignore', 'backend/main.py'])

    def test_adding_a_rule_during_the_work_is_not_a_change_to_what_it_covers(self):
        self.start()
        self.write('web/reports/old.xml'); self.write('web/gone.txt')
        before = workspace_git.existing_changes(self.root)
        self.write('web/.gitignore', 'reports/\n'); (self.root/'web/gone.txt').unlink()
        after = workspace_git.existing_changes(self.root)
        self.assertEqual(set(workspace_git.same_content_as_before(self.root, before, after)), {'web/gone.txt'})

    def test_rollback_proof_still_sees_ignored_files(self):
        self.write('app/.gitignore', 'local.json\n'); hidden = self.write('app/local.json', '1')
        self.start()
        proof = workspace_git.lead_rollback_snapshot(self.root, ['app'])
        hidden.write_text('2')
        self.assertEqual(self.changed(), [])
        self.assertNotEqual(workspace_git.lead_rollback_snapshot(self.root, ['app']), proof)

    def test_test_reports_named_by_the_builder_do_not_expire_the_evidence(self):
        self.start()
        self.write('web/.gitignore', 'reports/\n'); self.write('web/reports/e2e.xml'); self.write('web/app.ts')
        folder = self.task(scope=['web'])
        orch.put(folder/'preexisting-changes.json', {'files': {}})
        files = worker.changed_paths(self.root, folder, {}, ['web/app.ts', 'web/reports', 'web/reports/e2e.xml'],
                                     after=workspace_git.existing_changes(self.root))
        self.assertEqual(files, ['web/.gitignore', 'web/app.ts'])


class OrdinaryFiles(Project):
    def test_hard_links_are_ordinary_files(self):
        self.start()
        source = self.write('mobile/first.json', '{}')
        try:
            os.link(source, self.root/'mobile/second.json')
        except OSError:
            self.skipTest('Host forbids hard links')
        self.assertEqual(self.changed(), ['mobile/first.json', 'mobile/second.json'])

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'Named pipes')
    def test_a_pipe_of_a_running_program_does_not_stop_the_work(self):
        self.start()
        os.mkfifo(self.root/'service.pipe')
        self.assertEqual(self.changed(), ['service.pipe'])
        workspace_git.review_evidence(self.root)

    def test_a_file_that_another_program_is_writing_is_read_again(self):
        self.write('server.txt')
        real = workspace_snapshot._read_bytes
        calls = []

        def busy(path, **options):
            calls.append(path)
            if len(calls) == 1:
                raise workspace_snapshot._Changing('busy')
            return real(path, **options)
        with patch.object(workspace_snapshot, '_read_bytes', side_effect=busy):
            self.assertEqual(list(workspace_snapshot.scan(self.root, [], [])), ['server.txt'])
        with patch.object(workspace_snapshot, '_read_bytes', side_effect=workspace_snapshot._Changing('busy: server.txt')), \
                self.assertRaisesRegex(ValueError, 'server.txt'):
            workspace_snapshot.scan(self.root, [], [])

    def test_a_failed_comparison_says_why(self):
        folder = self.task()
        with patch.object(worker.eng, 'ROOT', self.root):
            outcome = worker.implementation_outcome(folder, {'status': 'done', 'changed_files': ['api/a.py']}, {}, None, ['api'],
                                                    provider='claude', revision=0, attempt='b'*32, elapsed=1,
                                                    observation_error='Not a regular file: api/x')
        self.assertEqual(outcome['classification'], 'observation_unavailable')
        self.assertEqual(outcome['observation_error'], 'Not a regular file: api/x')
        self.assertIn('check the actual files', outcome['note'])


class SourceInOutputFolders(Project):
    def setUp(self):
        super().setUp()
        self.start()
        self.write('site/.gitignore', 'dist/\n')
        self.write('site/build/html.mjs', 'export const page = 1\n')
        self.write('site/dist/html.mjs')

    def test_what_the_builder_wrote_in_build_is_reviewed(self):
        folder = self.task(scope=['site'])
        reported = ['site/build/html.mjs', 'site/dist/html.mjs', 'site/node_modules/a/b.mjs']
        written = worker.written_sources(self.root, folder, {}, reported)
        self.assertEqual(written, {'site/build/html.mjs'})
        files = worker.changed_paths(self.root, folder, {}, reported)
        self.assertIn('site/build/html.mjs', files)
        self.assertNotIn('site/dist/html.mjs', files)
        build = {'status': 'done', 'questions': [], 'changed_files': files,
                 'output_folder_sources': sorted(written), 'paths_policy': orch.PATHS_POLICY}
        orch.put(folder/'build.json', build)
        orch.normalize_private_scope_state(self.root, folder)
        self.assertIn('site/build/html.mjs', code_quality.source_paths(folder))
        # A later correction that does not mention the file keeps it.
        self.assertIn('site/build/html.mjs', worker.changed_paths(self.root, folder, build, []))

    def test_the_editors_accept_it_and_still_refuse_generated_output(self):
        self.assertTrue(orch.path_for(self.root, 'site/build/html.mjs').is_file())
        for name in ('site/dist/html.mjs', 'site/build/report.json', 'other/build/app.js'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'Private or unsafe'):
                orch.path_for(self.root, name)

    def lead_task(self, scope):
        folder = self.task(scope=scope, stage='lead_implementing')
        task = orch.read_record(folder/'task.json')
        orch.put(folder/'task.json', {**task, 'owner': 'lead'})
        orch.snapshot_native_lead_scope(self.root, folder)
        return folder

    def test_shell_edits_in_a_named_build_folder_are_seen(self):
        for name in ('site/build/html.mjs', 'site/build'):
            with self.subTest(scope=name):
                folder = self.lead_task([name])
                self.assertNotIn('site/build/html.mjs', workspace_git.changed_paths(self.root))
                before = workspace_git.fingerprint(self.root)
                self.write('site/build/html.mjs', f'export const page = "{name}"\n')
                self.assertNotEqual(workspace_git.fingerprint(self.root), before)
                self.assertEqual(orch.capture_native_lead_edits(self.root, folder), ['site/build/html.mjs'])
                self.assertIn('site/build/html.mjs', workspace_git.changed_paths(self.root))
                self.write('site/build/html.mjs', 'export const page = 1\n')
                shutil.rmtree(folder)

    def test_later_changes_to_what_the_builder_wrote_are_seen(self):
        worker.written_sources(self.root, self.task(scope=['site']), {}, ['site/build/html.mjs', 'site/dist/html.mjs'])
        before = workspace_git.fingerprint(self.root)
        self.write('site/dist/html.mjs', 'generated again\n')
        self.assertEqual(workspace_git.fingerprint(self.root), before)
        self.write('site/build/html.mjs', 'export const page = 2\n')
        self.assertNotEqual(workspace_git.fingerprint(self.root), before)
        self.write('site/.gitignore', 'dist/\nbuild/\n')
        self.assertNotIn('site/build/html.mjs', workspace_git.changed_paths(self.root))

    def test_module_scripts_need_a_source_review(self):
        for name in ('a.mjs', 'a.cjs', 'a.mts', 'a.cts', 'a.astro', 'a.less'):
            self.assertTrue(code_quality.is_source(name), name)


class LinksThatAreIgnoredLater(Project):
    def test_a_link_from_the_first_snapshot_stays_visible(self):
        self.write('real.py')
        self.write('other.py')
        link = self.root/'link.py'
        try:
            link.symlink_to('real.py')
        except OSError as exc:
            self.skipTest('Links are not available: '+str(exc))
        self.start()
        self.write('.gitignore', 'link.py\n')
        self.assertEqual(workspace_git.changed_paths(self.root), ['.gitignore'])
        link.unlink()
        link.symlink_to('other.py')
        self.assertEqual(workspace_git.existing_changes(self.root)['link.py'], 'symlink:other.py')


class SourceInOutputFoldersWithGit(Project):
    def test_a_stated_source_is_followed_and_generated_files_are_not(self):
        self.write('.gitignore', 'dist/\n')
        self.write('site/build/old.mjs', 'export const old = 1\n')
        self.write('site/build/bundle.mjs', 'generated\n')
        self.git('init', '-q')
        self.git('add', '-A')
        self.git('commit', '-qm', 'start')
        self.write('site/build/new.mjs', 'export const fresh = 1\n')
        self.write('site/build/bundle.mjs', 'generated again\n')
        self.assertTrue(workspace_git.clean(self.root))
        workspace_git.remember_stated_sources(self.root, ['site/build/old.mjs', 'site/build/new.mjs'], need_rules=True)
        self.assertEqual(workspace_git.changed_paths(self.root), ['site/build/new.mjs'])
        self.assertFalse(workspace_git.clean(self.root))
        before = workspace_git.fingerprint(self.root)
        self.write('site/build/old.mjs', 'export const old = 2\n')
        self.assertNotEqual(workspace_git.fingerprint(self.root), before)
        self.assertEqual(workspace_git.changed_paths(self.root), ['site/build/new.mjs', 'site/build/old.mjs'])
        patch_text, _ = workspace_git.review_evidence(self.root)
        self.assertIn('export const old = 2', patch_text)
        self.assertIn('export const fresh = 1', patch_text)
        self.assertNotIn('generated again', patch_text)


class ChangesOutsideTheScope(Project):
    def observe(self, folder, after, reported=(), before=None):
        return orch.scope_observation(self.root, folder, before or {}, after, ['web'], list(reported))

    def test_logs_of_other_programs_never_stop_a_task(self):
        folder = self.task(scope=['web'])
        logs = {name: 'h' for name in ('mail.log', 'mail.log.1', 'mail.log.2.gz', 'mail.log-2026-12-29', 'app.pid')}
        seen = self.observe(folder, {**logs, 'server.log.ts': 'h', 'shared.py': 'h'})
        self.assertEqual(seen['pending_paths'], ['server.log.ts', 'shared.py'])
        self.assertEqual(set(seen['settled_outside_scope'].values()), {'runtime_output'})
        self.assertEqual(self.observe(folder, logs, ['mail.log'])['pending_paths'], ['mail.log'])

    def test_the_leads_own_report_is_known(self):
        folder = self.task(scope=['web'], stage='implementing')
        orch.guard_native_lead_edits(self.root, ['TEST_REPORT.md', 'shared.py'])
        orch.put(folder/'worker.json', {'attempt': 'a'*32, 'started_at': time.time()-60})
        after = {'TEST_REPORT.md': 'h', 'shared.py': 'h'}
        # The Lead announced both edits, but that does not show whose source bytes these are.
        seen = self.observe(folder, after)
        self.assertEqual(seen['settled_outside_scope'], {'TEST_REPORT.md': 'lead'})
        self.assertEqual(seen['pending_paths'], ['shared.py'])
        own = self.task('lead-task-1', scope=['shared.py'], stage='lead_implementing')
        orch.put(own/'lead-edits.json', {'files': {'shared.py': {'after_sha256': 'h', 'edited_at': time.time()}}})
        self.assertEqual(self.observe(folder, after)['pending_paths'], [])
        self.assertEqual(self.observe(folder, {**after, 'shared.py': 'changed later'})['pending_paths'], ['shared.py'])

    def test_a_decision_about_a_note_is_asked_once(self):
        folder = self.task(scope=['web'], stage='needs_lead_decision', scope_prior_status='done', scope_prior_questions=[],
                           scope_review_required=['notes.txt', 'shared.py'], changed_files=['web/a.ts'])
        orch.reconcile_scope(self.root, folder.name, {name: {'attribution': 'external', 'evidence': 'The developer edits it.'}
                                                      for name in ('notes.txt', 'shared.py')})
        seen = self.observe(folder, {'notes.txt': 'h2', 'shared.py': 'h2'})
        self.assertEqual(seen['pending_paths'], ['shared.py'])
        self.assertEqual(seen['settled_outside_scope'], {'notes.txt': 'external'})


class ReviewInOneAnswer(Project):
    def setUp(self):
        super().setUp()
        self.start()
        for name in ('web/a.ts', 'web/b.ts', 'web/README.md', 'web/package.json'):
            self.write(name)
        plan = orch.create_plan(self.root, 'Build it', [{'id': 's1', 'owner': 'builder', 'kind': 'implement', 'goal': 'Build it',
                                                         'paths': ['web/a.ts', 'web/b.ts', 'web/README.md', 'web/package.json'], 'acceptance_criteria': ['works'], 'depends_on': []}])
        self.plan = plan['plan_id']
        self.folder = self.task(scope=['web'], changed_files=['web/README.md', 'web/a.ts', 'web/b.ts', 'web/package.json'])
        task = orch.read_record(self.folder/'task.json')
        orch.put(self.folder/'task.json', {**task, 'work_plan_id': self.plan, 'work_item_id': 's1'})
        loaded = orch.get_plan(self.root, self.plan); loaded['items']['s1']['task_id'] = self.folder.name
        orch.put(orch.plan_file(self.root, self.plan), loaded)
        for patcher in (patch.object(vm, 'ROOT', self.root), patch.object(vm, '_authorized_delegate', return_value=True),
                        patch('eng.ROOT', self.root)):
            patcher.start(); self.addCleanup(patcher.stop)

    def review(self, **values):
        return vm.review_work_slice({'task_id': self.folder.name, 'review_notes': 'Read everything.', **values})

    def test_every_missing_part_is_named_at_once(self):
        refused = self.review(code_review={'review_summary': 'Clear.', 'reviewed_paths': ['web/a.ts'], 'findings': []})
        text = ' '.join(refused['still_needed'])
        self.assertEqual(refused['status'], 'blocked')
        for part in ('web/README.md', '__integration__', 'documentation_gaps', 'web/b.ts'):
            self.assertIn(part, text)
        self.assertNotIn('web/a.ts', text)
        accepted = self.review(code_review={'review_summary': 'Clear.', 'reviewed_paths': ['web/b.ts', 'web/README.md', 'web/package.json'], 'findings': []},
                               documentation_reviews={'web/README.md': 'Correct.', '__integration__': 'They agree.'}, documentation_gaps=[])
        self.assertEqual(accepted['status'], 'pass', accepted)
        self.assertIn('prepare_checkpoint_acceptance', accepted['work_plan']['final_acceptance'])
        self.assertFalse(accepted['work_plan']['combined_result_certified'])

    def test_documents_already_supplied_are_not_asked_for_again(self):
        refused = self.review(code_review={'review_summary': 'Clear.', 'reviewed_paths': ['web/a.ts', 'web/b.ts'], 'findings': []},
                              documentation_reviews={'web/README.md': 'Correct.', '__integration__': 'They agree.'})
        self.assertEqual(len(refused['still_needed']), 1, refused['still_needed'])
        self.assertIn('documentation_gaps', refused['still_needed'][0])

    def test_a_file_outside_the_task_is_named(self):
        with self.assertRaisesRegex(ValueError, 'web/typo.ts'):
            code_quality.record(self.folder, None, [], summary='Clear.', reviewed_paths=['web/a.ts', 'web/typo.ts'])


class InputThatDoesNotFit(unittest.TestCase):
    def call(self, name, **arguments):
        import runtime_recovery
        with patch.object(vm, '_authorized_delegate', return_value=True), patch.object(runtime_recovery, 'record_internal_error', return_value={'incident_id': 'x'}) as incident:
            answer = vm.handle({'method': 'tools/call', 'params': {'name': name, 'arguments': arguments}})
        return json.loads(answer['content'][0]['text']), incident.called

    def test_a_forgotten_field_is_named_and_is_no_defect_of_gaston(self):
        answer, incident = self.call('accept_without_check', reason='No browser tests')
        self.assertEqual(answer['status'], 'blocked')
        for part in ('missing: task_id', 'missing: gates'):
            self.assertIn(part, answer['reason'])
        self.assertNotIn('TypeError', answer['reason'])
        self.assertFalse(incident)

    def test_unknown_and_mistyped_fields_are_named(self):
        answer, incident = self.call('estimate_capacity_workload', peak_active_users='many', requests_per_user_minute=1, headroom_percent=20, notes='x')
        self.assertIn('unknown: notes', answer['reason'])
        self.assertIn('peak_active_users must be integer', answer['reason'])
        self.assertFalse(incident)

    def test_a_list_as_milestone_status_is_refused_in_words(self):
        import project_continuity
        milestone = {'id': 'm1', 'title': 'T', 'scope': 'S', 'source': 'B', 'status': []}
        with self.assertRaisesRegex(ValueError, 'milestone status'):
            project_continuity._validate({'schema_version': 1, 'milestones': [milestone], 'approved_decisions': [], 'next_milestone_id': 'm1', 'approval': 'developer_confirmed'})

    def test_a_defect_behind_correct_input_is_still_recorded(self):
        with patch.dict(vm.CALLS, environment_status=lambda args: {}['gone']):
            answer, incident = self.call('environment_status')
        self.assertIn('KeyError', answer['reason'])
        self.assertTrue(incident)


class LongLists(unittest.TestCase):
    def test_a_result_stays_readable_and_counts_what_it_leaves_out(self):
        names = [f'api/file{i}.php' for i in range(7000)]
        short = vm.compact_tool_response('wait_for_builder', {'status': 'ready', 'review': {'source_files': names}}, {})
        self.assertEqual(short['review']['source_files'], names[:vm.LISTED_NAMES])
        self.assertEqual(short['review']['source_files_not_shown'], 7000-vm.LISTED_NAMES)
        self.assertLess(len(json.dumps(short)), 20000)

    def test_reused_reviews_are_counted_by_task(self):
        reused = {f'a{i}.py': {'task_id': 'one' if i else 'two', 'reviewed_at': 1.0, 'revision_fingerprint': 'f'*64} for i in range(50)}
        short = vm.compact_tool_response('task_acceptance_report', {'acceptance': {'code_review': {'reused_source_reviews': reused}}}, {})
        self.assertEqual(short['acceptance']['code_review']['reused_source_reviews'], {'files': 50, 'by_task': {'two': 1, 'one': 49}})


if __name__ == '__main__':
    unittest.main()
