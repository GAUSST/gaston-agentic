"""Windows users get `dev` on their PATH, never Gaston's private Python."""
import os
from pathlib import Path, PureWindowsPath
import tempfile
import unittest
from unittest.mock import patch
import uuid

import command_path

PRIVATE = PureWindowsPath(r'C:\Users\Dev User\.local\share\gaston\bootstrap\Scripts')
PUBLIC = PureWindowsPath(r'C:\Users\Dev User\.local\share\gaston\bin')


class PathValueTests(unittest.TestCase):
    def test_only_the_private_entry_changes_and_keeps_its_place(self):
        before = rf'%USERPROFILE%\tools;{PRIVATE};;"C:\My Python\";C:\other\bootstrap\Scripts;'
        after = rf'%USERPROFILE%\tools;{PUBLIC};;"C:\My Python\";C:\other\bootstrap\Scripts;'
        for register in (False, True):
            self.assertEqual(command_path.corrected(before, PRIVATE, PUBLIC, register=register), after)
            self.assertEqual(command_path.corrected(after, PRIVATE, PUBLIC, register=register), after)

    def test_other_spellings_and_repeated_entries_are_recognized(self):
        value = rf'{str(PRIVATE).upper()}\;C:\mine;"{PRIVATE}"'
        self.assertEqual(command_path.corrected(value, PRIVATE, PUBLIC), rf'{PUBLIC};C:\mine')
        self.assertEqual(command_path.corrected(rf'C:\mine;{PUBLIC};{PRIVATE}', PRIVATE, PUBLIC), rf'C:\mine;{PUBLIC}')

    def test_only_an_installation_adds_an_entry(self):
        self.assertEqual(command_path.corrected(r'C:\mine', PRIVATE, PUBLIC), r'C:\mine')
        self.assertEqual(command_path.corrected('', PRIVATE, PUBLIC), '')
        self.assertEqual(command_path.corrected(r'C:\mine', PRIVATE, PUBLIC, register=True), rf'{PUBLIC};C:\mine')
        self.assertEqual(command_path.corrected('', PRIVATE, PUBLIC, register=True), str(PUBLIC))


class InstalledCommandTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()/'gaston'
        self.private = self.base/'bootstrap/Scripts'
        self.private.mkdir(parents=True)
        for name in ('dev.exe', 'python.exe', 'pip.exe'):
            (self.private/name).write_bytes(name.encode())
        (self.base/'bootstrap/.gaston-owner').write_text(command_path.OWNER + '\n', encoding='utf-8')

    def test_the_public_folder_holds_only_dev(self):
        _, public = command_path.publish(self.base)
        (self.private/'dev.exe').write_bytes(b'reinstalled')
        command_path.publish(self.base)
        self.assertEqual([path.name for path in public.iterdir()], ['dev.exe'])
        self.assertEqual((public/'dev.exe').read_bytes(), b'reinstalled')
        self.assertTrue((self.private/'dev.exe').is_file(), 'open terminals still use the old folder')

    @unittest.skipIf(os.name == 'nt', 'other systems only')
    def test_other_systems_are_left_alone(self):
        with patch.dict(os.environ, {'GASTON_GLOBAL_HOME': str(self.base)}):
            self.assertFalse(command_path.correct_existing())
        self.assertFalse((self.base/'bin').exists())

    @unittest.skipUnless(os.name == 'nt', 'Windows registry')
    def test_an_older_installation_is_corrected_once_in_the_registry(self):
        import winreg
        # A scratch key: a test must never write the real user's PATH.
        name = 'Software\\GastonTest-' + uuid.uuid4().hex
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, name) as key:
            self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, name)
            winreg.SetValueEx(key, 'Path', 0, winreg.REG_EXPAND_SZ, rf'%USERPROFILE%\mine;{self.private};C:\last')
        said = []
        with patch.object(command_path, 'USER_ENVIRONMENT', name), patch.dict(
                os.environ, {'GASTON_GLOBAL_HOME': str(self.base), 'PATH': rf'{self.private};C:\windows'}):
            self.assertTrue(command_path.correct_existing(output=said.append))
            self.assertFalse(command_path.correct_existing(output=said.append))
            self.assertEqual(os.environ['PATH'], rf'{self.base}\bin;C:\windows')
        self.assertEqual(len(said), 1)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, name) as key:
            self.assertEqual(winreg.QueryValueEx(key, 'Path'),
                             (rf'%USERPROFILE%\mine;{self.base}\bin;C:\last', winreg.REG_EXPAND_SZ))


if __name__ == '__main__':
    unittest.main()
