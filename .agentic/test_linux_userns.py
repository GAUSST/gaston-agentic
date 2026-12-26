"""The Ubuntu namespace setting is explained, and changed only after a yes."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import linux_userns as userns
import network_isolation as isolation

REFUSED = subprocess.CompletedProcess([], 1, '', 'unshare: write failed /proc/self/uid_map: Operation not permitted\n')


class Machine:
    """A stand-in for sudo that applies the commands to temporary files."""

    def __init__(self, folder, *, fix_works=True, sudo_works=True):
        self.setting = Path(folder)/'setting'
        self.config = Path(folder)/'60-gaston-userns.conf'
        self.setting.write_text('1\n')
        self.fix_works = fix_works
        self.sudo_works = sudo_works
        self.calls = []

    def run(self, argv, *, input=None, **_):
        self.calls.append(argv)
        if not self.sudo_works:
            return subprocess.CompletedProcess(argv, 1)
        if argv[1] == 'tee':
            Path(argv[2]).write_text(input)
        elif argv[1] == 'rm':
            Path(argv[-1]).unlink()
        elif argv[1:3] == ['sysctl', '-p']:
            self.setting.write_text(self.config.read_text().split('=')[1].strip() + '\n')
        elif argv[1:3] == ['sysctl', '-w']:
            self.setting.write_text(argv[3].split('=')[1] + '\n')
        else:
            raise AssertionError(argv)
        return subprocess.CompletedProcess(argv, 0)

    def probe(self):
        works = self.fix_works and self.setting.read_text().strip() == '0'
        return None if works else 'refused'


@unittest.skipUnless(os.name == 'posix', 'The setting exists only on Linux')
class OfferTests(unittest.TestCase):
    def offer(self, answer, *, interactive=True, tty=True, sudo='/usr/bin/sudo', lang='en', **machine):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.machine = Machine(folder.name, **machine)
        self.questions = []

        def ask(question, **options):
            self.questions.append((question, options))
            return answer
        output = io.StringIO()
        with patch.object(userns, 'SETTING_FILE', self.machine.setting), \
             patch.object(userns, 'CONFIG_FILE', self.machine.config), \
             patch.object(userns.shutil, 'which', return_value=sudo), \
             patch.object(userns.sys, 'stdin') as stdin, \
             patch.object(userns.subprocess, 'run', side_effect=self.machine.run), \
             contextlib.redirect_stdout(output):
            stdin.isatty.return_value = tty
            result = userns.offer(interactive=interactive, ask=ask, probe=self.machine.probe, lang=lang)
        return result, output.getvalue()

    def assert_untouched(self):
        self.assertEqual(self.machine.calls, [])
        self.assertEqual(self.machine.setting.read_text(), '1\n')
        self.assertFalse(self.machine.config.exists())

    def test_the_default_answer_is_no_and_no_changes_nothing(self):
        result, output = self.offer(False)
        self.assertEqual(result, 'declined')
        self.assertIs(self.questions[0][1]['default'], False)
        self.assert_untouched()
        self.assertIn('every program on this machine', output.replace('\n', ' ').replace('       ', ' '))
        for command in userns.ALLOW_COMMANDS + userns.RESTORE_COMMANDS:
            self.assertIn(command + '\n', output)

    def test_noninteractive_runs_neither_ask_nor_change(self):
        for options in ({'interactive': False}, {'tty': False}):
            result, _ = self.offer(True, **options)
            self.assertEqual((result, self.questions), ('not_attempted', []))
            self.assert_untouched()

    def test_yes_applies_and_keeps_the_setting(self):
        self.assertEqual(self.offer(True)[0], 'applied')
        self.assertEqual(self.machine.setting.read_text(), '0\n')
        self.assertEqual(self.machine.config.read_text(), userns.CONFIG_LINE + '\n')

    def test_a_change_that_does_not_help_is_undone(self):
        result, output = self.offer(True, fix_works=False)
        self.assertEqual(result, 'failed')
        self.assertEqual(self.machine.setting.read_text(), '1\n')
        self.assertFalse(self.machine.config.exists())
        self.assertIn('protection was restored', output)

    def test_a_refused_password_changes_nothing_and_is_not_asked_twice(self):
        result, output = self.offer(True, sudo_works=False)
        self.assertEqual((result, len(self.machine.calls)), ('failed', 1))
        self.assertIn('was not changed', output)

    def test_without_sudo_the_commands_are_shown_and_nothing_is_offered(self):
        result, output = self.offer(True, sudo=None)
        self.assertEqual((result, self.questions), ('manual', []))
        self.assertIn(userns.ALLOW_COMMANDS[0], output)
        self.assert_untouched()

    def test_french_setup_explains_it_in_french(self):
        _, output = self.offer(False, lang='fr')
        self.assertIn('Compromis', output)
        self.assertNotIn('Tradeoff', output)


@unittest.skipUnless(os.name == 'posix', 'The setting exists only on Linux')
class DetectionTests(unittest.TestCase):
    def restricted(self, content, *, platform='linux', uid=1000):
        with tempfile.TemporaryDirectory() as td:
            setting = Path(td)/'setting'
            if content is not None:
                setting.write_text(content)
            with patch.object(userns, 'SETTING_FILE', setting), patch.object(userns.sys, 'platform', platform), \
                 patch.object(userns.os, 'geteuid', return_value=uid):
                return userns.restricted()

    def test_only_the_actual_setting_counts(self):
        self.assertTrue(self.restricted('1\n'))
        self.assertFalse(self.restricted('0\n'))
        self.assertFalse(self.restricted(None))
        self.assertFalse(self.restricted('1\n', platform='darwin'))
        self.assertFalse(self.restricted('1\n', uid=0))

    def test_a_refused_check_names_the_setting_only_when_it_is_the_cause(self):
        for on in (True, False):
            with patch.object(isolation, 'isolated_command', return_value=['unshare', '--', 'x']), \
                 patch.object(isolation.sys, 'platform', 'linux'), \
                 patch.object(isolation, '_execute_isolated', return_value=REFUSED), \
                 patch.object(isolation, '_host_socket_paths', return_value=[]), \
                 patch.object(isolation, '_workspace_stage', return_value=contextlib.nullcontext()), \
                 patch.object(isolation.subprocess, 'run', return_value=REFUSED), \
                 patch.object(userns, 'restricted', return_value=on):
                record = isolation._run_worker('backend', '.', '.', {}, 5, None, None)
            self.assertEqual((record['status'], record['reason_code']), ('blocked', 'NETWORK_ISOLATION_UNAVAILABLE'))
            self.assertEqual(userns.SETTING in record['reason'], on)
            self.assertEqual('Only the developer decides' in record['reason'], on)
            self.assertIn('no unrestricted retry', record['reason'])

    def test_uninstall_reports_a_remaining_machine_setting(self):
        with tempfile.TemporaryDirectory() as td, patch.object(userns, 'CONFIG_FILE', Path(td)/'x.conf'):
            self.assertIsNone(userns.uninstall_notice())
            userns.CONFIG_FILE.write_text('')
            self.assertIn(userns.SETTING + '=1', userns.uninstall_notice())


@unittest.skipUnless(os.environ.get('GASTON_REAL_USERNS') == '1', 'Changes this machine; disposable CI only')
class RealUbuntuTests(unittest.TestCase):
    """Real refusal, real change and real undo on a disposable Ubuntu machine."""

    def offer(self, answer):
        with patch.object(userns.sys, 'stdin') as stdin:
            stdin.isatty.return_value = True
            return userns.offer(interactive=True, ask=lambda *a, **k: answer, probe=isolation.unavailable_reason)

    def test_refusal_fix_and_undo(self):
        subprocess.run(['sudo', 'sysctl', '-w', userns.SETTING + '=1'], check=True)
        self.assertTrue(userns.restricted())
        self.assertIn('refuses private user namespaces', isolation.unavailable_reason())
        blocked = isolation._run_worker('backend', '.', '.', {}, 30, None, None)
        self.assertEqual(blocked['status'], 'blocked')
        self.assertIn(userns.SETTING, blocked['reason'])
        self.assertEqual(self.offer(False), 'declined')
        self.assertTrue(userns.restricted())
        self.assertEqual(self.offer(True), 'applied')
        self.assertFalse(userns.restricted())
        self.assertIsNone(isolation.unavailable_reason())
        for command in userns.RESTORE_COMMANDS:
            subprocess.run(command, shell=True, check=True)
        self.assertIsNotNone(isolation.unavailable_reason())
        for command in userns.ALLOW_COMMANDS:
            subprocess.run(command, shell=True, check=True)
        self.assertIsNone(isolation.unavailable_reason())
        for command in userns.RESTORE_COMMANDS:
            subprocess.run(command, shell=True, check=True)
        self.assertTrue(userns.restricted())


if __name__ == '__main__':
    unittest.main()
