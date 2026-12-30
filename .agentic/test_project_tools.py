"""A project that starts empty gets its test tools when the applications appear."""
import contextlib
import io
import json
import os
import platform
from pathlib import Path
import subprocess
import tempfile
import time
import unittest
from unittest.mock import patch

import playwright_tools
import project_tools
import readiness
import setup_wizard

WEB = '{"name": "shop", "dependencies": {"react-dom": "19.0.0"}}'


class ProjectCase(unittest.TestCase):
    """An installed, still empty project. Browser installs run self.install()."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()/'app'
        self.local = self.root/'.gaston/local'
        self.local.mkdir(parents=True)
        self.save({'later': True})
        self.browser, self.error, self.installs, self.started = False, None, 0, []
        platform.uname()  # Python 3.11 and older run a command for this once on Windows; Popen is replaced below.
        for item in (patch.dict(os.environ, {'GASTON_ENGINE_MODE': 'central', 'GASTON_ENGINE_PROJECT': str(self.root),
                                             'GASTON_LEAD_TOKEN': 'secret', 'NO_COLOR': '1'}),
                     patch.object(playwright_tools, 'HARNESS', Path('.gaston/local/playwright-tests')),
                     patch.object(playwright_tools, 'MCP_HARNESS', Path('.gaston/local/playwright-mcp')),
                     patch.object(playwright_tools, 'setup_readiness', side_effect=lambda _root: {'Node.js 20+': True, 'Playwright Chromium': self.browser}),
                     patch.object(playwright_tools, 'configure', side_effect=self.install),
                     patch('subprocess.Popen', side_effect=self.start)):
            item.start()
            self.addCleanup(item.stop)

    def save(self, choice):
        preferences = {'builder': 'claude', 'reviewer': 'claude', 'provider_mode': 'claude'}
        if 'later' in choice:
            preferences[project_tools.LATER] = choice['later']
        (self.root/'.gaston/config.json').write_text(json.dumps({'preferences': preferences}))

    def preference(self):
        return json.loads((self.root/'.gaston/config.json').read_text())['preferences'].get(project_tools.LATER)

    def start(self, argv, **options):
        self.started.append((argv, options))

    def install(self, _root, **options):
        self.installs += 1
        self.assertTrue(options['approved'])
        if self.error:
            print(self.error)
        else:
            self.browser = True

    def add_web(self):
        (self.root/'shop').mkdir()
        (self.root/'shop/package.json').write_text(WEB)

    def work(self):
        """What the started background process does."""
        with open(self.local/project_tools.LOG, 'w', encoding='utf-8') as log, contextlib.redirect_stdout(log):
            project_tools.work(self.root, self.started[-1][0][3:])

    def dev(self, answer=True):
        """The setup steps of one ordinary start: (questions, output)."""
        import workspace_checks
        config, _ = workspace_checks.refresh(self.root, json.loads((self.root/'.gaston/config.json').read_text()))
        asked, output = [], io.StringIO()

        def ask(question, **_):
            asked.append(question)
            return answer

        context = readiness.Context(self.root, config, self.local, interactive=True, lang='en', ask=ask)
        with contextlib.redirect_stdout(output):
            found = project_tools.problem(context)
            if found:
                print(found)
                project_tools.offer(context)
            project_tools.report_finished(self.root)
        return asked, ' '.join(output.getvalue().split())


class WhileGastonIsOpenTests(ProjectCase):
    def test_nothing_starts_before_there_is_an_application(self):
        project_tools.check(self.root)
        self.assertEqual((self.started, project_tools.read(self.root)), ([], {}))

    def test_the_first_web_application_starts_one_installation_and_reports_it(self):
        self.add_web()
        project_tools.check(self.root)
        project_tools.check(self.root)
        self.assertEqual([argv[3:] for argv, _ in self.started], [['browser']])
        self.assertNotIn('GASTON_LEAD_TOKEN', self.started[0][1]['env'])
        self.assertEqual([row['status'] for row in project_tools.news(self.root)], ['installing'])
        self.assertEqual(project_tools.news(self.root), [])  # Said once.
        self.work()
        self.assertEqual([row['status'] for row in project_tools.news(self.root)], ['ready'])
        asked, output = self.dev()
        self.assertEqual((asked, output), ([], '+ Installed while you worked: browser tests') if output.startswith('+')
                         else ([], '✓ Installed while you worked: browser tests'))
        self.assertEqual(self.dev(), ([], ''))
        self.assertEqual(self.installs, 1)

    def test_a_result_that_arrives_while_the_lead_is_told_is_kept_and_told_next(self):
        self.add_web()
        project_tools.check(self.root)
        mark = project_tools._mark

        def finish_first(*args):
            self.work()
            mark(*args)

        with patch.object(project_tools, '_mark') as slow:
            slow.side_effect = lambda *args: (setattr(project_tools, '_mark', mark), finish_first(*args))
            self.assertEqual([row['status'] for row in project_tools.news(self.root)], ['installing'])
        self.assertEqual(project_tools.status(self.root)['browser']['status'], 'ready')
        self.assertEqual([row['status'] for row in project_tools.news(self.root)], ['ready'])

    def test_a_failure_reaches_the_lead_with_its_reason_and_is_not_repeated(self):
        self.add_web()
        project_tools.check(self.root)
        self.error = 'Error: https://cdn.example.com/x.zip 403'
        self.work()
        row, = project_tools.news(self.root)
        self.assertEqual(row['status'], 'failed')
        self.assertIn('cdn.example.com refused the download', row['message'])
        project_tools.check(self.root)
        self.assertEqual(len(self.started), 1)
        asked, output = self.dev(answer=False)
        self.assertEqual(asked, ['Try again now?'])
        self.assertIn('Last attempt: cdn.example.com refused', output)
        self.assertEqual(self.dev(), ([], ''))

    def test_a_program_that_cannot_start_is_a_failure_too(self):
        self.add_web()
        with patch('subprocess.Popen', side_effect=OSError('no more processes')):
            project_tools.check(self.root)
        self.assertEqual(project_tools.status(self.root)['browser'], {'status': 'failed', 'reason': 'no more processes'})

    def test_without_the_developers_agreement_nothing_is_installed_but_it_is_said(self):
        for choice in ({}, {'later': False}):
            with self.subTest(choice):
                self.save(choice)
                (self.local/project_tools.STATE).unlink(missing_ok=True)
                if not (self.root/'shop').exists():
                    self.add_web()
                project_tools.check(self.root)
                self.assertEqual(self.started, [])
                self.assertIn('running dev offers to install them', project_tools.news(self.root)[0]['message'])

    def test_an_installation_that_was_cut_off_starts_clean_and_not_forever(self):
        self.add_web()
        partial = self.local/'playwright-tests/node_modules/@playwright'
        for attempt in (1, 2):
            partial.mkdir(parents=True, exist_ok=True)
            project_tools.check(self.root)
            self.assertEqual(len(self.started), attempt)
            # The worker held its lock and disappeared without a result.
            project_tools._mark(self.root, project_tools.read(self.root), 'claimed')
            self.assertFalse(project_tools.running(self.root))
        self.assertFalse(partial.exists())
        project_tools.check(self.root)
        self.assertEqual(len(self.started), 2)
        self.assertEqual(self.dev()[0], [])  # Already agreed: dev finishes it without a question.
        self.assertTrue(self.browser)

    def test_browser_checks_wait_for_a_running_installation_only(self):
        self.add_web()
        project_tools.check(self.root)
        self.assertIn('nothing was run', project_tools.refusal(self.root, 'run_web_smoke', {}))
        self.assertTrue(project_tools.refusal(self.root, 'run_task_acceptance_check', {'kind': 'web'}))
        self.assertIsNone(project_tools.refusal(self.root, 'run_task_acceptance_check', {'kind': 'backend'}))
        self.assertIsNone(project_tools.refusal(self.root, 'run_backend_tests', {}))
        self.work()
        self.assertIsNone(project_tools.refusal(self.root, 'run_web_smoke', {}))

    def test_the_lead_hears_about_it_with_the_result_of_the_builder(self):
        import verification_mcp as server
        self.add_web()
        calls = {**server.CALLS, 'complete_lead_implementation': lambda _args: server.response('ready'),
                 'run_web_smoke': lambda _args: self.fail('a check ran on a half-installed browser')}

        def call(name):
            answer = server.handle({'method': 'tools/call', 'params': {'name': name, 'arguments': {}}})
            return json.loads(answer['content'][0]['text'])

        with patch.object(server, 'LIVE_SERVER', True), patch.object(server, 'ROOT', self.root), patch.object(server, 'CALLS', calls), \
             patch.object(server, '_authorized_delegate', return_value=True), \
             patch.object(server, 'wait_for_builder', return_value=server.response('ready')), \
             patch('evidence_efficiency.record_tool_telemetry'), \
             patch.object(server.hashlib, 'sha256', return_value=type('Hash', (), {'hexdigest': lambda _self: server.MANIFEST_SHA256})()):
            self.assertEqual(call('complete_lead_implementation')['test_tools'][0]['status'], 'installing')
            refused = call('run_web_smoke')
            self.assertEqual((refused['status'], refused['blocker']), ('blocked', 'test_tools_installing'))
            self.assertNotIn('test_tools', call('complete_lead_implementation'))

    def test_connecting_maestro_is_left_to_the_next_start(self):
        # `claude mcp add` edits settings that the open Lead conversation is using.
        (self.root/'phone').mkdir()
        (self.root/'phone/package.json').write_text('{"dependencies": {"expo": "54.0.0", "react-native": "0.81.0"}}')
        state = {'Java >= 17': True, 'Maestro CLI': False, 'claude Maestro MCP': False}
        registered = []

        def maestro(**options):
            registered.append(options['register_mcp'])
            state['Maestro CLI'] = True
            state['claude Maestro MCP'] = options['register_mcp']
            return True

        with patch.object(setup_wizard, 'mobile_test_readiness', side_effect=lambda *_a, **_k: dict(state)), \
             patch('eng.maestro_setup', side_effect=maestro):
            project_tools.check(self.root)
            self.assertEqual(self.started[0][0][3:], ['mobile'])
            self.work()
            self.assertEqual(project_tools.status(self.root)['mobile']['status'], 'finish')
            self.assertEqual(self.dev()[0], [])
        self.assertEqual(registered, [False, True])
        self.assertEqual(project_tools.status(self.root)['mobile']['status'], 'ready')

    def test_a_missing_prerequisite_is_named(self):
        self.add_web()
        project_tools.check(self.root)
        with patch.object(playwright_tools, 'setup_readiness', return_value={'Node.js 20+': False, 'Playwright Chromium': False}):
            self.work()
        self.assertEqual(project_tools.status(self.root)['browser']['reason'], 'Node.js 20 or newer is not installed.')
        self.assertEqual(self.installs, 0)


class AtTheNextStartTests(ProjectCase):
    def test_an_updated_project_with_an_application_is_asked_once(self):
        self.save({})
        self.add_web()
        asked, output = self.dev()
        self.assertEqual(len(asked), 1)
        self.assertIn('browser tests (Playwright and Chromium)', output)
        self.assertEqual((self.installs, self.preference()), (1, True))
        self.assertEqual(self.dev(), ([], ''))

    def test_a_no_is_remembered_for_this_kind(self):
        self.save({})
        self.add_web()
        self.assertEqual(len(self.dev(answer=False)[0]), 1)
        self.assertEqual(self.dev(), ([], ''))
        self.assertEqual((self.installs, self.preference()), (0, None))

    def test_an_updated_empty_project_is_asked_once_about_later_applications(self):
        for answer in (True, False):
            with self.subTest(answer):
                self.save({})
                self.assertEqual(len(self.dev(answer)[0]), 1)
                self.assertIs(self.preference(), answer)
                self.assertEqual(self.dev(), ([], ''))

    def test_a_tool_that_was_switched_off_or_is_already_there_is_not_mentioned(self):
        self.save({})
        self.add_web()
        self.browser = True
        self.assertEqual(self.dev(), ([], ''))
        (self.local/project_tools.STATE).unlink()
        self.browser = False
        config = json.loads((self.root/'.gaston/config.json').read_text())
        config['preferences']['setup_skipped_tests'] = ['browser']
        (self.root/'.gaston/config.json').write_text(json.dumps(config))
        self.assertEqual(self.dev(), ([], ''))

    def test_a_failure_at_the_start_is_shown_and_not_asked_again(self):
        self.add_web()
        self.error = 'Error: https://cdn.example.com/x.zip 403'
        asked, output = self.dev()
        self.assertEqual(asked, [])
        self.assertIn('cdn.example.com refused the download', output)
        self.assertIn('blocked, never as passed', output)
        self.assertEqual(self.dev(), ([], ''))

    def test_dev_waits_for_the_installation_and_can_be_told_not_to(self):
        self.add_web()
        project_tools.check(self.root)

        def finish(_seconds):
            self.work()

        with patch.object(project_tools.time, 'sleep', side_effect=finish), contextlib.redirect_stdout(io.StringIO()):
            project_tools.wait(self.root)
        self.assertEqual(project_tools.status(self.root)['browser']['status'], 'ready')
        output = io.StringIO()
        with patch.object(project_tools, 'running', return_value=True), contextlib.redirect_stdout(output), \
             patch.object(project_tools.time, 'sleep', side_effect=KeyboardInterrupt):
            project_tools.wait(self.root)
        self.assertIn('continues in the background', output.getvalue())


    def test_a_worker_that_starts_during_the_look_counts_as_running(self):
        """It takes the lock and marks its rows between the two things running() reads."""
        self.add_web()
        project_tools.check(self.root)
        (self.local/project_tools.LOCK).touch()

        @contextlib.contextmanager
        def free_until_now(*_args, **_options):
            yield
            state = self.local/'test-tools.json'
            state.write_text(json.dumps(json.loads(state.read_text())).replace('"told"', '"claimed": true, "told"', 1))
        with patch.object(project_tools, 'file_lock', free_until_now):
            self.assertTrue(project_tools.running(self.root))


class RealProcessTests(unittest.TestCase):
    def test_the_background_process_runs_on_this_system(self):
        """Without Node.js nothing is downloaded; the reason still reaches the record."""
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            (root/'.gaston/local').mkdir(parents=True)
            (root/'.gaston/config.json').write_text(json.dumps(
                {'preferences': {'builder': 'claude', 'reviewer': 'claude', project_tools.LATER: True}}))
            (root/'package.json').write_text(WEB)
            started, start = [], subprocess.Popen

            def remember(*args, **options):
                started.append(start(*args, **options))
                return started[-1]
            with patch.dict(os.environ, {'GASTON_ENGINE_MODE': 'central', 'GASTON_ENGINE_PROJECT': str(root), 'PATH': str(root/'nothing')}):
                with patch.object(project_tools.subprocess, 'Popen', side_effect=remember):
                    project_tools.check(root)
                deadline = time.monotonic() + 60
                while project_tools.running(root) and time.monotonic() < deadline:
                    time.sleep(.1)
                early = project_tools.status(root)
                # The result is recorded just before the process ends. Windows keeps its log open until then.
                self.assertEqual([process.wait(timeout=60) for process in started], [0])
                self.assertEqual(early, project_tools.status(root), 'not reported as finished too early')
                log, result = (root/'.gaston/local'/project_tools.LOG).read_text(), project_tools.status(root).get('browser')
            self.assertEqual(result, {'status': 'failed', 'reason': 'Node.js 20 or newer is not installed.'}, log)


if __name__ == '__main__':
    unittest.main()
