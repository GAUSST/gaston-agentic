"""Downloaded SDKs and package caches inside a project are not its applications."""
import contextlib
import copy
import functools
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import eng
import setup_wizard
import stack_inventory
import workspace_checks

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
                setup_wizard.setup_preview(self.root, {}, lang, interactive=False)
                self.assertIn(expected, output.getvalue())


if __name__ == '__main__':
    unittest.main()
