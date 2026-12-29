"""`dev init`: one plan, one Enter, then work without questions."""
import contextlib
import io
import json
import os
from pathlib import Path
import re
import tempfile
import unittest
from unittest.mock import patch

import linux_userns
import model_menu
import network_isolation
import project_tools
import setup_flow
import setup_wizard
import terminal_ui

CATALOG = {'gpt-5.6-luna': ('low', 'medium'), 'gpt-6-astra': ('high', 'xhigh')}
SAVED = {'preferences': {'setup_language': 'en', 'provider_mode': 'both', 'builder': 'codex', 'reviewer': 'claude'},
         'models': {'codex_builder': 'gpt-6-astra', 'claude_reviewer': 'claude-sonnet-5-5'},
         'reasoning': {'codex_builder': 'high', 'claude_reviewer': 'medium'}, 'checks': []}


class SetupCase(unittest.TestCase):
    """A machine and project under the test's control; prompts read self.answers."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()/'shop'
        self.root.mkdir()
        self.local, self.config_file = self.root/'.gaston/local', self.root/'.gaston/config.json'
        self.catalog, self.installed, self.signed_in = CATALOG, {'codex', 'claude', 'git', 'curl', 'npm', 'docker'}, True
        self.serena, self.hooks_reviewed, self.browser = False, True, False
        self.database_ready, self.broken, self.isolation, self.restricted = False, {}, None, False
        self.questions, self.prompts, self.installs, self.yes, self.docker = [], [], [], True, None
        for target, name, fake in (
                (setup_wizard, 'ok_bin', lambda name: name in self.installed),
                (setup_wizard, 'check_auth', lambda _agent: self.signed_in),
                (setup_wizard, 'yesno', self.ask),
                (setup_wizard, 'backend_test_readiness', lambda *_a, **_k: {'curl': True, 'Java test runner': True}),
                (setup_wizard, 'backend_packages', lambda *_a, **_k: []),
                (setup_wizard, 'mobile_test_readiness', lambda *_a, **_k: {'Maestro CLI': 'maestro' in self.installs, 'Java >= 17': True}),
                (setup_wizard, 'database_check', self.database_check),
                (setup_wizard, 'install_agent', self.install_agent),
                (setup_wizard, 'visible_run', self.sign_in),
                (model_menu, 'codex_catalog_details', lambda **_k: self.catalog),
                (setup_flow.serena_tools, 'executable', lambda _root: self.serena),
                (setup_flow.serena_tools, 'supported', bool),
                (setup_flow.readiness, 'serena', self.install_serena),
                (setup_flow.readiness, 'codex_hooks', self.review_hooks),
                (setup_flow.readiness, 'codex_hooks_need_review', lambda *_a: not self.hooks_reviewed),
                (setup_flow.native_stack, 'missing_system_tools', lambda _root: []),
                (network_isolation, 'unavailable_reason', lambda: self.isolation),
                (linux_userns, 'restricted', lambda: self.restricted)):
            self.replace(patch.object(target, name, side_effect=fake))
        for name in ('install', 'offer_docker_start', 'offer_mac_docker_install', 'offer_pgadmin', 'offer_workbench'):
            self.replace(patch.object(setup_flow.host_setup, name))
        self.replace(patch.object(setup_flow.host_setup, 'local_docker', return_value=['docker']))
        self.replace(patch.object(setup_flow.host_setup, 'daemon_id', return_value='daemon'))
        self.replace(patch.object(setup_flow.host_setup, 'docker_problem', side_effect=lambda _lang: self.docker))
        self.replace(patch.object(setup_wizard, 'validate_selected_models', side_effect=self.validate_models))
        self.replace(patch('playwright_tools.setup_readiness', side_effect=lambda _root: {'Chromium': self.browser}))
        self.replace(patch('native_hooks.hook_configuration_issues', return_value=[]))
        self.replace(patch('native_hooks.refresh_central_provider_hooks'))
        self.replace(patch.dict(os.environ, {'NO_COLOR': '1', 'LC_ALL': 'C'}))

    def replace(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def ask(self, question, **_):
        self.questions.append(question)
        return self.yes

    def validate_models(self, config, roles, mark):
        for role, agent in roles:
            key = f'{agent}_{role}'
            mark(f'{agent} {role} model/effort', agent == 'claude' or config['models'][key] in self.catalog, 'model unavailable')

    def attempt(self, name):
        self.installs.append(name)
        print('command output of ' + name)
        if name in self.broken:
            print(self.broken[name])
            return False
        return True

    def database_check(self, _engine, *, run, **_):
        if run:
            self.database_ready = self.attempt('database')
        return self.database_ready, 'tested' if self.database_ready else 'The database test did not run.'

    def install_serena(self, *_a, **_k):
        self.serena = self.attempt('serena')
        return self.serena

    def playwright(self, _root, **options):
        self.assertTrue(options['approved'])
        self.browser = self.attempt('browser')

    def install_agent(self, agent, **_):
        if self.yes:
            self.installed.add(agent)
        return self.yes

    def sign_in(self, command, **_):
        self.signed_in = True

    def review_hooks(self, *_):
        return {'status': 'trust_recorded' if self.hooks_reviewed else 'not_recorded'}

    def add_web(self, name='web'):
        folder = self.root/name
        folder.mkdir(parents=True)
        (folder/'package.json').write_text('{"name": "web", "dependencies": {"react": "19.0.0"}}')
        (folder/'node_modules').mkdir()

    def add_java(self):
        (self.root/'api').mkdir()
        (self.root/'api/pom.xml').write_text('<project><artifactId>postgresql</artifactId></project>')

    def setup(self, *answers, config=None, interactive=True, language=None):
        if config is None:
            config = json.loads(self.config_file.read_text()) if self.config_file.is_file() else {}
        left, self.prompts, self.installs, self.questions = list(answers), [], [], []

        def read(prompt=''):
            self.prompts.append(prompt)
            if not left:
                raise AssertionError('unexpected prompt: ' + prompt)
            value = left.pop(0)
            if isinstance(value, BaseException):
                raise value
            return value

        output = io.StringIO()
        try:
            with patch('builtins.input', side_effect=read), contextlib.redirect_stdout(output):
                result = setup_flow.run_setup(self.root, config, interactive=interactive, maestro_setup=lambda **_: self.attempt('maestro'),
                                              playwright_setup=self.playwright, config_file=self.config_file, local=self.local,
                                              language=language)
        finally:
            self.output = output.getvalue()
        self.assertEqual(left, [])
        return result

    def status(self):
        return json.loads((self.local/'setup-status.json').read_text())

    def saved(self):
        return json.loads(self.config_file.read_text())


class FirstRunTests(SetupCase):
    def test_one_enter_sets_everything_up(self):
        self.add_java()
        self.add_web()
        self.assertEqual(self.setup('', ''), setup_flow.START)
        self.assertEqual(self.installs, ['database', 'serena', 'browser'])
        self.assertEqual(self.questions, [])
        self.assertTrue(self.status()['ready'])
        self.assertIn('PostgreSQL, found in api/pom.xml', self.output)
        self.assertEqual(self.saved()['preferences']['database_engine'], 'postgresql')
        self.assertTrue(self.saved()['preferences']['models_configured'])

    def test_the_plan_names_every_download_before_enter(self):
        self.add_java()
        self.add_web()
        self.setup('q')
        for text in ('PostgreSQL for Docker', 'code search for the assistants', 'Playwright and Chromium', 'No system packages'):
            self.assertIn(text, self.output)
        self.assertEqual(self.installs, [])

    def test_a_newer_release_is_mentioned_once_and_never_waited_for(self):
        answers = [None, ('v9.0.0', 'v1.0.0')]
        with patch.dict(os.environ, {'GASTON_ENGINE_MODE': 'central'}), \
             patch.object(setup_flow, 'check_in_background', return_value=lambda: answers.pop(0) if answers else ('v9.0.0', 'v1.0.0')):
            self.setup('', 'q')
        self.assertEqual(self.output.count('Gaston v9.0.0 is available, you have v1.0.0. Update with: dev update'), 1)

    def test_cancelling_saves_nothing(self):
        self.assertIsNone(self.setup('q'))
        self.assertFalse(self.config_file.exists())
        self.assertFalse(self.local.exists())
        self.assertIn('not changed', self.output)

    def test_interrupting_the_plan_saves_nothing(self):
        with self.assertRaises(KeyboardInterrupt):
            self.setup(KeyboardInterrupt())
        self.assertFalse(self.config_file.exists())

    def test_command_output_goes_to_the_log_only(self):
        self.setup('', 'q')
        self.assertNotIn('command output', self.output)
        self.assertIn('command output of serena', (self.local/setup_flow.LOG).read_text())
        if os.name != 'nt':
            self.assertEqual((self.local/setup_flow.LOG).stat().st_mode & 0o077, 0)

    def test_only_one_installed_assistant_is_suggested(self):
        self.installed.discard('codex')
        self.setup('', 'q')
        self.assertEqual(self.saved()['preferences']['provider_mode'], 'claude')

    def test_a_signed_out_assistant_is_asked_for_before_the_plan(self):
        self.signed_in = False
        self.setup('3', '', 'q')
        self.assertEqual(self.questions, ['Sign in to Claude now?', 'Sign in to Codex now?'])
        self.assertTrue(self.status()['ready'])

    def test_a_missing_assistant_keeps_gaston_closed(self):
        self.yes = self.signed_in = False
        self.installed -= {'claude', 'codex'}
        self.assertFalse(self.setup('', 'x', '1', '', ''))
        self.assertIn('One is enough', self.output)
        self.assertIn('Claude is not installed, so Gaston cannot start yet', self.output)
        self.assertNotIn('Codex asks you', self.output)
        self.assertNotIn('hooks are not installed', self.output)
        self.assertFalse(self.status()['ready'])
        self.assertIn('Gaston is not ready yet', self.output)

    def test_one_working_assistant_is_enough(self):
        with patch.object(setup_wizard, 'check_auth', side_effect=lambda agent: agent == 'claude'):
            self.setup('', 'q')
        self.assertEqual(self.questions, [])
        self.assertEqual(self.saved()['preferences']['provider_mode'], 'claude')

    def test_leaving_the_sign_in_returns_to_setup(self):
        self.signed_in = False
        with patch.object(setup_wizard, 'visible_run', side_effect=KeyboardInterrupt()):
            self.assertFalse(self.setup('1', '', ''))
        self.assertIn('claude auth login', self.output)

    def test_a_stopped_docker_is_named_before_enter(self):
        self.add_java()
        self.docker, self.broken['database'] = 'Docker is not running. Start it.', ''
        self.setup('', 'q')
        self.assertIn('Docker is not running. Start it. Until then, database tests stay blocked.', self.output)
        self.assertIn('Gaston is ready, except database tests', self.output)

    def test_several_applications_need_no_choice(self):
        for number in range(45):
            self.add_web(f'site{number:02}')
        self.setup('q')
        self.assertIn('45 × ', self.output)
        self.assertRegex(self.output, r'site00, site01, site02, \+42 more')

    def test_an_empty_folder_says_that_test_tools_follow_with_the_applications(self):
        self.setup('', 'q')
        self.assertNotIn('Database', self.output)
        self.assertIn('Test tools        added when an application needs them', self.output)
        self.assertIn('No test tools were needed yet', self.output)
        self.assertIn('Gaston installs its test tools in the background', ' '.join(self.output.split()))
        self.assertEqual(self.installs, ['serena'])
        self.assertIs(self.saved()['preferences'][project_tools.LATER], True)
        self.assertEqual(project_tools.read(self.root), {})  # Nothing is settled for later applications.

    def test_later_test_tools_can_be_switched_off(self):
        line = self.line_of_test_tools()
        self.setup(line, '1', '', '', 'q')
        self.assertIn('dev names the test tools it needs', self.output)
        self.assertIs(self.saved()['preferences'][project_tools.LATER], False)
        self.assertEqual(self.saved()['preferences'].get('setup_skipped_tests'), [])

    def line_of_test_tools(self):
        self.setup('q')
        return re.search(r'(\d)  Test tools', self.output)[1]

    def test_the_plan_records_what_it_settled(self):
        self.add_web()
        self.broken['browser'] = 'Error: https://cdn.example.com/x.zip 403'
        self.setup('', 'q')
        row = project_tools.read(self.root)['browser']
        self.assertEqual((row['status'], row['told']), ('failed', True))
        self.assertIn('cdn.example.com refused the download', row['reason'])
        self.assertNotIn('database', project_tools.read(self.root))

    def test_without_a_terminal_it_only_reports(self):
        self.add_java()
        self.assertFalse(self.setup(interactive=False))
        self.assertEqual(self.installs, [])
        self.assertIn('Run dev init in a terminal', self.output)

    def test_no_english_is_left_in_french(self):
        self.add_java()
        self.add_web()
        self.broken['browser'] = 'Error: https://cdn.example.com/x.zip 403'
        self.isolation = 'Linux isolation requires util-linux unshare/setpriv and iproute2'
        self.setup('', 'q', language='fr')
        self.assertEqual(self.saved()['preferences']['setup_language'], 'fr')
        self.assertIn('Gaston est prêt, sauf les tests navigateur', self.output)
        self.assertIsNone(re.search(r'\b(the|is|are|not|your|from|with|ready|found|requires|setup)\b(?!\.log)', self.output), self.output)

    def test_a_system_without_isolation_says_that_checks_ask_first(self):
        self.add_java()
        self.isolation = 'not implemented on this OS'
        for implemented, answers, expected in ((False, ('', 'q'), 'run directly on this computer'),
                                               (True, ('',), 'stay blocked on this machine')):
            with patch.object(network_isolation, 'isolation_implemented', return_value=implemented):
                self.setup(*answers)
            self.assertIn(expected, self.output)

    def test_the_language_of_the_terminal_is_suggested(self):
        self.assertEqual(setup_flow.system_language({'LANG': 'fr_FR.UTF-8'}), 'fr')
        self.assertEqual(setup_flow.system_language({'LC_ALL': 'C', 'LANG': 'fr_FR.UTF-8'}), 'en')


class ChangeTests(SetupCase):
    def test_the_plan_names_a_newer_model_and_keeps_the_saved_one(self):
        self.catalog = {**CATALOG, 'gpt-6.3-astra': ('high', 'xhigh')}
        config = json.loads(json.dumps(SAVED))
        self.setup('q', config=config)
        self.assertIn('gpt-6-astra, high effort (newer: gpt-6.3-astra)', self.output)
        self.assertEqual(config['models'], SAVED['models'])

    def test_a_line_can_be_changed_before_enter(self):
        self.add_java()
        self.setup('5', '2', '', 'q')
        self.assertEqual(self.saved()['preferences']['database_engine'], 'mysql')

    def test_test_tools_and_extras_are_remembered(self):
        self.add_java()
        self.add_web()
        self.setup('6', '1', '', '7', '2', '', '', 'q')
        self.assertNotIn('browser', self.installs)
        self.assertEqual(self.saved()['preferences']['setup_skipped_tests'], ['browser'])
        setup_flow.host_setup.offer_pgadmin.assert_called_once()
        self.setup('q')
        self.assertIn('Everything is ready', self.output)

    def test_extras_are_off_unless_chosen(self):
        self.add_java()
        self.setup('', 'q')
        setup_flow.host_setup.offer_pgadmin.assert_not_called()

    def test_changing_the_assistants_keeps_other_model_settings(self):
        self.setup('2', '3', '', 'q', config=SAVED)
        saved = self.saved()
        self.assertEqual((saved['preferences']['provider_mode'], saved['preferences']['reviewer']), ('codex', 'codex'))
        self.assertEqual(saved['models']['codex_builder'], 'gpt-6-astra')
        self.assertEqual(saved['models']['claude_reviewer'], 'claude-sonnet-5-5')

    def test_an_unavailable_saved_model_is_never_replaced_silently(self):
        config = json.loads(json.dumps(SAVED))
        config['models']['codex_builder'] = 'gpt-gone'
        self.setup('', 'gpt-6-astra', 'xhigh', '', 'q', config=config)
        self.assertIn('gpt-gone is not available, choose another', self.output)
        self.assertEqual(self.saved()['reasoning']['codex_builder'], 'xhigh')

    def test_without_a_model_list_the_saved_choice_stays_and_setup_is_incomplete(self):
        self.catalog = {}
        self.assertFalse(self.setup('', '', config=SAVED))
        self.assertEqual(self.saved()['models'], {**self.saved()['models'], **SAVED['models']})
        self.assertFalse(self.saved()['preferences']['models_configured'])


class MenuTests(SetupCase):
    """The same plan in a terminal with arrow keys."""

    def pick(self, *answers, **options):
        """Answer each menu with the label to choose; a set answers a list of switches."""
        left, self.menus = list(answers), []

        def select(rows, *, escape=None, **_):
            rows = list(rows)
            self.menus.append([row[1] for row in rows])
            wanted = left.pop(0)
            return escape if wanted == 'Esc' else next(row[0] for row in rows if row[1] == wanted)

        def toggle(rows, chosen, **_):
            self.menus.append([row[1] for row in rows])
            return {row[0] for row in rows if row[1] in left.pop(0)} if left else set(chosen)
        menu = setup_flow.menu
        with patch.object(menu, 'available', return_value=True), patch.object(menu, 'select', side_effect=select), \
                patch.object(menu, 'toggle', side_effect=toggle):
            result = self.setup(**options)
        self.assertEqual(left, [])
        return result

    def test_the_first_choice_accepts_the_plan(self):
        self.assertEqual(self.pick('Set it up', 'Start Gaston'), setup_flow.START)
        self.assertEqual(self.menus[0], ['Set it up', 'Change something', 'Cancel'])
        self.assertEqual(self.prompts, [])

    def test_cancelling_saves_nothing(self):
        self.pick('Cancel')
        self.assertFalse(self.config_file.exists())

    def test_a_setting_is_changed_and_the_plan_comes_back(self):
        self.pick('Change something', 'Language', 'Français', 'Configurer', 'Fermer')
        self.assertEqual(self.saved()['preferences']['setup_language'], 'fr')

    def test_going_back_changes_nothing(self):
        self.pick('Change something', 'Esc', 'Cancel')
        self.assertFalse(self.config_file.exists())

    def test_an_old_line_number_never_accepts_the_plan(self):
        with patch.object(setup_flow.menu, 'select') as select:
            setup_flow.Setup.pick({'': 'set it up', 'c': 'change', 'q': 'cancel'})
        self.assertEqual(select.call_args.kwargs['letters']['4'], 'c')
        self.assertFalse(select.call_args.kwargs['numbers'])


class LaterRunTests(SetupCase):
    def test_an_interrupted_setup_remembers_what_it_was_installing(self):
        self.add_java()
        self.broken['database'] = 'x'
        with patch.object(setup_flow.Setup, 'work', side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            self.setup('')
        progress = self.local/'setup-progress.json'
        self.assertEqual(json.loads(progress.read_text())['installing'], ['database', 'serena'])
        self.broken.clear()
        self.setup('', 'q')
        self.assertNotIn('installing', json.loads(progress.read_text()))

    def test_an_unchanged_project_starts_with_one_enter(self):
        self.add_java()
        self.setup('', 'q')
        self.assertEqual(self.setup(''), setup_flow.START)
        self.assertIn('Everything is ready. Nothing needs you.', self.output)
        self.assertEqual((self.installs, self.questions), ([], []))

    def test_closing_an_unchanged_project_is_not_a_cancellation(self):
        self.setup('', 'q')
        self.assertIsNone(self.setup('q'))
        self.assertNotIn('Cancelled', self.output)

    def test_only_what_is_new_is_listed(self):
        self.setup('', 'q')
        self.add_web()
        self.setup('', 'q')
        self.assertEqual(self.installs, ['browser'])

    def test_a_failed_download_leaves_gaston_usable(self):
        self.add_web()
        self.broken['browser'] = 'Error: download from https://cdn.example.com/chromium.zip failed: 403'
        self.assertTrue(self.setup('', 'q'))
        self.assertTrue(self.status()['ready'])
        self.assertIn('Gaston is ready, except browser tests', self.output)
        self.assertIn('cdn.example.com refused the download', self.output)
        self.assertIn('never as passed', self.output)
        row = next(row for row in self.status()['checks'] if row['name'] == 'Web Chromium')
        self.assertEqual(row['status'], 'OPTIONAL')

    def test_trying_again_repeats_only_what_failed(self):
        self.add_web()
        self.broken['browser'] = 'ENOTFOUND'
        self.replace(patch.object(setup_flow, 'explain_failure', side_effect=lambda *_: self.broken.clear() or 'offline'))
        self.setup('', 'r', 'q')
        self.assertEqual(self.installs, ['serena', 'browser', 'browser'])
        self.assertTrue(self.browser)

    def test_a_new_project_needs_serena_and_a_used_one_does_not(self):
        self.broken['serena'] = 'timed out'
        self.assertFalse(self.setup('', ''))
        self.assertIn('Serena', self.status()['blockers'][0])
        self.broken.clear()
        self.setup('', 'q')
        self.serena, self.broken['serena'] = False, 'timed out'
        self.assertTrue(self.setup('', 'q'))
        self.assertTrue(self.status()['ready'])

    def test_unapproved_hooks_are_reported_with_their_effect(self):
        self.hooks_reviewed = False
        self.setup('', 'q')
        self.assertIn('First, Codex asks you to approve', self.output)
        self.assertIn('Codex skips Gaston’s hooks until you approve them', self.output)

    def test_the_ubuntu_setting_is_offered_only_when_it_is_the_cause(self):
        self.add_java()
        for reason, restricted, offers in (('refused', True, 1), ('refused', False, 0), (None, True, 0)):
            self.isolation, self.restricted = reason, restricted
            with self.subTest(reason=reason, restricted=restricted), patch.dict(os.environ, {'GASTON_GLOBAL_HOME': str(self.root.parent/'home')}), \
                    patch.object(linux_userns, 'offer', return_value='declined') as offer:
                self.setup(*(('', 'q') if restricted and reason else ('',)))
                self.assertEqual(offer.call_count, offers)
                row = next(row for row in self.status()['checks'] if row['name'] == 'Offline managed verification')
                self.assertEqual(row['status'], 'OPTIONAL' if reason else 'OK')


class ExplanationTests(unittest.TestCase):
    def test_usual_failures_have_a_plain_cause(self):
        for log, text in (('GET https://a.example/x 403', 'a.example refused'),
                          ('from https://b.example/x\nconnect ECONNREFUSED\nxmlns=http://schemas.example', 'b.example could not be reached'), ('getaddrinfo ENOTFOUND', 'could not be reached'),
                          ('ENOSPC: no space left', 'disk is full'), ('EACCES', 'may not write'), ('request timed out', 'too long'),
                          ('segfault', 'log has the details')):
            with self.subTest(log=log):
                self.assertIn(text, setup_flow.explain_failure(log, 'en'))

    def test_a_database_is_read_from_manifests_never_from_env(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root/'.env').write_text('DATABASE_URL=postgres://secret')
            self.assertEqual(setup_flow.detect_database(root, ['.']), ('none', None))
            (root/'pom.xml').write_text('<artifactId>mysql-connector-j</artifactId>')
            self.assertEqual(setup_flow.detect_database(root, ['.']), ('mysql', 'pom.xml'))


class ChecklistTests(unittest.TestCase):
    def run_checklist(self, stream):
        log = io.StringIO()
        with contextlib.redirect_stdout(stream):
            checklist = terminal_ui.Checklist(['First', 'Second'], log)
            checklist.run(0, lambda: print('noise'))
            checklist.run(1, lambda: 'broken')
        return stream.getvalue(), log.getvalue()

    def test_redirected_output_is_plain_lines(self):
        shown, log = self.run_checklist(io.StringIO())
        self.assertNotIn('\x1b', shown)
        self.assertNotIn('noise', shown)
        self.assertIn('noise', log)
        self.assertIn('First', shown)
        self.assertIn('Second', shown)

    def test_an_ascii_terminal_gets_ascii_marks(self):
        stream = io.TextIOWrapper(io.BytesIO(), encoding='ascii')
        with contextlib.redirect_stdout(stream):
            terminal_ui.status_line('ok', 'Java', 'api')
            stream.flush()
        self.assertIn(b'Java', stream.buffer.getvalue())


if __name__ == '__main__':
    unittest.main()
