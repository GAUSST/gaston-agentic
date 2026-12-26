"""Plain dev recovers from a dev init that was stopped on an already working project."""
import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import eng
import setup_wizard
from platform_compat import file_lock
from session_store import Store


class SetupRecoveryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='Gaston recovery ')
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        store = Store(self.root)
        self.local, self.config = store.local, store.local.parent/'config.json'
        self.local.mkdir(parents=True, exist_ok=True)
        self.save(self.config, {
            'project': {'java_root': None, 'flutter_root': None}, 'checks': [], 'policy_files': [],
            'models': {'codex_builder': 'gpt-6-luna', 'codex_reviewer': 'gpt-6.2-sol'},
            'reasoning': {'codex_builder': 'low', 'codex_reviewer': 'high'},
            'preferences': {'builder': 'codex', 'reviewer': 'codex', 'provider_mode': 'codex', 'setup_language': 'en',
                            'models_configured': True, 'mobile_e2e': 'maestro', 'database_engine': 'none'}})
        self.interrupt()
        for target, name, value in ((eng, 'ROOT', self.root), (eng, 'LOCAL', self.local), (eng, 'CFG_FILE', self.config),
                                    (eng, 'SESSIONS', store), (eng, 'settle_open_chats', lambda: None),
                                    (store, 'assert_idle_for_setup', lambda: None)):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def save(self, path, data):
        path.write_text(json.dumps(data), encoding='utf-8')

    def read(self, name):
        return json.loads((self.local/name).read_text(encoding='utf-8'))

    def interrupt(self, **progress):
        """The two files as dev init leaves them when it is stopped partway."""
        self.save(self.local/'setup-status.json',
                  {'ready': False, 'project': str(self.root), 'language': 'en', 'state': 'in_progress'})
        self.save(self.local/'setup-progress.json',
                  {'schema': 1, 'workspace': str(self.root), 'state': 'in_progress', 'serena_required': False,
                   'steps': {}, 'approvals': {}, **progress})

    def database_check(self, _engine, *, run, **_):
        self.assertFalse(run, 'dev must not start a database during recovery')
        return False, 'not tested'

    def open(self, *, signed_in=True, serena=True):
        """Plain dev up to its setup gate, with the wizard's real run over stand-in tools."""
        import model_menu
        import native_hooks
        import native_stack
        import serena_tools
        output = io.StringIO()
        no_question = AssertionError('dev must not ask or install during recovery')
        with contextlib.ExitStack() as stack:
            for target, name, options in (
                    (setup_wizard, 'ok_bin', {'return_value': True}),
                    (setup_wizard, 'check_auth', {'return_value': signed_in}),
                    (setup_wizard, 'install_agent', {'side_effect': no_question}),
                    (setup_wizard, 'validate_selected_models', {}),
                    (setup_wizard, 'backend_test_readiness', {'return_value': {'curl': False}}),
                    (setup_wizard, 'mobile_test_readiness', {'return_value': {}}),
                    (setup_wizard.host_setup, 'install', {'side_effect': no_question}),
                    (setup_wizard.host_setup, 'refresh_tool_path', {}),
                    (model_menu, 'codex_catalog_details', {'return_value': {'gpt-6-luna': ('low',), 'gpt-6.2-sol': ('high',)}}),
                    (native_hooks, 'refresh_central_provider_hooks', {}),
                    (native_hooks, 'hook_configuration_issues', {'return_value': []}),
                    (native_hooks, 'codex_trust_status', {'return_value': {'status': 'pending'}}),
                    (native_stack, 'install_dependencies', {'side_effect': no_question}),
                    (serena_tools, 'supported', {'return_value': serena}),
                    (serena_tools, 'setup_readiness', {'side_effect': no_question}),
                    (setup_wizard, 'database_check', {'side_effect': self.database_check})):
                stack.enter_context(patch.object(target, name, **options))
            stack.enter_context(patch('builtins.input', side_effect=no_question))
            stack.enter_context(contextlib.redirect_stdout(output))
            stack.enter_context(contextlib.redirect_stderr(output))
            try:
                eng.finish_interrupted_setup()
                eng.require_setup_complete()
                opened = True
            except (SystemExit, RuntimeError) as error:
                print(error)
                opened = False
        return opened, output.getvalue()

    def test_plain_dev_rechecks_and_opens(self):
        before = json.loads(self.config.read_text(encoding='utf-8'))
        opened, output = self.open()
        self.assertTrue(opened, output)
        self.assertIn('The last dev init was interrupted', output)
        self.assertIn('Setup complete. Your saved choices are unchanged.', output)
        self.assertNotIn('Gaston setup', output)
        self.assertNotIn('Not installed yet', output)
        after = json.loads(self.config.read_text(encoding='utf-8'))
        for name in ('models', 'reasoning'):
            self.assertEqual({key: value for key, value in after[name].items() if value}, before[name])
        self.assertLessEqual(before['preferences'].items(), after['preferences'].items())
        status = self.read('setup-status.json')
        self.assertTrue(status['ready'])
        self.assertIn('codex authentication', {check['name'] for check in status['checks']})
        self.assertEqual(self.open(), (True, ''))

    def test_a_check_that_fails_keeps_dev_closed_and_is_named(self):
        opened, output = self.open(signed_in=False)
        self.assertFalse(opened)
        self.assertIn('Sign in with: codex login', output)
        self.assertEqual(self.read('setup-status.json')['state'], 'in_progress')
        # Signing in is enough; the next dev checks again.
        self.assertTrue(self.open()[0])

    def test_an_accepted_but_unfinished_installation_is_named(self):
        """A missing test tool never keeps Gaston closed, and is not silently skipped either."""
        (self.root/'pom.xml').write_text('<project/>')
        config = json.loads(self.config.read_text(encoding='utf-8'))
        config['preferences']['database_engine'] = 'postgresql'
        self.save(self.config, config)
        named = 'Not installed yet: PostgreSQL for Docker. Checks that need them stay blocked.'
        for progress in ({'installing': ['database', 'serena']},
                         {'approvals': {'backend:codex:.:postgresql': True}}):  # As v2.8.0 saved it.
            with self.subTest(progress):
                self.interrupt(**progress)
                opened, output = self.open()
                self.assertTrue(opened, output)
                self.assertIn(named, output)
                self.assertEqual(self.read('setup-status.json')['unfinished'], ['PostgreSQL for Docker'])
        self.interrupt()
        self.assertNotIn('Not installed yet', self.open()[1])

    def test_serena_can_be_missing_in_a_project_that_worked(self):
        self.assertTrue(self.open(serena=False)[0])

    def test_unfinished_choices_still_need_dev_init(self):
        def unchanged(message):
            files = [self.local/'setup-status.json', self.local/'setup-progress.json', self.config]
            before = [path.read_bytes() for path in files]
            opened, output = self.open()
            self.assertFalse(opened)
            self.assertIn(message, output)
            self.assertEqual([path.read_bytes() for path in files], before)

        self.interrupt(serena_required=True)
        unchanged('Run dev init to resume saved choices')
        self.interrupt()
        config = json.loads(self.config.read_text(encoding='utf-8'))
        config['preferences']['models_configured'] = False
        self.save(self.config, config)
        unchanged('Run dev init to resume saved choices')

    def test_a_running_dev_init_is_not_disturbed(self):
        before = self.read('setup-status.json')
        with file_lock(self.local/'session-guards'/'workspace-lead.lock'):
            opened, output = self.open()
        self.assertFalse(opened)
        self.assertIn('dev init is still running in another terminal', output)
        self.assertEqual(self.read('setup-status.json'), before)


if __name__ == '__main__':
    unittest.main()
