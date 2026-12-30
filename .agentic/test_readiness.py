"""An updated project is offered the same setup steps as a new one."""
import ast
import contextlib
import inspect
import io
import json
import os
from pathlib import Path
import tempfile
import textwrap
import unittest
from unittest.mock import patch

import central_update
import linux_userns
import native_hooks
import network_isolation
import project_tools
import readiness
import serena_tools
import setup_flow
import setup_wizard
import ui_quality

# Everything run_setup may ask about or install outside readiness.STEPS, with the
# reason a project that was already set up does not need it after an update.
SETUP_ONLY = {
    'question: Sign in to {agent.capitalize()} now?': 'the provider reports a missing sign-in when dev starts it',
    'ui_quality.reconcile': 'dev update and dev run it too',
    'install_agent': 'dev names a missing provider and stops',
    'host_setup.install': 'the test_tools step asks for the same packages',
    'host_setup.offer_docker_start': 'the test_tools step asks the same',
    'host_setup.offer_mac_docker_install': 'the test_tools step asks the same',
    'host_setup.offer_pgadmin': 'optional desktop program',
    'host_setup.offer_workbench': 'optional desktop program',
    'native_stack.install_dependencies': "the project's own dependencies, which a project in use already manages",
    'self.development_database().provision': 'optional database chosen per project',
    'self.maestro_setup': 'the test_tools step runs the same job',
    'self.playwright_setup': 'the test_tools step runs the same job',
    'database_check': 'the test_tools step runs the same job',
    'install_native_hooks': 'dev update and dev refresh installed hooks',
    'choose_language': 'saved choice', 'select_database_engine': 'saved choice',
    'model_menu.pick_role_model': 'saved choice', 'model_menu.pick_effort': 'saved choice',
    'select_codex_lead_tool_profile': 'saved choice', 'select_codex_lead_approval': 'saved choice',
}


def interactions(function):
    """Name every call through which this function can ask or install something."""
    def text(node):
        if isinstance(node, ast.JoinedStr):
            return ''.join(p.value if isinstance(p, ast.Constant) else '{' + ast.unparse(p.value) + '}' for p in node.values)
        if isinstance(node, ast.Call) and node.args:
            return text(node.args[0 if ast.unparse(node.func) == 'self.t' else 1])  # self.t(english, french), tr(lang, ...)
        return ast.literal_eval(node)

    found = set()
    for node in ast.walk(ast.parse(textwrap.dedent(inspect.getsource(function)))):
        if not isinstance(node, ast.Call):
            continue
        name = ast.unparse(node.func).removeprefix('tools.')
        if name == 'install_command':
            continue  # Only names a command.
        if name.startswith('self.') and hasattr(function, name[5:]):
            continue  # Its own code is read too.
        if name == 'yesno' and isinstance(node.args[0], ast.Name):
            continue  # Passes on the question of a shared step.
        if name == 'yesno':
            found.add('question: ' + text(node.args[0]))
        elif (name.split('.')[-1].startswith(('install', 'offer', 'provision', 'pick_', 'choose_', 'database_check')) or name.endswith('_setup')
              or {'ask', 'interactive', 'approve', 'approved', 'config'}.intersection(k.arg for k in node.keywords)):
            found.add(name)
    return found


