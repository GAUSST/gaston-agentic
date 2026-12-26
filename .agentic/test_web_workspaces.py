"""Applications in an npm, pnpm or Yarn workspace use packages installed at its root."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import native_stack
import playwright_tools
import visual_web
import web_acceptance
import workspace_checks


class SharedDependencyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()/'shop'
        self.app = self.root/'apps/site'
        self.write(self.root/'package.json', json.dumps({'private': True, 'workspaces': ['apps/*']}))
        for name in ('@playwright/test/package.json', '@playwright/test/cli.js', 'vite/bin/vite.js'):
            self.write(self.root/'node_modules'/name, '{}')
        self.write(self.app/'package.json', json.dumps({'scripts': {'test': 'vitest run', 'lint': 'eslint .'}}))
        self.write(self.app/'playwright.config.ts', "export default {webServer: {command: 'npm start'}}")
        self.write(self.app/'e2e/home.spec.ts', "test('home', async () => {})")
        which = patch('shutil.which', side_effect=lambda name, *a, **k: '/usr/bin/'+name)
        which.start(); self.addCleanup(which.stop)
        self.calls = []

    def write(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def execute(self, argv, **kwargs):
        self.calls.append((argv, kwargs['cwd']))
        return {'exit_code': 0, 'stdout': '3 passed', 'stderr': ''}

    def test_local_scripts_run_in_the_application(self):
        result = web_acceptance.run_local(self.root, 'apps/site', execute=self.execute)
        self.assertEqual(result['status'], 'pass', result)
        self.assertEqual({cwd for _, cwd in self.calls}, {self.app})

    def test_browser_specs_use_the_shared_runner(self):
        result = web_acceptance.run_browser(self.root, 'apps/site', execute=self.execute)
        self.assertEqual(result['status'], 'pass', result)
        self.assertEqual(self.calls[0][0][1], str(self.root/'node_modules/@playwright/test/cli.js'))
        self.assertEqual(self.calls[0][1], self.app)

    def test_setup_and_visual_review_find_the_shared_packages(self):
        self.assertTrue(playwright_tools.package_installed(self.root))
        self.assertEqual(playwright_tools.test_workspace(self.root), self.app)
        contract = visual_web._contract(self.root, 'apps/site', ['/'], [1440], 900, False)
        self.assertEqual(contract[2:4], (self.root/'node_modules/vite/bin/vite.js', self.root/'node_modules/@playwright/test'))

    def test_an_application_copy_wins_over_the_shared_one(self):
        own = self.app/'node_modules/@playwright/test/cli.js'
        self.write(own, '')
        self.assertEqual(workspace_checks.installed_package(self.root, self.app, '@playwright/test/cli.js'), own)

    def test_packages_outside_the_workspace_are_not_used(self):
        self.assertIsNone(workspace_checks.installed_package(self.app, self.app, '@playwright/test/cli.js'))
        result = web_acceptance.run_local(self.app, '.', execute=self.execute)
        self.assertEqual(result['status'], 'blocked')
        self.assertFalse(self.calls)

    def test_native_prerequisites_follow_declared_workspaces_only(self):
        self.assertTrue(native_stack.javascript_dependencies_present(self.app))
        self.write(self.root/'package.json', '{"private": true}')
        self.assertFalse(native_stack.javascript_dependencies_present(self.app))


if __name__ == '__main__':
    unittest.main()
