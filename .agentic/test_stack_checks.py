"""Every kind of project gets a check that its work can be accepted with."""
import json
from pathlib import Path
import tempfile
import unittest

import backend_runner
import native_stack
import stack_inventory
import verification_brief
import workspace_checks


class ProjectCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def write(self, name, text=''):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(text) if isinstance(text, dict) else text, encoding='utf-8')

    def labels(self):
        return {row['path']: row['technologies'] for row in stack_inventory.discover(self.root)}

    def plan(self, *paths, **task):
        return verification_brief.produce(self.root, task, {'changed_files': list(paths)}, {'checks': []})


class WebApplicationTests(ProjectCase):
    """A folder that only holds browser tests is not one more web application."""

    def application(self, own_tests=False):
        self.write('shop/package.json', {'dependencies': {'react': '19', 'react-dom': '19', 'vite': '7'}})
        self.write('shop/index.html', '<div id="root"></div>')
        self.write('shop/src/App.tsx', '1')
        if own_tests:
            self.write('shop/playwright.config.ts', 'x')
            self.write('shop/tests/home.spec.ts', 'x')

    def suite(self, name, package=True):
        if package:
            self.write(f'shop/gates/{name}/package.json',
                       {'devDependencies': {'@playwright/test': '1.60'}, 'scripts': {'test': 'playwright test'}})
        self.write(f'shop/gates/{name}/playwright.config.ts', 'x')
        self.write(f'shop/gates/{name}/tests/{name}.spec.ts', 'x')

    def gates(self, plan):
        return sorted(c['cwd'] for c in plan['selected_checks'] if c['name'].startswith('web_e2e'))

    def test_test_folders_are_not_applications(self):
        for package in (True, False):
            with self.subTest(package=package):
                self.setUp()
                self.application()
                self.suite('hosted', package)
                self.suite('responsive', package)
                self.assertEqual(workspace_checks.web_projects(self.root), ['shop'])
                self.assertEqual([p for p, labels in self.labels().items() if 'Web frontend / full stack' in labels], ['shop'])

    def test_their_tests_count_for_the_application(self):
        self.application()
        self.suite('hosted')
        self.suite('responsive')
        plan = self.plan('shop/src/App.tsx')
        self.assertEqual(plan['missing_gates'], [], plan)
        self.assertEqual(self.gates(plan), ['shop/gates/hosted', 'shop/gates/responsive'])

    def test_own_tests_come_first_and_a_changed_suite_is_added(self):
        self.application(own_tests=True)
        self.suite('hosted')
        self.assertEqual(self.gates(self.plan('shop/src/App.tsx')), ['shop'])
        self.assertIn('shop/gates/hosted', self.gates(self.plan('shop/gates/hosted/tests/hosted.spec.ts')))

    def test_a_suite_on_its_own_stays_a_project(self):
        self.write('package.json', {'devDependencies': {'@playwright/test': '1.60'}})
        self.write('playwright.config.ts', 'x')
        self.write('tests/a.spec.ts', 'x')
        self.assertEqual(workspace_checks.web_projects(self.root), ['.'])

    def test_a_second_real_application_is_still_counted(self):
        self.application()
        self.write('shop/admin/package.json', {'dependencies': {'next': '16', 'react': '19'},
                                               'devDependencies': {'@playwright/test': '1.60'}})
        self.write('shop/admin/app/page.tsx', '1')
        self.assertEqual(sorted(workspace_checks.web_projects(self.root)), ['shop', 'shop/admin'])

    def test_flutter_web_folder_belongs_to_the_flutter_app(self):
        self.write('app/pubspec.yaml', 'name: app\ndependencies:\n  flutter:\n    sdk: flutter\n')
        self.write('app/web/index.html', 'x')
        self.assertEqual(self.labels(), {'app': ['Flutter']})
        self.assertEqual(workspace_checks.web_projects(self.root), [])

    def test_component_library_needs_no_page(self):
        self.write('package.json', {'name': 'ui', 'peerDependencies': {'react': '19'},
                                    'devDependencies': {'react-dom': '19', 'vitest': '3'}, 'scripts': {'test': 'vitest run'}})
        self.write('src/Button.tsx', '1')
        plan = self.plan('src/Button.tsx')
        self.assertEqual(plan['missing_gates'], [], plan)
        self.assertEqual([c['name'] for c in plan['selected_checks']], ['native_unit'])


