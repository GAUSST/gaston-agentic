"""Browser checks on a system without an isolated worker: only after approval, always labelled."""
from __future__ import annotations

import http.server
import json
import os
from pathlib import Path
import shutil
import socket
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

import acceptance_audit as audit
import managed_backend
import network_isolation
import verification_mcp as vm

QUOTE = 'yes, run it here'
APPROVED = {'allow_network': True, 'explicit_developer_approval': True, 'approval_quote': QUOTE}


def write_json(path, data):
    path.write_text(json.dumps(data), encoding='utf-8')


class Workspace(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='Gaston web check ')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.folder = self.root/'.agentic/runs/task-12345678'
        self.folder.mkdir(parents=True)
        write_json(self.folder/'state.json', {'status': 'blocked', 'stage': 'awaiting_lead_verification'})
        write_json(self.folder/'task.json', {'goal': 'Checkout page'})
        write_json(self.folder/'build.json', {'status': 'done', 'changed_files': ['shop/src/page.ts']})
        self.web = self.root/'shop'
        (self.web/'e2e').mkdir(parents=True)
        (self.web/'src').mkdir()
        (self.web/'src/page.ts').write_text('export const page = true', encoding='utf-8')
        write_json(self.web/'package.json', {'devDependencies': {'@playwright/test': '1.0.0'}})
        self.configure()
        (self.web/'e2e/page.spec.js').write_text('// replaced by the real check', encoding='utf-8')
        for change in (patch.object(vm, 'ROOT', self.root), patch.object(vm, 'LOCAL', self.root/'.agentic/local'),
                       patch.object(vm, '_authorized_delegate', return_value=True),
                       patch.object(network_isolation, 'isolation_implemented', return_value=False)):
            change.start()
            self.addCleanup(change.stop)

    def configure(self, server=''):
        (self.web/'playwright.config.js').write_text(
            "module.exports = { testDir: './e2e', workers: 1, use: { baseURL: process.env.PLAYWRIGHT_BASE_URL }, %s };\n"
            % server, encoding='utf-8')

    def check(self, **options):
        return vm.run_task_acceptance_check('task-12345678', 'web', 'shop', **options)


class ApprovalTests(Workspace):
    def test_nothing_runs_without_approval(self):
        with patch.object(vm, '_run_browser_without_isolation') as run:
            blocked = self.check()
            self.assertEqual(blocked['status'], 'blocked')
            self.assertIn('request_network_approval', blocked['evidence']['instruction'])
            self.assertEqual(self.check(allow_network=True)['status'], 'blocked')
            with patch.object(vm, '_latest_native_approval', return_value=(None, None)):
                refused = self.check(**APPROVED)
            self.assertEqual((refused['status'], refused['reason_code']), ('blocked', 'NETWORK_APPROVAL_REQUIRED'))
            run.assert_not_called()

    def test_an_approved_pass_counts_and_stays_labelled(self):
        result = network_isolation.not_isolated({'status': 'pass', 'project': 'shop'})
        with patch.object(vm, '_grant_network', return_value=None) as grant, \
             patch.object(vm, '_run_browser_without_isolation', return_value=result):
            self.assertEqual(self.check(test_filter='page.spec.js', **APPROVED)['status'], 'pass')
        self.assertEqual(grant.call_args.args, ('task_web', 'shop', QUOTE))
        self.assertEqual(grant.call_args.kwargs, {'task_id': 'task-12345678', 'goal': 'browser', 'test_filter': 'page.spec.js'})
        entry = audit.current(self.folder)[-1]
        self.assertEqual(entry['result'], 'pass')
        self.assertEqual(entry['evidence']['isolation'], 'none')
        self.assertIs(entry['parameters']['network_enforced'], False)
        self.assertEqual(entry['parameters']['network_approval_quote'], QUOTE)

    def test_the_question_names_the_risk_and_isolating_systems_refuse_it(self):
        scope = {'operation': 'task_web', 'project': 'shop', 'goal': 'browser', 'task_id': 'task-12345678'}
        prompt = vm._network_batch_prompt(vm._network_scopes([scope]))
        self.assertIn('without isolation', prompt)
        self.assertIn('any service running on this computer', prompt)
        self.assertIn('browser — shop — task task-12345678', prompt)
        with self.assertRaises(ValueError):
            vm._network_scopes([{**scope, 'project': 'elsewhere'}])
        with patch.object(network_isolation, 'isolation_implemented', return_value=True):
            with self.assertRaisesRegex(ValueError, 'run isolated on this system'):
                vm._network_scopes([scope])
            with patch.object(vm, '_run_browser_without_isolation') as run:
                self.assertIn('run isolated on this system', self.check(**APPROVED)['reason'])
            run.assert_not_called()


