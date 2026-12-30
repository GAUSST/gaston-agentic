"""The Ubuntu namespace setting is explained, and changed only after a yes."""
import contextlib
import io
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import linux_userns as userns
import network_isolation as isolation

REFUSED = subprocess.CompletedProcess([], 1, '', 'unshare: write failed /proc/self/uid_map: Operation not permitted\n')


class Machine:
    """The files and commands of one Ubuntu machine, without needing one."""

    def __init__(self, folder, *, setting='1', bubblewrap=True, system_profile=False, turned_off=False,
                 permission_works=True, fails=()):
        base = Path(folder)
        self.files = {name: base/name for name in ('SETTING_FILE', 'OLD_CONFIG_FILE', 'BUBBLEWRAP', 'SYSTEM_PROFILE',
                                                   'PROFILE_FILE', 'LAUNCHER')}
        self.setting = self.files['SETTING_FILE']
        self.setting.write_text(('0' if turned_off else setting) + '\n')
        for name, present in (('BUBBLEWRAP', bubblewrap), ('SYSTEM_PROFILE', system_profile), ('OLD_CONFIG_FILE', turned_off)):
            if present:
                self.files[name].write_text('')
        self.permission_works = permission_works
        self.fails = fails
        self.loaded = False
        self.calls = []

    def run(self, argv, *, input=None, **_):
        self.calls.append(argv)
        command = argv[1:]
        if command[0] in self.fails:
            return subprocess.CompletedProcess(argv, 1)
        if command[0] == 'apt-get':
            if 'install' in command:
                self.files['BUBBLEWRAP'].write_text('')
        elif command[0] == 'install':
            Path(command[-1]).write_text(input)
        elif command[0] == 'rm':
            for path in command[2:]:
                Path(path).unlink(missing_ok=True)
        elif command[0] == 'apparmor_parser':
            self.loaded = command[1] == '-r'
        elif command == ['-v']:
            pass
        elif command[:2] == ['sysctl', '-w']:
            self.setting.write_text(command[2].split('=')[1] + '\n')
        else:
            raise AssertionError(argv)
        return subprocess.CompletedProcess(argv, 0)

    def probe(self):
        if self.setting.read_text().strip() == '0':
            return None
        allowed = self.loaded and self.permission_works or self.files['SYSTEM_PROFILE'].exists()
        return None if self.files['BUBBLEWRAP'].exists() and allowed else 'refused'

    def state(self):
        return {name: path.read_text() for name, path in self.files.items() if path.exists()}


