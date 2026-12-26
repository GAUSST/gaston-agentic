"""Build wrappers, background children, test counts and interrupted input."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import backend_runner
import eng
import native_test_runner
import setup_wizard
import web_acceptance

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

LEAVES_A_SERVER = ("import subprocess,sys;subprocess.Popen([sys.executable,'-c','import time;time.sleep(40)']);"
                   "print('finished')")


class Folder(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def write(self, name, text=''):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path


@unittest.skipIf(os.name == 'nt', 'Windows has no executable mode bit')
class WrapperTests(Folder):
    def test_wrapper_without_its_mode_bit_runs_through_the_shell(self):
        wrapper = self.write('gradlew', '#!/bin/sh\necho "wrapper $1"\n')
        wrapper.chmod(0o644)
        command = backend_runner.wrapper_command(wrapper)
        result = subprocess.run([*command, 'check'], capture_output=True, text=True)
        self.assertEqual(result.stdout, 'wrapper check\n')
        self.assertFalse(os.access(wrapper, os.X_OK), 'The project file must stay as it was')
        self.assertEqual(native_test_runner._native_maven_command(self.root, self.root, ['./gradlew', 'test'], {}),
                         [*command, 'test'])
        wrapper.chmod(0o755)
        self.assertEqual(backend_runner.wrapper_command(wrapper), [str(wrapper)])
        self.assertIsNone(backend_runner.wrapper_command(self.root/'mvnw'))

    def test_managed_gradle_run_uses_it(self):
        self.write('build.gradle')
        self.write('gradlew', '#!/bin/sh\necho "BUILD SUCCESSFUL"\n').chmod(0o644)
        with patch.object(backend_runner, '_wrapper_distribution_cached', return_value=True), \
             patch.object(backend_runner, 'installed_jdks', return_value=[]):
            result = backend_runner._run(self.root, '.', goal='test')
        self.assertEqual(result['exit_code'], 0, result)
        self.assertEqual(result['runner'], 'gradlew')


class MobileBuildTests(Folder):
    def test_mobile_android_folders_are_not_backends(self):
        self.write('app/pubspec.yaml', 'dependencies:\n  flutter:\n    sdk: flutter\n')
        self.write('native/package.json', '{"dependencies": {"react-native": "1"}}')
        for name in ('app/android/build.gradle', 'app/android/app/build.gradle', 'native/android/build.gradle',
                     'api/build.gradle', 'kiosk/android/build.gradle.kts'):
            self.write(name)
        found = [row['path'] for row in backend_runner.discover(self.root)]
        self.assertEqual(found, ['api', 'kiosk/android'])
        self.assertEqual(sorted(setup_wizard.discover_stacks(self.root)['java']), found)


class BackgroundChildTests(Folder):
    def test_finished_command_keeps_its_result(self):
        started = time.monotonic()
        with contextlib.redirect_stdout(io.StringIO()):
            result = eng.run_process([sys.executable, '-c', LEAVES_A_SERVER], self.root/'run.log', timeout=20)
        self.assertEqual(result.returncode, 0, result)
        self.assertIn('finished', result.stdout)
        self.assertLess(time.monotonic()-started, 15)

    def test_finished_web_script_keeps_its_result(self):
        started = time.monotonic()
        result = web_acceptance.execute_owned([sys.executable, '-c', LEAVES_A_SERVER], cwd=self.root,
                                              env=dict(os.environ), timeout=20)
        self.assertEqual(result['exit_code'], 0, result)
        self.assertIn('finished', result['stdout'])
        self.assertLess(time.monotonic()-started, 15)


class TestCountTests(Folder):
    def run_script(self, output):
        self.write('package.json', '{"scripts": {"test": "ava", "lint": "eslint ."}, "devDependencies": {"vite": "7"}}')
        (self.root/'node_modules').mkdir(exist_ok=True)
        with patch.object(web_acceptance.shutil, 'which', return_value='/usr/bin/npm'):
            return web_acceptance.run_local(self.root, '.', local_check='test',
                execute=lambda *a, **k: {'exit_code': 0, 'stdout': output, 'stderr': ''})['status']

    def test_only_a_real_zero_means_no_tests(self):
        for output in ('  10 tests passed', '1,200 tests passed', '110 tests passed'):
            self.assertEqual(self.run_script(output), 'pass', output)
        for output in ('  0 tests passed', 'No tests found'):
            self.assertEqual(self.run_script(output), 'blocked', output)


class InterruptedInputTests(unittest.TestCase):
    def test_closed_input_or_ctrl_c_ends_with_a_message(self):
        import gaston_cli
        for error in (EOFError, KeyboardInterrupt):
            with self.subTest(error=error.__name__), tempfile.TemporaryDirectory() as folder, \
                 patch.dict(os.environ, {'GASTON_ENGINE_MODE': 'auto', 'GASTON_ROOT': folder, 'GASTON_ACTIVE_VERSION': 'v1.0.0'}), \
                 patch.object(sys, 'argv', ['dev', 'init']), \
                 patch.object(gaston_cli, '_central_init', side_effect=error), \
                 contextlib.redirect_stderr(io.StringIO()) as shown:
                self.assertEqual(gaston_cli.main(), 130)
                self.assertIn('run dev init to continue', shown.getvalue())


if __name__ == '__main__':
    unittest.main()