@unittest.skipUnless(os.environ.get('GASTON_LIVE_WEB_MODULES'), 'Requires Playwright Test with Chromium')
class RealBrowserTests(Workspace):
    """The approved path with a real browser, server and process cleanup."""

    def setUp(self):
        super().setUp()
        shutil.copytree(os.environ['GASTON_LIVE_WEB_MODULES'], self.web/'node_modules')
        (self.web/'e2e/page.spec.js').write_text(
            "const { test, expect } = require('@playwright/test');\n"
            "test('page', async ({ page, request }) => {\n"
            "  await page.goto('/');\n"
            "  await expect(page.locator('h1')).toHaveText('Shop');\n"
            "  expect((await request.get(%s)).ok()).toBe(true);\n"
            "});\n" % json.dumps(self.service()), encoding='utf-8')

    def service(self):
        """A program of the developer: reachable, which is what the label says."""
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        return 'http://127.0.0.1:%d/' % server.server_address[1]

    def approved(self):
        with patch.object(vm, '_grant_network', return_value=None):
            result = self.check(**APPROVED)
        self.assertEqual(result['status'], 'pass', json.dumps(result, indent=1, default=str))
        evidence = result['evidence']
        self.assertEqual((evidence['isolation'], evidence['network_enforced'], evidence['network_allowed']),
                         ('none', False, True))
        return evidence

    def test_real_browser_with_its_own_web_server(self):
        with socket.socket() as free:
            free.bind(('127.0.0.1', 0))
            port = free.getsockname()[1]
        public = self.web/'public'
        public.mkdir()
        (public/'index.html').write_text('<h1>Shop</h1>', encoding='utf-8')
        command = '"%s" -m http.server %d --bind 127.0.0.1 --directory public' % (sys._base_executable, port)
        self.configure('webServer: { command: %s, port: %d }, projects: [{ name: "chromium", use: { browserName: "chromium", '
                       'baseURL: "http://127.0.0.1:%d" } }]' % (json.dumps(command), port, port))
        self.approved()
        managed_backend._confirm_endpoint_closed(port)

    def test_real_browser_with_a_managed_backend(self):
        backend = self.root/'backend'
        source = backend/'src/test/java/example/Launcher.java'
        source.parent.mkdir(parents=True)
        source.write_text('class Launcher {}', encoding='utf-8')
        (backend/'pom.xml').write_text('<project/>', encoding='utf-8')
        write_json(backend/'src/test/http.json', {'cases': [{'name': 'health', 'path': '/health', 'expected_status': 200,
                                                                'expect_json': {'status': 'UP'}}]})
        write_json(backend/'gaston-e2e.json', {'main_class': 'example.Launcher', 'suite': 'src/test/http.json',
                                               'readiness_path': '/health'})
        write_json(self.web/'gaston-web-e2e.json', {'backend_project': 'backend'})
        (backend/'fixture.py').write_text('''
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.send_header('Content-Type', 'text/html'); self.end_headers()
        self.wfile.write(b'{"status": "UP"}' if self.path == '/health' else b'<h1>Shop</h1>')
HTTPServer(('127.0.0.1', urlparse(os.environ['AGENTIC_TEST_API_BASE_URL']).port), Handler).serve_forever()
''', encoding='utf-8')
        if os.name == 'nt':
            (backend/'mvnw.cmd').write_text('@echo off\n"%s" "%%~dp0fixture.py"\nexit /b %%ERRORLEVEL%%\n'
                                            % sys._base_executable, encoding='utf-8')
        else:
            (backend/'mvnw').write_text('#!/bin/sh\nexec "%s" "$(dirname "$0")/fixture.py"\n' % sys.executable, encoding='utf-8')
            (backend/'mvnw').chmod(0o755)
        with patch.object(managed_backend.backend_runner, 'select_jdk', return_value={'home': str(self.root), 'version': 25}):
            evidence = self.approved()
        self.assertEqual(evidence['process_cleanup'], 'complete')
        self.assertEqual(evidence['endpoint_cleanup'], 'confirmed_closed')


if __name__ == '__main__':
    unittest.main()