@unittest.skipUnless(os.name == 'posix', 'The setting exists only on Linux')
class OfferTests(unittest.TestCase):
    def offer(self, answer, *, interactive=True, tty=True, sudo='/usr/bin/sudo', lang='en', **machine):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.machine = Machine(folder.name, **machine)
        self.before = self.machine.state()
        self.questions = []

        def ask(question, **options):
            self.questions.append((question, options))
            return answer
        output = io.StringIO()
        with patch.multiple(userns, **self.machine.files), \
             patch.object(userns, 'REMOVE_PERMISSION', (('apparmor_parser', '-R', 'x'), (
                 'rm', '-f', str(self.machine.files['PROFILE_FILE']), str(self.machine.files['LAUNCHER'])))), \
             patch.object(userns.shutil, 'which', return_value=sudo), \
             patch.object(userns.sys, 'platform', 'linux'), patch.object(userns.os, 'geteuid', return_value=1000), \
             patch.object(userns.sys, 'stdin') as stdin, \
             patch.object(userns.subprocess, 'run', side_effect=self.machine.run), \
             contextlib.redirect_stdout(output):
            stdin.isatty.return_value = tty
            result = userns.offer(interactive=interactive, ask=ask, probe=self.machine.probe, lang=lang)
        return result, ' '.join(output.getvalue().split())

    def installed(self):
        return {name for name in ('PROFILE_FILE', 'LAUNCHER') if self.machine.files[name].exists()}

    def test_yes_adds_the_permission_and_keeps_the_protection_on(self):
        result, output = self.offer(True)
        self.assertEqual(result, 'applied')
        self.assertEqual(self.machine.setting.read_text(), '1\n')
        self.assertEqual(self.machine.files['PROFILE_FILE'].read_text(), userns.PROFILE_TEXT)
        self.assertEqual(self.machine.files['LAUNCHER'].read_text(), userns.LAUNCHER_TEXT)
        self.assertFalse(any('sysctl' in call for call in self.machine.calls))
        self.assertIn('protection stays on', output)

    def test_no_changes_nothing_after_everything_was_named(self):
        for machine in ({}, {'bubblewrap': False}, {'turned_off': True}):
            result, output = self.offer(False, **machine)
            self.assertEqual((result, self.machine.calls), ('declined', []))
            self.assertEqual(self.machine.state(), self.before)
            self.assertIn(str(self.machine.files['PROFILE_FILE']), output)
            self.assertEqual('Install bubblewrap' in output, 'bubblewrap' in machine)
            self.assertEqual(str(self.machine.files['OLD_CONFIG_FILE']) in output, 'turned_off' in machine)

    def test_ubuntu_with_its_own_permission_only_needs_the_package(self):
        result, output = self.offer(True, bubblewrap=False, system_profile=True)
        self.assertEqual((result, self.installed()), ('applied', set()))
        self.assertNotIn('Create', output)
        result, output = self.offer(True, turned_off=True, system_profile=True)
        self.assertEqual((result, self.installed()), ('applied', set()))
        self.assertNotIn('Create', output)

    def test_a_protection_gaston_turned_off_is_turned_back_on(self):
        result, _ = self.offer(True, turned_off=True)
        self.assertEqual(result, 'applied')
        self.assertEqual(self.machine.setting.read_text(), '1\n')
        self.assertFalse(self.machine.files['OLD_CONFIG_FILE'].exists())

    def test_what_does_not_work_is_undone(self):
        for options in ({'permission_works': False}, {'permission_works': False, 'turned_off': True},
                        {'fails': ('sysctl',), 'turned_off': True}):
            result, output = self.offer(True, **options)
            self.assertEqual(result, 'failed')
            self.assertEqual(self.machine.state(), self.before, options)
            self.assertIn('did not work', output)

    def test_a_refused_password_is_not_asked_twice(self):
        result, _ = self.offer(True, fails=('install', 'rm', 'apparmor_parser', 'apt-get'))
        self.assertEqual((result, len(self.machine.calls)), ('failed', 1))
        self.assertEqual(self.machine.state(), self.before)

    def test_noninteractive_runs_neither_ask_nor_change(self):
        for options in ({'interactive': False}, {'tty': False}):
            result, _ = self.offer(True, **options)
            self.assertEqual((result, self.questions, self.machine.calls), ('not_attempted', [], []))

    def test_without_sudo_the_guide_is_named_and_nothing_is_offered(self):
        result, output = self.offer(True, sudo=None)
        self.assertEqual((result, self.questions, self.machine.calls), ('manual', [], []))
        self.assertIn(userns.GUIDE, output)

    def test_french_setup_explains_it_in_french(self):
        _, output = self.offer(False, lang='fr')
        self.assertIn('La protection d’Ubuntu reste active', output)
        self.assertNotIn('protection stays on', output)

    @unittest.skipUnless((Path(__file__).resolve().parent.parent/'docs/GUIDE.md').is_file(), 'Source checkout only')
    def test_the_guide_shows_exactly_what_is_installed(self):
        guide = (Path(__file__).resolve().parent.parent/'docs/GUIDE.md').read_text(encoding='utf-8')
        for text in (userns.PROFILE_TEXT, userns.LAUNCHER_TEXT):
            self.assertIn(text, guide)
        for command in userns.REMOVE_PERMISSION:
            self.assertIn('sudo ' + ' '.join(command) + '\n', guide)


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

    def test_the_builder_is_the_permitted_program(self):
        with tempfile.TemporaryDirectory() as td:
            machine = Machine(td, bubblewrap=False)
            with patch.multiple(userns, **machine.files):
                self.assertIsNone(userns.builder())
                machine.files['BUBBLEWRAP'].write_text('')
                self.assertEqual(userns.builder(), str(machine.files['BUBBLEWRAP']))
                machine.files['LAUNCHER'].write_text('')
                self.assertEqual(userns.builder(), str(machine.files['BUBBLEWRAP']))
                machine.files['PROFILE_FILE'].write_text('')
                self.assertEqual(userns.builder(), str(machine.files['LAUNCHER']))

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
            self.assertEqual('keeps the protection on' in record['reason'], on)
            self.assertIn('no unrestricted retry', record['reason'])

    def test_uninstall_reports_what_remains_on_the_machine(self):
        with tempfile.TemporaryDirectory() as td, patch.multiple(userns, **Machine(td).files):
            self.assertIsNone(userns.uninstall_notice())
            userns.OLD_CONFIG_FILE.write_text('')
            self.assertIn(userns.SETTING + '=1', userns.uninstall_notice())
            self.assertNotIn('apparmor_parser', userns.uninstall_notice())
            userns.OLD_CONFIG_FILE.unlink()
            userns.PROFILE_FILE.write_text('')
            self.assertIn('sudo apparmor_parser -R', userns.uninstall_notice())
            self.assertNotIn('sysctl', userns.uninstall_notice())