class Project(unittest.TestCase):
    """A finished project whose machine lacks everything newer releases set up."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name).resolve()
        self.root, self.local, self.machine = base/'app', base/'app/.gaston/local', base/'gaston-home'
        self.local.mkdir(parents=True)
        self.config = {'preferences': {'builder': 'codex', 'reviewer': 'claude', 'provider_mode': 'both'},
                       'models': {'codex_builder': 'gpt-6-luna'}, 'project': {'discovered_roots': {'web': ['web']}}}
        self.write('config.json', self.config)
        self.write('local/setup-status.json', {'ready': True, 'project': str(self.root)})
        (self.root/'.codex').mkdir()
        (self.root/'.codex/hooks.json').write_text('{"version": 1}')
        self.turned_off = False
        self.blocked, self.approved, self.serena, self.asked = True, False, None, []
        self.browser = False
        for item in (patch.dict(os.environ, {'GASTON_ENGINE_MODE': 'central', 'GASTON_ENGINE_PROJECT': str(self.root),
                                             'GASTON_GLOBAL_HOME': str(self.machine), 'CODEX_HOME': str(base/'codex')}),
                     patch.object(linux_userns, 'restricted', side_effect=lambda: self.blocked),
                     patch.object(linux_userns, 'turned_off_by_gaston', side_effect=lambda: self.turned_off),
                     patch.object(network_isolation, 'unavailable_reason', side_effect=lambda: 'refused' if self.blocked else None),
                     patch.object(linux_userns, 'offer', side_effect=self.offer_setting),
                     patch.object(native_hooks, 'hook_configuration_issues', return_value=[]),
                     patch('codex_launch.hooks_approved', side_effect=lambda *_: self.approved),
                     patch('shutil.which', side_effect=lambda name, **_: name),
                     patch.object(serena_tools, 'executable', side_effect=lambda _root: self.serena),
                     patch.object(serena_tools, 'supported', side_effect=bool),
                     patch('playwright_tools.setup_readiness', side_effect=lambda _root: {'Chromium': self.browser}),
                     patch('playwright_tools.configure', side_effect=self.install_browser),
                     patch.object(setup_wizard, 'open_codex_hook_review', side_effect=self.review_hooks),
                     patch('session_store.Store.assert_no_unmanaged_native')):
            item.start()
            self.addCleanup(item.stop)

    def write(self, name, value):
        (self.root/'.gaston'/name).write_text(json.dumps(value))

    def offer_setting(self, *, ask, **_):
        if not ask('setting?', default=False):
            return 'declined'
        self.blocked = False
        return 'applied'

    def install_browser(self, _root, **options):
        self.assertTrue(options['approved'])
        self.browser = True

    def review_hooks(self, _root):
        self.approved = True
        return 0

    def start(self, answer=False, terminal=True):
        """One ordinary dev start; return the questions it asked."""
        asked = []

        def ask(question, **_):
            asked.append(question)
            return answer

        with patch.object(setup_wizard, 'yesno', side_effect=ask), patch('sys.stdin') as stdin, \
             contextlib.redirect_stdout(io.StringIO()):
            stdin.isatty.return_value = terminal
            readiness.offer_open_steps(self.root, self.config, self.local, lang='en')
        return asked

    def announced(self):
        lines = []
        readiness.announce(self.root, output=lines.append)
        return lines

    def saved_files(self):
        return {p: p.read_bytes() for p in self.root.parent.rglob('*') if p.is_file()}


class UpdatedProjectTests(Project):
    def test_update_names_every_open_step_and_changes_nothing(self):
        before = self.saved_files()
        lines = self.announced()
        self.assertEqual(len(lines), 1 + len(readiness.STEPS), lines)
        self.assertIn('run dev', lines[0])
        for word in ('Ubuntu', 'Codex', 'Serena', 'browser tests'):
            self.assertEqual(sum(word in line for line in lines), 1)
        self.assertEqual(self.saved_files(), before)

    def test_the_previous_updater_reaches_the_announcement(self):
        # Installed releases run exactly this call of the new release.
        (self.root/'.gaston/project.json').write_text(json.dumps(
            {'schema': 1, 'kind': 'gaston-project', 'engine': 'gaston-agentic-cli', 'created_with': '2.6.0'}))
        lines = []
        ui_quality.reconcile(self.root, retry_dependencies=True, output=lines.append)
        self.assertTrue(any('Ubuntu' in line for line in lines), lines)
        lines.clear()
        ui_quality.reconcile(self.root, output=lines.append)  # an ordinary start asks instead
        self.assertEqual(lines, [])

    def test_dev_asks_once_and_a_no_is_respected(self):
        self.assertEqual(len(self.start(answer=False)), len(readiness.STEPS))
        self.assertEqual(self.start(answer=False), [])
        self.assertEqual(self.announced(), [])
        self.assertTrue(self.blocked)
        self.assertEqual(json.loads((self.root/'.gaston/config.json').read_text()), self.config)

    def test_another_project_on_this_machine_is_not_asked_about_the_setting_again(self):
        self.start(answer=False)
        (self.local/readiness.ANSWERS).unlink()
        self.assertNotIn('setting?', self.start())

    def test_a_no_to_turning_the_protection_off_is_not_a_no_to_the_permission(self):
        self.machine.mkdir()
        (self.machine/readiness.ANSWERS).write_text(json.dumps({'isolated_checks': 'declined'}))
        self.assertIn('setting?', self.start())
        self.assertNotIn('setting?', self.start())

    def test_a_protection_gaston_turned_off_is_offered_back_in_any_project(self):
        self.blocked, self.turned_off = False, True
        self.config['project']['discovered_roots'] = {}
        self.write('config.json', self.config)
        self.assertTrue(any('turned off on this machine can be turned back on' in line for line in self.announced()))
        self.assertIn('setting?', self.start())
        self.assertNotIn('setting?', self.start())

    def test_a_changed_hook_command_needs_a_new_review(self):
        self.start(answer=False)
        (self.root/'.codex/hooks.json').write_text('{"version": 2}')
        self.assertEqual([q for q in self.start() if 'hooks' in q], ['Open Codex to review these hooks?'])

    def test_the_last_approval_says_what_later_updates_can_do(self):
        promise = 'signed Gaston updates can change what these hooks do without Codex asking you again'
        for script, expected in ((self.machine/native_hooks.STABLE_HOOK_ENTRY, True),
                                 (self.machine/'versions/v2.7.0/gaston_engine/native_hooks.py', False)):
            shown = io.StringIO()
            context = readiness.Context(self.root, self.config, self.local, interactive=True, lang='en',
                                        ask=lambda *_a, **_k: False)
            with patch.object(native_hooks, 'hook_script', return_value=script), contextlib.redirect_stdout(shown):
                readiness.codex_hooks(context, {})
            self.assertEqual(promise in ' '.join(shown.getvalue().split()), expected)

    def test_hooks_already_approved_in_codex_are_not_asked_about(self):
        self.approved = True
        self.assertFalse(any('hooks' in q for q in self.start()))

    def test_yes_completes_the_setting_and_the_hook_review(self):
        self.start(answer=True)
        self.assertFalse(self.blocked)
        self.assertTrue(self.approved)
        self.assertTrue(self.browser)
        self.assertFalse((self.machine/readiness.ANSWERS).exists())

    def test_nothing_is_asked_without_a_terminal_or_while_a_conversation_is_open(self):
        self.assertEqual(self.start(answer=True, terminal=False), [])
        with patch('session_store.Store.assert_no_unmanaged_native', side_effect=RuntimeError('open chat')):
            self.assertEqual(self.start(answer=True), [])
        self.assertTrue(self.blocked)

    def test_a_ready_machine_sees_nothing(self):
        self.blocked, self.approved, self.serena, self.browser = False, True, '/bin/serena', True
        self.assertEqual((self.announced(), self.start()), ([], []))

    def test_an_unfinished_project_is_left_to_dev_init(self):
        self.write('local/setup-status.json', {'ready': False})
        self.assertEqual(self.announced(), [])


class SetupCoverageTests(unittest.TestCase):
    def test_every_setup_interaction_reaches_updated_projects_or_says_why_not(self):
        found = interactions(setup_flow.Setup)
        shared = {name for name in found if name.startswith('readiness.')}
        unexplained = found - shared - set(SETUP_ONLY) - {'readiness.Context'}
        self.assertEqual(unexplained, set(), 'dev init has a step that dev update does not know about. '
                         'Add it to readiness.STEPS, or to SETUP_ONLY with the reason.')
        self.assertEqual(set(SETUP_ONLY) - found, set(), 'dev init no longer has these steps.')

    def test_setup_and_updates_use_the_same_steps(self):
        source = inspect.getsource(setup_flow.Setup)
        for step in readiness.STEPS:
            if step.name != 'test_tools':
                self.assertIn(f'readiness.{step.name}(', source)
        # This one works the other way round: it runs the jobs of the setup plan.
        self.assertIn('setup.inspect_tests()', inspect.getsource(project_tools))
        self.assertIn('self.inspect_tests()', source)

    def test_a_step_added_only_to_setup_is_noticed(self):
        # The shape PR 116 had: a direct offer inside dev init.
        def run_setup(interactive, ask, probe):
            linux_userns.offer(interactive=interactive, ask=ask, probe=probe)
        self.assertEqual(interactions(run_setup), {'linux_userns.offer'})


class WordingTests(unittest.TestCase):
    def test_accessibility_line_says_what_is_missing_whether_it_matters_and_what_to_do(self):
        def text(npm='npm', **kwargs):
            with patch.object(ui_quality.shutil, 'which', return_value=npm):
                return ui_quality._accessibility_text('missing_optional', **kwargs)
        for line in (text(asking=False, undecided=True), text(asking=False, undecided=False)):
            for words in ('not installed (optional)', 'accessibility check', 'Nothing else is affected'):
                self.assertIn(words, line)
            self.assertNotIn('missing_optional', line)
        self.assertIn('next dev asks', text(asking=False, undecided=True))
        self.assertIn('run dev init', text(asking=False, undecided=False))
        self.assertIn('install npm', text(npm=None, asking=False, undecided=True))
        self.assertTrue(text(asking=True, undecided=True).endswith('Nothing else is affected.'))

    def test_rollback_mentions_the_codex_review_only_when_hooks_changed(self):
        for changed in (True, False):
            lines = []
            central_update._note_codex_review({'claude': True, 'codex': changed}, lines.append)
            self.assertEqual(len(lines), changed)


if __name__ == '__main__':
    unittest.main()
