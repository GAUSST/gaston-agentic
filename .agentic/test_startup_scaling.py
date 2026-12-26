"""Opening Gaston stays quick, and explains itself, in projects with thousands of folders."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import stack_inventory
import terminal_ui
import workspace_checks
import workspace_git

REPORTS = 300


class StartupScanTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='Gaston scan ')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()

    def write(self, name, text=''):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')

    def reports(self):
        for number in range(REPORTS):
            self.write(f'reports/run-{number}/index.html')

    def comparisons(self, scan):
        compare = Path.is_relative_to
        with patch.object(Path, 'is_relative_to', autospec=True, side_effect=compare) as calls:
            found = scan(self.root)
        self.assertEqual(len(found), REPORTS)
        return calls.call_count

    def test_scans_do_not_compare_every_folder_with_every_other(self):
        self.reports()
        for scan in (workspace_checks.web_projects, stack_inventory.discover):
            with self.subTest(scan=scan.__name__):
                # Comparing all pairs needs about 45,000 comparisons here.
                self.assertLess(self.comparisons(scan), REPORTS * 10)

    def test_many_flutter_packages_are_inventoried_without_comparing_all_pairs(self):
        # A Flutter SDK copy alone brings several hundred packages.
        for number in range(REPORTS):
            self.write(f'sdk/packages/p{number}/pubspec.yaml', 'flutter:\n')
            self.write(f'sdk/packages/p{number}/lib/main.dart')
        self.assertLess(self.comparisons(stack_inventory.discover), REPORTS * 10)

    def test_git_is_asked_once_per_repository(self):
        self.reports()
        subprocess.run(['git', 'init', '-q', str(self.root)], check=True)
        subprocess.run(['git', 'init', '-q', str(self.root/'reports/run-7')], check=True)
        web = workspace_checks.web_projects(self.root)
        with patch.object(workspace_git, '_run', wraps=workspace_git._run) as git:
            found = workspace_git.repositories(self.root, {'discovered_roots': {'web': web}})
        self.assertEqual(found, [self.root, self.root/'reports/run-7'])
        self.assertEqual(git.call_count, 2)

    def test_folders_outside_every_repository_are_still_reported(self):
        self.write('site/index.html')
        self.write('api/pom.xml')
        subprocess.run(['git', 'init', '-q', str(self.root/'api')], check=True)
        repos, missing = workspace_git.tracked_roots(
            self.root, {'discovered_roots': {'web': ['site'], 'java': ['api']}})
        self.assertEqual((repos, missing), ([self.root/'api'], ['site']))

    def test_nested_pages_and_generated_native_folders_stay_excluded(self):
        self.write('app/package.json', json.dumps({'dependencies': {'react-dom': '19.0.0'}}))
        self.write('app/public/help/index.html')
        self.write('app-docs/index.html')
        self.write('app-docs/guide/index.html')
        self.write('phone/pubspec.yaml', 'flutter:\n')
        self.write('phone/android/build.gradle')
        self.write('phone/android/app/index.html')
        self.assertEqual(workspace_checks.web_projects(self.root)[:2], ['app', 'app-docs'])
        self.assertEqual({row['path']: row['technologies'] for row in stack_inventory.discover(self.root)}, {
            'app': ['Web frontend / full stack'], 'app-docs': ['Static website'], 'phone': ['Flutter']})


class SlowStepTests(unittest.TestCase):
    def run_step(self, seconds):
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            with terminal_ui.slow_step('looking for the applications', first=.2, every=30):
                time.sleep(seconds)
        return output.getvalue()

    def test_only_a_slow_step_is_announced(self):
        self.assertEqual(self.run_step(0), '')
        self.assertIn('Still looking for the applications (', self.run_step(1))

    def test_errors_still_reach_the_caller(self):
        with self.assertRaisesRegex(ValueError, 'broken'):
            with terminal_ui.slow_step('checking'):
                raise ValueError('broken')


if __name__ == '__main__':
    unittest.main()