class AndroidTests(ProjectCase):
    def android(self):
        self.write('settings.gradle.kts', 'include(":app", ":shared")')
        self.write('build.gradle.kts', 'plugins { alias(libs.plugins.android.application) apply false }')
        self.write('app/build.gradle.kts', 'plugins { id("com.android.application") }')
        self.write('shared/build.gradle.kts', 'plugins { kotlin("jvm") }')
        self.write('gradlew', 'x')

    def test_android_is_not_a_java_backend(self):
        self.android()
        self.assertEqual(self.labels(), {'.': ['Android']})
        self.assertEqual(backend_runner.discover(self.root), [])
        plan = self.plan('app/src/main/java/a/api/UserController.kt')
        self.assertEqual(plan['missing_gates'], [], plan)
        self.assertEqual([c['name'] for c in plan['selected_checks']], ['native_unit'])
        self.assertIn('testDebugUnitTest', plan['selected_checks'][0]['command'])

    def test_a_server_beside_the_app_keeps_its_java_checks(self):
        self.android()
        self.write('server/build.gradle.kts', 'plugins { id("org.springframework.boot") }')
        self.write('server/settings.gradle.kts', '')
        self.write('server/src/main/java/a/A.java', 'class A {}')
        self.assertEqual([row['path'] for row in backend_runner.discover(self.root)], ['server'])

    def test_plain_gradle_stays_java(self):
        self.write('build.gradle', "plugins { id 'java' }")
        self.write('src/main/java/a/A.java', 'class A {}')
        self.assertEqual(self.labels(), {'.': ['Java / JVM']})
        self.assertEqual([row['path'] for row in backend_runner.discover(self.root)], ['.'])


class OtherLanguageTests(ProjectCase):
    def test_each_language_uses_the_command_its_project_shows(self):
        cases = {
            'Go': ({'go.mod': 'module x', 'main.go': ''}, 'main.go', ['go', 'test']),
            'Rust': ({'Cargo.toml': '[package]\nname="x"', 'src/lib.rs': ''}, 'src/lib.rs', ['cargo', 'test']),
            '.NET': ({'App.csproj': '<Project/>', 'A.cs': ''}, 'A.cs', ['dotnet', 'test']),
            'Swift / Apple': ({'Package.swift': '', 'Sources/A.swift': ''}, 'Sources/A.swift', ['swift', 'test']),
            'Ruby': ({'Gemfile': '', '.rspec': '', 'lib/a.rb': ''}, 'lib/a.rb', ['bundle', 'exec', 'rspec']),
            'JavaScript / TypeScript package': ({'package.json': '{"scripts":{"test":"node --test"}}', 'index.js': ''},
                                                'index.js', ['node', '--test']),
        }
        for label, (files, changed, command) in cases.items():
            with self.subTest(label=label):
                self.setUp()
                for name, text in files.items():
                    self.write(name, text)
                self.assertEqual(self.labels(), {'.': [label]})
                plan = self.plan(changed)
                self.assertEqual(plan['missing_gates'], [], plan)
                self.assertEqual(plan['selected_checks'][0]['command'][:len(command)], command)

    def test_a_declared_command_wins(self):
        self.write('go.mod', 'module x')
        self.write('main.go')
        self.write('gaston-native-tests.json', {'version': 1, 'checks': {'native_unit': {'argv': ['make', 'test'], 'reports': ['out.xml']}}})
        self.assertEqual(self.plan('main.go')['selected_checks'][0]['command'], ['make', 'test'])

    def test_a_script_that_does_more_is_not_shortened(self):
        for script, expected in (('jest src "--testNamePattern=a b"', ['src', '--testNamePattern=a b']), ('npx vitest run src', ['src']),
                                 ('node --test "test/**/*.js"', ['test/**/*.js']), ('jest && node check.js', None), ('tsc; vitest', None),
                                 ('CI=1 jest', None), ('jest $FILES', None), ('vitest --reporter=dot', None)):
            with self.subTest(script=script):
                self.write('package.json', {'scripts': {'test': script}})
                found = native_stack.suggest(self.root, '.', {'JavaScript / TypeScript package'})
                self.assertEqual(found and found['argv'][-len(expected or [1]):], expected)
        self.write('package.json', {'scripts': {'pretest': 'build', 'test': 'jest'}})
        self.assertIsNone(native_stack.suggest(self.root, '.', {'JavaScript / TypeScript package'}))

    def test_an_unreadable_declaration_is_not_guessed_around(self):
        self.write('go.mod', 'module x')
        self.write('main.go')
        self.write('gaston-native-tests.json', '{broken')
        self.assertEqual(native_stack.contracts(self.root, '.'), {})
        self.assertTrue(self.plan('main.go')['missing_gates'])

    def test_unknown_stack_names_one_missing_check(self):
        self.write('main.tf', 'x')
        self.assertEqual(self.plan('main.tf')['missing_gates'], ['native_unit:. (gaston-native-tests.json)'])
        self.write('gaston-native-tests.json', {'version': 1, 'checks': {'native_unit': {'argv': ['make', 'test'], 'reports': ['out.xml']}}})
        self.assertEqual(self.plan('main.tf')['missing_gates'], [])

    def test_documentation_alone_needs_no_tests(self):
        self.write('go.mod', 'module x')
        self.write('README.md', 'x')
        self.assertEqual(self.plan('README.md')['missing_gates'], [])


if __name__ == '__main__':
    unittest.main()