@unittest.skipUnless(os.name == 'posix', 'The setting exists only on Linux')
class CleanUpTests(unittest.TestCase):
    """The machine-wide permission goes with the last project, after a yes."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()/'home'
        self.root = self.home/'Downloads/shop'
        self.root.mkdir(parents=True)
        environment = {key: value for key, value in os.environ.items() if key not in ('CLAUDE_CONFIG_DIR', 'CODEX_HOME')}
        patcher = patch.dict(os.environ, {**environment, 'HOME': str(self.home)}, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def project(self, path):
        (path/'.gaston').mkdir(parents=True)
        (path/'.gaston/project.json').write_text('{}')
        return path

    def clean(self, answer=None, *, tty=True, sudo='/usr/bin/sudo', permission=True, **machine):
        said, self.asked = [], []

        def ask(question, **options):
            self.asked.append(options)
            return answer
        with tempfile.TemporaryDirectory() as folder:
            self.machine = Machine(folder, **machine)
            if permission:
                self.machine.files['PROFILE_FILE'].write_text('')
                self.machine.files['LAUNCHER'].write_text('')
            profile, launcher = str(self.machine.files['PROFILE_FILE']), str(self.machine.files['LAUNCHER'])
            with patch.multiple(userns, **self.machine.files, REMOVE_PERMISSION=(('apparmor_parser', '-R', profile), ('rm', '-f', profile, launcher))), \
                    patch.object(userns.subprocess, 'run', side_effect=self.machine.run), \
                    patch.object(userns.shutil, 'which', return_value=sudo), patch.object(userns.sys, 'stdin') as stdin, \
                    contextlib.redirect_stdout(io.StringIO()):
                stdin.isatty.return_value = tty
                result = userns.clean_up(self.root, interactive=True, ask=ask, output=said.append)
            self.left = set(self.machine.state())
        return result, '\n'.join(said)

    def test_the_last_project_takes_the_permission_with_it(self):
        result, said = self.clean(True)
        self.assertEqual(result, 'removed')
        self.assertFalse({'PROFILE_FILE', 'LAUNCHER'} & self.left)
        self.assertTrue(self.asked[0]['default'])
        self.assertNotIn('sudo apparmor_parser', said)

    def test_a_no_changes_nothing_and_leaves_the_commands(self):
        result, said = self.clean(False)
        self.assertEqual((result, self.machine.calls), ('declined', []))
        self.assertIn('sudo apparmor_parser -R', said)

    def test_another_project_in_the_home_folder_keeps_it(self):
        other = self.project(self.home/'work/deep/bank')
        result, said = self.clean(True)
        self.assertEqual((result, self.asked, self.machine.calls), ('kept', [], []))
        self.assertIn(str(other), said)

    def test_a_project_below_a_hidden_folder_keeps_it(self):
        self.project(self.home/'.worktrees/other')
        self.assertEqual(self.clean(True)[0], 'kept')

    def test_copies_inside_gastons_own_state_do_not_count(self):
        self.project(self.home/'.gaston/local/candidate')
        self.assertEqual(self.clean(True)[0], 'removed')

    def test_projects_elsewhere_are_known_from_the_assistants(self):
        for name, text in (('.claude.json', '{"projects": {"%s": {}}}'), ('.codex/config.toml', '[projects."%s"]\ntrust_level = "trusted"\n')):
            with self.subTest(source=name):
                elsewhere = self.project(self.home.parent/('disk' + name.replace('/', '')))
                source = self.home/name
                source.parent.mkdir(exist_ok=True)
                source.write_text(text % elsewhere)
                self.assertEqual(self.clean(True)[0], 'kept')
                source.unlink()

    def test_the_project_itself_deleted_ones_and_gastons_source_do_not_count(self):
        self.project(self.root)  # Its adapter could still be there.
        (self.home/'.claude.json').write_text('{"projects": {"%s": {}, "%s": {}}}' % (self.root, self.home/'gone'))
        (self.home/'gaston-agentic/.agentic').mkdir(parents=True)
        (self.home/'gaston-agentic/.agentic/launcher.py').write_text('')
        self.assertEqual(self.clean(True)[0], 'removed')

    def test_an_unfinished_search_is_said_and_starts_on_no(self):
        with patch.object(userns, 'other_projects', return_value=([], False)):
            result, said = self.clean(False)
        self.assertFalse(self.asked[0]['default'])
        self.assertIn('not every folder', said)

    def test_a_slow_search_ends(self):
        self.assertEqual(userns.other_projects(self.root, seconds=-1), ([], False))

    def test_a_refused_password_is_asked_once_and_the_commands_are_named(self):
        result, said = self.clean(True, fails=('-v',))
        self.assertEqual((result, len(self.machine.calls)), ('failed', 1))
        self.assertIn('sudo apparmor_parser -R', said)

    def test_a_protection_gaston_turned_off_comes_back(self):
        self.assertEqual(self.clean(True, permission=False, turned_off=True)[0], 'removed')
        self.assertIn(['sudo', 'sysctl', '-w', userns.SETTING + '=1'], self.machine.calls)
        self.assertNotIn('OLD_CONFIG_FILE', self.left)

    def test_without_a_terminal_or_sudo_the_commands_are_printed(self):
        for options in ({'tty': False}, {'sudo': None}):
            result, said = self.clean(True, **options)
            self.assertEqual((result, self.asked, self.machine.calls), ('manual', [], []))
            self.assertIn('sudo apparmor_parser -R', said)

    def test_a_clean_machine_hears_nothing(self):
        self.assertEqual(self.clean(True, permission=False), ('nothing', ''))


@unittest.skipUnless(os.environ.get('GASTON_REAL_USERNS') == '1', 'Changes this machine; disposable CI only')
class RealUbuntuTests(unittest.TestCase):
    """The real refusal, permission and undo on a disposable Ubuntu machine.

    The permission stays installed, so later isolation tests can use it.
    """

    MOUNT = 'mount -t tmpfs none /mnt && echo GAINED'

    def sudo(self, *argv, **options):
        subprocess.run(['sudo', *argv], check=True, **options)

    def offer(self, answer):
        with patch.object(userns.sys, 'stdin') as stdin:
            stdin.isatty.return_value = True
            return userns.offer(interactive=True, ask=lambda *a, **k: answer, probe=isolation.unavailable_reason)

    def powers(self, *argv, **options):
        """Whether an ordinary program gets administrator powers this way."""
        result = subprocess.run(argv, capture_output=True, text=True, timeout=60, **options)
        return 'GAINED' in result.stdout

    def test_a_permission_undo_and_repair_of_the_old_setting(self):
        self.sudo('sysctl', '-w', userns.SETTING + '=1')
        userns._remove_permission()  # An earlier run leaves it installed.
        if not userns.SYSTEM_PROFILE.exists():
            self.assertIsNotNone(isolation.unavailable_reason())
            blocked = isolation._run_worker('backend', '.', '.', {}, 30, None, None)
            self.assertEqual(blocked['status'], 'blocked')
            self.assertIn(userns.SETTING, blocked['reason'])
            self.assertEqual(self.offer(False), 'declined')
            self.assertEqual(self.offer(True), 'applied')
            self.assertTrue(userns.restricted())
            self.assertIsNone(isolation.unavailable_reason())
            with patch.object(userns, 'other_projects', return_value=([], True)), patch.object(userns.sys, 'stdin') as stdin:
                stdin.isatty.return_value = True
                self.assertEqual(userns.clean_up(Path.cwd(), interactive=True, ask=lambda *a, **k: True), 'removed')
            self.assertIsNotNone(isolation.unavailable_reason())
        # What v2.8.0 and v2.9.0 left behind.
        self.sudo('tee', str(userns.OLD_CONFIG_FILE), input=userns.SETTING + ' = 0\n', text=True)
        self.sudo('sysctl', '-w', userns.SETTING + '=0')
        self.assertTrue(userns.turned_off_by_gaston())
        self.assertEqual(self.offer(True), 'applied')
        self.assertFalse(userns.OLD_CONFIG_FILE.exists())
        self.assertTrue(userns.restricted())
        self.assertIsNone(isolation.unavailable_reason())
        self.assertNotEqual(userns.LAUNCHER.exists(), userns.SYSTEM_PROFILE.exists())
        if not userns.LAUNCHER.exists():
            return  # This Ubuntu has its own permission; Gaston added nothing.

        launcher = [str(userns.LAUNCHER), '--unshare-user', '--uid', '0', '--gid', '0', '--dev-bind', '/', '/']
        # Neither other programs nor what the launcher starts get any power.
        self.assertFalse(self.powers('unshare', '--user', '--map-root-user', '--mount', 'sh', '-c', self.MOUNT))
        self.assertFalse(self.powers(*launcher, 'sh', '-c', self.MOUNT))
        self.assertFalse(self.powers(*launcher, '--cap-add', 'ALL', 'sh', '-c', self.MOUNT))
        self.assertFalse(self.powers(*launcher, 'unshare', '--user', '--map-root-user', '--mount', 'sh', '-c', self.MOUNT))
        for path in (userns.LAUNCHER, userns.PROFILE_FILE):
            self.assertEqual((path.stat().st_uid, path.stat().st_mode & 0o022), (0, 0))

    @unittest.skipUnless(shutil.which('gcc'), 'Needs a C compiler')
    def test_b_caller_cannot_load_its_own_code_into_bubblewrap(self):
        with tempfile.TemporaryDirectory() as td:
            source, library = Path(td)/'inject.c', Path(td)/'inject.so'
            source.write_text('#include <stdio.h>\n#include <errno.h>\n#include <string.h>\n'
                              '__attribute__((constructor)) static void loaded(void) {\n'
                              '  if (strstr(program_invocation_name, "bwrap")) puts("GAINED");\n}\n')
            subprocess.run(['gcc', '-D_GNU_SOURCE', '-shared', '-fPIC', '-o', str(library), str(source)], check=True)
            environment = {**os.environ, 'LD_PRELOAD': str(library)}
            arguments = ['--unshare-user', '--dev-bind', '/', '/', 'true']
            if not userns.LAUNCHER.exists():
                self.skipTest('This Ubuntu has its own permission')
            self.assertTrue(self.powers(str(userns.BUBBLEWRAP), *arguments, env=environment))  # The probe itself works.
            self.assertFalse(self.powers(str(userns.LAUNCHER), *arguments, env=environment))


if __name__ == '__main__':
    unittest.main()
