"""Downloaded SDKs and package caches inside a project are not its applications."""
import contextlib
import copy
import functools
import io
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import eng
import setup_flow
import setup_wizard
import stack_inventory
import workspace_checks
import workspace_git

FLUTTER = 'dependencies:\n  flutter:\n    sdk: flutter\n'
WEB = json.dumps({'dependencies': {'react-dom': '19.0.0'}})
COMMIT = '0123456789abcdef0123456789abcdef01234567'


def previous_checks(folders):
    """What earlier versions saved: three checks for each Flutter folder."""
    checks = []
    for number, folder in enumerate(folders):
        suffix = f'__{number}' if number else ''
        for name, command, seconds in (('flutter_analyze', ['flutter', 'analyze'], 600),
                                       ('flutter_tests', ['flutter', 'test'], 1200),
                                       ('mobile_e2e', ['maestro', 'test', '.maestro'], 1800)):
            checks.append({'name': name+suffix, 'cwd': folder, 'command': command, 'timeout_seconds': seconds,
                           'managed_by': 'workspace-discovery', 'areas': ['mobile']})
    return checks


class DependencyCopyTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='Gaston copies ')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def write(self, name, text=''):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def flutter_sdk(self, where, packages=3):
        self.write(f'{where}bin/flutter')
        for name in ('flutter', 'flutter_tools', *(f'extra_{n}' for n in range(packages))):
            self.write(f'{where}packages/{name}/pubspec.yaml', FLUTTER)
        return [f'{where}packages/extra_{n}' for n in range(packages)]

    def pub_cache(self, where, packages=3):
        found = [f'{where}/hosted/pub.dev/plugin_{n}-1.{n}.0+2' for n in range(packages)]
        for folder in found:
            self.write(f'{folder}/pubspec.yaml', FLUTTER)
        return found

    def applications(self):
        stacks = setup_wizard.discover_stacks(self.root)
        found = {*stacks['java'], *stacks['flutter'], *workspace_checks.web_projects(self.root)}
        self.assertEqual({row['path'] for row in stack_inventory.discover(self.root)}, found)
        return found

    def test_copies_are_recognised_by_layout_under_any_name(self):
        self.write('phone/pubspec.yaml', FLUTTER)
        self.flutter_sdk('phone/anything/')
        self.pub_cache('phone/downloads')
        self.write(f'phone/downloads/git/plugin-{COMMIT}/.git/HEAD')
        self.write(f'phone/downloads/git/plugin-{COMMIT}/pubspec.yaml', FLUTTER)
        self.write('sdk/platform-tools/source.properties')
        self.write('sdk/platforms/android-35/templates/build.gradle')
        self.write('gradle-home/caches/modules-2/files/pom.xml')
        self.write('gradle-home/wrapper/dists/gradle-8/samples/build.gradle')
        self.write('go/pkg/mod/cache/download/list')
        self.write('go/pkg/mod/example.com/ui@v1.0.0/package.json', WEB)
        self.write('env/pyvenv.cfg')
        self.write('env/share/doc/index.html')
        self.write('python/lib/site-packages/tool/index.html')
        self.write('reports/CACHEDIR.TAG', 'Signature: 8a477f597d28d172789f06886806bc55\n')
        self.write('reports/index.html')
        self.assertEqual(self.applications(), {'phone'})

    def test_similar_project_folders_still_count(self):
        # A monorepo with its own bin/ and packages/flutter, and folders that
        # merely share a name with a cache.
        self.write('mono/bin/flutter')
        self.write('mono/packages/flutter/pubspec.yaml', FLUTTER)
        self.write('hosted/admin/shop/package.json', WEB)
        self.write('git/viewer/package.json', WEB)
        self.write('caches/service/pom.xml')
        self.write('dists/site/index.html')
        self.write('mod/api/pom.xml')
        self.write('tagged/CACHEDIR.TAG', 'something else')
        self.write('tagged/index.html')
        # Applications beside a cache in the same folder are kept too.
        self.pub_cache('tools')
        self.write('tools/app/pubspec.yaml', FLUTTER)
        # An outer repository commonly ignores the application repositories.
        self.write('.gitignore', 'ignored/\n')
        self.write('ignored/pom.xml')
        self.assertEqual(self.applications(), {
            'mono/packages/flutter', 'hosted/admin/shop', 'git/viewer', 'caches/service', 'dists/site',
            'mod/api', 'tagged', 'tools/app', 'ignored'})

    def test_a_project_opened_inside_an_sdk_is_not_hidden(self):
        self.flutter_sdk('')
        self.assertIn('packages/extra_0', self.applications())

    def previous_project(self, copies=495):
        self.write('phone/pubspec.yaml', FLUTTER)
        half = copies//2
        folders = (self.flutter_sdk('phone/.tools/flutter/', half)
                   + self.pub_cache('phone/.tools/cache', copies-half))
        return {'checks': previous_checks(['phone', *folders]), 'preferences': {'mobile_e2e': 'maestro'}}, folders

    def test_saved_checks_for_copies_are_removed_and_the_users_are_kept(self):
        cfg, folders = self.previous_project()
        self.assertEqual(len(cfg['checks']), 1488)
        edited = next(c for c in cfg['checks'] if c['cwd'] == folders[4] and c['name'].startswith('flutter_tests'))
        edited['command'] = ['flutter', 'test', '--tags', 'mine']
        slower = next(c for c in cfg['checks'] if c['cwd'] == folders[-1] and c['name'].startswith('flutter_analyze'))
        slower['timeout_seconds'] = 900
        written = {'name': 'sdk_smoke', 'cwd': folders[0], 'command': ['flutter', 'test', 'smoke'], 'timeout_seconds': 60}
        renamed = {'name': 'my_tests', 'cwd': folders[1], 'command': ['flutter', 'test'], 'timeout_seconds': 1200}
        cfg['checks'][10:10] = [written, renamed]
        before = copy.deepcopy(cfg)

        after, changed = workspace_checks.refresh(self.root, cfg)

        self.assertTrue(changed)
        self.assertEqual(cfg, before)
        self.assertEqual([c for c in after['checks'] if c['cwd'] != 'phone'], [written, renamed, edited, slower])
        self.assertEqual([c for c in after['checks'] if c['cwd'] == 'phone'], previous_checks(['phone']))
        self.assertEqual(after['project']['discovered_roots']['flutter'], ['phone'])
        removed = workspace_checks.removed_copy_checks(self.root, before, after)
        self.assertEqual(len(removed), 1488-3-2)
        self.assertIn('Removed 1483 checks', workspace_checks.removal_notice(removed))
        again, changed = workspace_checks.refresh(self.root, after)
        self.assertFalse(changed)
        self.assertEqual(workspace_checks.removed_copy_checks(self.root, after, again), [])

    def test_an_edited_check_of_a_copy_does_not_replace_the_applications(self):
        folder = self.flutter_sdk('a/', 1)[0]
        self.write('z/deep/down/phone/pubspec.yaml', FLUTTER)
        cfg = {'checks': previous_checks([folder])}
        cfg['checks'][1]['command'] = ['flutter', 'test', 'mine']
        cfg['checks'].append({'name': 'flutter_tests__1', 'cwd': '.', 'command': ['make'], 'timeout_seconds': 9})
        after, _ = workspace_checks.refresh(self.root, cfg)
        names = {c['name']: c['cwd'] for c in after['checks']}
        self.assertEqual(names, {'flutter_tests': folder, 'flutter_tests__1': '.', 'flutter_tests__2': 'z/deep/down/phone',
                                 'flutter_analyze': 'z/deep/down/phone', 'mobile_e2e': 'z/deep/down/phone'})
        self.assertEqual(workspace_checks.refresh(self.root, after)[0]['checks'], after['checks'])

    def test_a_deleted_application_is_not_reported_as_a_copy(self):
        self.write('phone/pubspec.yaml', FLUTTER)
        cfg = {'checks': previous_checks(['phone', 'gone'])}
        after, _ = workspace_checks.refresh(self.root, cfg)
        self.assertEqual(workspace_checks.removed_copy_checks(self.root, cfg, after), [])

    def test_opening_gaston_saves_the_clean_list_and_says_so_once(self):
        cfg, _ = self.previous_project(4)
        cfg['preferences'].update(builder='codex', reviewer='codex')
        saved = self.root/'config.json'
        saved.write_text(json.dumps(cfg), encoding='utf-8')

        class Opened(Exception):
            pass

        def start():
            output = io.StringIO()
            with (patch.object(eng, 'ROOT', self.root), patch.object(eng, 'CFG_FILE', saved),
                  patch.object(eng, 'command_exists', return_value=True),
                  patch.object(eng.workspace_git, 'prepare_tracking'),
                  patch.object(eng, 'ensure_local_context', side_effect=Opened),
                  contextlib.redirect_stdout(output), self.assertRaises(Opened)):
                eng.chat_command('codex', role='builder')
            return output.getvalue()

        self.assertIn('Removed 12 checks that Gaston had generated for 4 folders', start())
        self.assertEqual(len(json.loads(saved.read_text(encoding='utf-8'))['checks']), 3)
        self.assertNotIn('Removed', start())

    def test_a_slow_setup_scan_says_what_it_does_in_the_chosen_language(self):
        for lang, expected in (('en', 'Still looking for the applications in this project ('),
                               ('fr', 'Toujours en cours : recherche des applications du projet (')):
            output, find = io.StringIO(), stack_inventory.discover
            quick = functools.partial(setup_wizard.ui.slow_step, first=.05)

            def slow(root):
                time.sleep(.3)
                return find(root)

            with (self.subTest(lang=lang), patch.object(setup_wizard.ui, 'slow_step', quick),
                  patch.object(stack_inventory, 'discover', slow),
                  patch.object(setup_wizard, 'ok_bin', return_value=False), contextlib.redirect_stdout(output)):
                setup_flow.run_setup(self.root, {}, interactive=False, maestro_setup=None, playwright_setup=None,
                                     config_file=self.root/'config.json', local=self.root/'local', language=lang)
                self.assertIn(expected, output.getvalue())

    def unfinished(self, blockers, project):
        local, config = self.root/'local', self.root/'config.json'
        local.mkdir(exist_ok=True)
        checks = [{'name': 'Git installed', 'status': 'OK', 'action': None}]
        checks += [{'name': text, 'status': 'MISSING', 'action': text} for text in blockers]
        (local/'setup-status.json').write_text(json.dumps(
            {'ready': False, 'project': str(self.root), 'blockers': blockers, 'checks': checks}), encoding='utf-8')
        (local/'setup-progress.json').write_text(json.dumps(
            {'state': 'incomplete', 'workspace': str(self.root)}), encoding='utf-8')
        config.write_text(json.dumps({
            'project': project, 'models': {'codex_builder': 'a', 'codex_reviewer': 'a'},
            'reasoning': {'codex_builder': 'low', 'codex_reviewer': 'low'},
            'preferences': {'builder': 'codex', 'reviewer': 'codex', 'models_configured': True}}), encoding='utf-8')
        return local, config

    def open_after_update(self, local, config):
        output = io.StringIO()
        with (patch.object(eng, 'ROOT', self.root), patch.object(eng, 'LOCAL', local),
              patch.object(eng, 'CFG_FILE', config), contextlib.redirect_stdout(output)):
            eng.require_setup_complete()
        return output.getvalue()

    def test_plain_dev_finishes_a_setup_that_only_missed_the_project_choice(self):
        self.write('phone/pubspec.yaml', FLUTTER)
        self.write('api/pom.xml')
        self.flutter_sdk('phone/tools/flutter/')
        local, config = self.unfinished([setup_wizard.PROJECT_CHOICES['Flutter']],
                                        {'java_root': 'api', 'flutter_root': None})
        self.assertIn('Setup complete. Flutter project: phone.', self.open_after_update(local, config))
        project = json.loads(config.read_text(encoding='utf-8'))['project']
        self.assertEqual(project, {'java_root': 'api', 'flutter_root': 'phone'})
        status = json.loads((local/'setup-status.json').read_text(encoding='utf-8'))
        self.assertEqual((status['ready'], status['blockers'], {c['status'] for c in status['checks']}), (True, [], {'OK'}))
        self.assertEqual(self.open_after_update(local, config), '')

    def test_several_real_applications_do_not_keep_setup_incomplete(self):
        self.write('one/pubspec.yaml', FLUTTER)
        self.write('two/pubspec.yaml', FLUTTER)
        local, config = self.unfinished([setup_wizard.PROJECT_CHOICES['Flutter']], {'flutter_root': None})
        self.assertIn('Every detected application is available', self.open_after_update(local, config))
        self.assertIsNone(json.loads(config.read_text(encoding='utf-8'))['project']['flutter_root'])

    def test_a_missing_test_tool_from_an_older_setup_no_longer_stops_dev(self):
        local, config = self.unfinished(['Web Chromium'], {'java_root': None, 'flutter_root': None})
        self.assertIn('stay blocked until they are installed: Web Chromium', self.open_after_update(local, config))
        status = json.loads((local/'setup-status.json').read_text(encoding='utf-8'))
        self.assertTrue(status['ready'])
        self.assertEqual([c['status'] for c in status['checks']], ['OK', 'OPTIONAL'])

    def test_other_missing_setup_still_stops(self):
        self.write('phone/pubspec.yaml', FLUTTER)
        local, config = self.unfinished([setup_wizard.PROJECT_CHOICES['Flutter'], 'Run codex login'],
                                        {'flutter_root': None})
        before = (local/'setup-status.json').read_bytes(), config.read_bytes()
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises((SystemExit, RuntimeError)):
            self.open_after_update(local, config)
        self.assertEqual(((local/'setup-status.json').read_bytes(), config.read_bytes()), before)

    def git(self, folder, *args):
        subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.com', '-c', 'commit.gpgsign=false',
                        '-c', 'protocol.file.allow=always', *args], cwd=self.root/folder, check=True, capture_output=True)

    def repository(self, folder):
        self.git(folder, 'init', '-q')
        self.git(folder, 'add', '-A')
        self.git(folder, 'commit', '-qm', 'start')

    def cloned_sdk(self, where):
        # Hidden or not, and as earlier versions saved it: its folders are project roots.
        packages = self.flutter_sdk(f'{where}/')
        self.repository(where)
        return {'discovered_roots': {'flutter': ['phone', *packages], 'web': [], 'java': []}}

    def names(self, project=None):
        return [repo.relative_to(self.root).as_posix() for repo in workspace_git.repositories(self.root, project)]

    def test_a_cloned_sdk_is_not_a_project_repository(self):
        for number, where in enumerate(('.tools/flutter', 'tools/flutter')):
            with self.subTest(where=where):
                self.root = self.root/str(number)
                self.write('phone/pubspec.yaml', FLUTTER)
                self.write('phone/.gitignore', '.tools/\n')
                self.repository('phone')
                saved = self.cloned_sdk(f'phone/{where}')
                self.assertEqual(self.names(saved), ['phone'])
                self.assertEqual(self.names(), ['phone'])
                self.assertEqual(workspace_git.tracked_roots(self.root, saved)[1], [])
                # Nor does an SDK that Git does not ignore count as thousands of new files.
                before = workspace_git.fingerprint(self.root, saved)
                self.write(f'phone/{where}/bin/cache/stamp', 'new')
                self.assertEqual(workspace_git.existing_changes(self.root, saved), {})
                self.assertEqual(workspace_git.fingerprint(self.root, saved), before)
                self.write('phone/lib/main.dart', 'void main() {}')
                self.assertEqual(list(workspace_git.existing_changes(self.root, saved)), ['phone/lib/main.dart'])
                self.assertNotEqual(workspace_git.fingerprint(self.root, saved), before)

    def test_a_cloned_sdk_beside_unversioned_applications(self):
        self.write('phone/pubspec.yaml', FLUTTER)
        saved = self.cloned_sdk('flutter')
        self.assertEqual(workspace_git.prepare_tracking(self.root, saved), 'filesystem')
        self.write('flutter/bin/cache/stamp', 'new')
        self.assertEqual(workspace_git.existing_changes(self.root, saved), {})
        self.write('phone/lib/main.dart', 'void main() {}')
        self.assertEqual(list(workspace_git.existing_changes(self.root, saved)), ['phone/lib/main.dart'])

    def test_a_baseline_made_while_the_sdk_counted_as_a_repository_still_works(self):
        self.write('phone/pubspec.yaml', FLUTTER)
        saved = self.cloned_sdk('flutter')
        with patch.object(workspace_git, 'is_dependency_copy', return_value=False), \
                patch.object(workspace_git, 'in_dependency_copy', return_value=False):
            self.assertEqual(self.names(saved), ['flutter'])
            self.assertEqual(workspace_git.prepare_tracking(self.root, saved), 'mixed')
        self.assertEqual(self.names(saved), [])
        self.assertEqual(workspace_git.existing_changes(self.root, saved), {})

    def test_submodules_nested_and_selected_repositories_still_count(self):
        self.write('library/pubspec.yaml', FLUTTER)
        self.repository('library')
        self.write('app/pubspec.yaml', FLUTTER)
        self.repository('app')
        self.git('app', 'submodule', 'add', '-q', str(self.root/'library'), 'packages/library')
        self.write('app/server/pom.xml')
        self.repository('app/server')
        self.assertEqual(self.names(), ['app', 'app/packages/library', 'app/server', 'library'])
        self.cloned_sdk('sdk')
        self.assertEqual(self.names({'flutter_root': 'sdk/packages/extra_0'}),
                         ['app', 'app/packages/library', 'app/server', 'library', 'sdk'])


if __name__ == '__main__':
    unittest.main()
