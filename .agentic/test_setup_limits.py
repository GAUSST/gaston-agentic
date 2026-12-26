"""Setup states what this machine cannot do and never traps the developer on it."""
import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import eng
import network_isolation as isolation
import setup_wizard as sw


class IsolationProbeTests(unittest.TestCase):
    def test_macos_reports_the_result_of_its_own_boundary_test(self):
        for reason in (None, 'macOS isolation test failed: x'):
            with patch.object(isolation.sys, 'platform', 'darwin'), \
                 patch('macos_isolation.unavailable_reason', return_value=reason):
                self.assertEqual(isolation.unavailable_reason(), reason)

    def test_other_systems_are_reported_without_running_anything(self):
        with patch.object(isolation.sys, 'platform', 'win32'), \
             patch.object(isolation.subprocess, 'run', side_effect=AssertionError('no probe')):
            self.assertIn('not implemented on this OS', isolation.unavailable_reason())

    @patch.object(isolation.sys, 'platform', 'linux')
    def test_installed_tools_with_a_refusing_kernel_are_not_ready(self):
        refused = subprocess.CompletedProcess([], 1, '', 'unshare: write failed /proc/self/uid_map: Operation not permitted\n')
        with patch.object(isolation, 'isolated_command', return_value=['unshare', '--user', '--', 'x']), \
             patch.object(isolation.subprocess, 'run', return_value=refused) as run:
            self.assertIn('Operation not permitted', isolation.unavailable_reason())
        self.assertEqual(run.call_args.args[0][:3], ['unshare', '--user', '--'])

    @patch.object(isolation.sys, 'platform', 'linux')
    def test_a_working_probe_is_ready(self):
        with patch.object(isolation, 'isolated_command', return_value=['unshare', '--', 'x']), \
             patch.object(isolation.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')):
            self.assertIsNone(isolation.unavailable_reason())


class MissingToolTests(unittest.TestCase):
    """A Java project whose Docker engine stays unavailable after an approved setup."""

    def run_setup(self, root, answers):
        asked = []

        def yesno(question, **_):
            asked.append(question)
            return next((value for text, value in answers.items() if text in question), False)

        local = root/'.agentic/local'
        (root/'api').mkdir(exist_ok=True)
        (root/'api/pom.xml').write_text('<project/>')
        config = root/'.agentic/config.json'
        cfg = json.loads(config.read_text()) if config.is_file() else {
            'preferences': {'setup_language': 'en', 'provider_mode': 'both', 'builder': 'codex',
                            'reviewer': 'claude', 'models_configured': True, 'database_engine': 'postgresql'},
            'models': {'codex_builder': 'gpt-6-astra', 'claude_reviewer': 'claude-sonnet-5-5'},
            'reasoning': {'codex_builder': 'high', 'claude_reviewer': 'medium'}, 'checks': []}
        catalog = {'gpt-6-astra': ('high',)}
        java = {'java': ['api'], 'flutter': []}
        with contextlib.ExitStack() as stack:
            for item in (patch.object(sw, 'setup_preview', return_value=True),
                         patch.object(sw, 'discover_stacks', return_value=java),
                         patch.object(sw, 'choose_stack_root', side_effect=lambda kind, *a, **k: 'api' if kind == 'Java' else None),
                         patch.object(sw, 'ok_bin', return_value=True), patch.object(sw, 'check_auth', return_value=True),
                         patch.object(sw, 'yesno', side_effect=yesno), patch.object(sw, 'project_test_commands', return_value=[]),
                         patch('workspace_git.tracked_roots', return_value=([], [])),
                         patch('workspace_git.baseline_ready', return_value=False),
                         patch.object(sw, 'backend_test_readiness', return_value={'curl': True, 'Docker engine': False}),
                         patch.object(sw, 'prepare_backend_essentials'),
                         patch.object(sw, 'postgres_setup_check', return_value=(False, False, 'skipped')),
                         patch('model_menu.codex_catalog_details', return_value=catalog),
                         patch('serena_tools.setup_readiness', return_value=True),
                         patch('builtins.input', return_value=''), contextlib.redirect_stdout(io.StringIO())):
                stack.enter_context(item)
            sw.run_setup(root, cfg, interactive=True, maestro_setup=lambda **kw: None,
                         playwright_setup=lambda *a, **kw: None, write_json=eng.write_json,
                         config_file=config, local=local)
        report = json.loads((local/'setup-status.json').read_text())
        docker = next(row for row in report['checks'] if row['name'] == 'Backend Docker engine')
        return docker['status'], asked

    def test_refusing_keeps_it_required_and_asks_again_next_time(self):
        with tempfile.TemporaryDirectory() as td:
            for _ in range(2):
                status, asked = self.run_setup(Path(td), {'Set up Backend testing': True})
                self.assertEqual(status, 'MISSING')
                self.assertEqual(sum('Continue without it' in q for q in asked), 1)

    def test_setup_offers_the_namespace_setting_only_when_it_is_the_cause(self):
        for reason, restricted, outcome, offers in (('refused', True, 'declined', 1), ('refused', True, 'not_attempted', 1),
                                                    ('refused', False, None, 0), (None, True, None, 0)):
            with tempfile.TemporaryDirectory() as td, \
                 patch.dict('os.environ', {'GASTON_GLOBAL_HOME': td + '/home'}), \
                 patch.object(isolation, 'unavailable_reason', return_value=reason), \
                 patch('linux_userns.restricted', return_value=restricted), \
                 patch('linux_userns.offer', return_value=outcome) as offer:
                self.run_setup(Path(td), {})
                self.assertEqual(offer.call_count, offers)
                report = json.loads((Path(td)/'.agentic/local/setup-status.json').read_text())
            row = next(r for r in report['checks'] if r['name'] == 'Offline managed verification')
            self.assertEqual(row['status'], 'OPTIONAL' if reason else 'OK')
            self.assertEqual('apparmor_restrict' in (row['action'] or ''), outcome == 'not_attempted')

    def test_accepting_makes_it_optional_and_forgets_the_approval(self):
        with tempfile.TemporaryDirectory() as td:
            status, _ = self.run_setup(Path(td), {'Set up Backend testing': True, 'Continue without it': True})
            self.assertEqual(status, 'OPTIONAL')
            status, asked = self.run_setup(Path(td), {})
            self.assertEqual(status, 'OPTIONAL')
            self.assertTrue(any('Set up Backend testing' in q for q in asked))


if __name__ == '__main__':
    unittest.main()
