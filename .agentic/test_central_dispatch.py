"""Regression tests for opt-in installed-engine execution, without migration."""
from __future__ import annotations

from importlib import metadata, util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import gaston_cli

CLI_SOURCE = Path(__file__).resolve().parent.parent / 'gaston_cli.py'


class CentralDispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.project = Path(self.tmp.name).resolve()
        toolkit = self.project / '.agentic'
        toolkit.mkdir()
        # These are poison files: central core must never execute either.
        (toolkit / 'launcher.py').write_text(
            "raise RuntimeError('PROJECT LOCAL LAUNCHER EXECUTED')\n", encoding='utf-8')
        (toolkit / 'eng.py').write_text(
            "raise RuntimeError('PROJECT LOCAL ENGINE EXECUTED')\n", encoding='utf-8')
        self.manifest = toolkit / 'manifest.json'
        self.version = metadata.version('gaston-agentic-cli')
        self.manifest.write_text(json.dumps({'build': self.version, 'files': {}}), encoding='utf-8')

    def cli(self, *args):
        env = os.environ.copy()
        env['GASTON_ENGINE_MODE'] = 'central'
        env.pop('GASTON_ROOT', None)
        env.pop('GASTON_ENGINE_PROJECT', None)
        result = subprocess.run(
            [sys.executable, str(CLI_SOURCE), *args],
            cwd=self.project, env=env, text=True, capture_output=True, timeout=30)
        return result

    def test_explicit_opt_in_uses_installed_core_not_project_engine(self):
        spec = util.find_spec('gaston_engine')
        if spec is None or spec.origin is None:
            self.skipTest('Install CLI distribution before testing central mode')
        result = self.cli('--help')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('Commands:', result.stdout)
        self.assertNotIn('PROJECT LOCAL', result.stdout + result.stderr)
        self.assertFalse((self.project / '.agentic/evolution.py').exists())
        self.assertFalse((self.project / '.agentic/local').exists(),
                         'read-only preview must never create a legacy evolution lock')
        self.assertFalse((self.project / '.gaston').exists())

    def test_pending_update_journal_rejects_read_only_preview(self):
        state = self.project / '.agentic/local/update'
        state.mkdir(parents=True)
        pending = state / 'journal.json'
        pending.write_text('{"backup":"opaque"}', encoding='utf-8')
        result = self.cli('--help')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('Interrupted update detected', result.stderr)
        self.assertEqual(pending.read_text(encoding='utf-8'),
                         '{"backup":"opaque"}')
        self.assertFalse((state / 'check.json').exists())

    def test_version_mismatch_fails_closed(self):
        self.manifest.write_text('{"build": "0.0.0", "files": {}}', encoding='utf-8')
        result = self.cli('--help')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('same version', result.stderr)
        self.assertFalse((self.project / '.gaston').exists())

    def test_preview_only_allows_help(self):
        for arguments in (('uninstall',), ('models',),
                          ('sessions',), ()):
            with self.subTest(arguments=arguments):
                result = self.cli(*arguments)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn('legacy workspace migration is required', result.stderr)
                self.assertTrue(self.manifest.is_file())
                self.assertFalse((self.project / '.agentic/local').exists())
                self.assertFalse((self.project / '.gaston').exists())

    def test_migrate_is_disabled_and_preserves_all_project_files(self):
        before = self.manifest.read_bytes()
        result = self.cli('migrate')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('dev migrate is disabled', result.stderr)
        self.assertEqual(self.manifest.read_bytes(), before)
        self.assertTrue((self.project / '.agentic/launcher.py').is_file())
        self.assertTrue((self.project / '.agentic/eng.py').is_file())
        self.assertFalse((self.project / '.gaston').exists())

    def test_update_dispatches_project_and_global_paths_without_reading_legacy_manifest(self):
        self.manifest.write_text("not a manifest", encoding="utf-8")
        before = self.manifest.read_bytes()
        with patch.dict(os.environ, {'GASTON_ENGINE_MODE': 'central',
                                     'GASTON_ROOT': str(self.project)}), \
             patch.object(sys, 'argv', ['dev', 'update']), \
             patch.object(gaston_cli, '_managed_bootstrap', return_value=None), \
             patch.object(gaston_cli, '_global_update', return_value=0) as update:
            self.assertEqual(gaston_cli.main(), 0)
            update.assert_called_once_with([], self.project)
            self.assertEqual(self.manifest.read_bytes(), before)
            (self.project / '.agentic/launcher.py').unlink()
            update.reset_mock()
            self.assertEqual(gaston_cli.main(), 0)
            update.assert_called_once_with([], None)

    def test_global_update_outside_project_does_not_treat_cwd_as_project_root(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('GASTON_ROOT', None)
            with patch.object(gaston_cli, '_central_module') as load:
                load.return_value.main.return_value = 0
                self.assertEqual(gaston_cli._global_update([], root=None), 0)
                load.assert_called_once_with('central_update', None)

    def test_uninitialized_project_not_auto_initialized(self):
        (self.project / '.agentic/launcher.py').unlink()
        result = self.cli('sessions')
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn('No Gaston project found', result.stderr)
        self.assertFalse((self.project / '.gaston').exists())

    def test_explicit_central_mode_dispatches_from_project_root(self):
        with patch.dict(os.environ, {'GASTON_ENGINE_MODE': 'central',
                                     'GASTON_ROOT': str(self.project)}), \
             patch.object(gaston_cli, '_central_launch', return_value=17) as central:
            self.assertEqual(gaston_cli.main(), 17)
            central.assert_called_once_with(self.project)


if __name__ == '__main__':
    unittest.main()
