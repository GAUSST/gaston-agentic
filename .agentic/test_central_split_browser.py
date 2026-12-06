"""Split frontend/backend URL contract and actual headed spec selection."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import web_acceptance as web
import verification_mcp as vm
import managed_backend

class SplitBrowserTests(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory();self.addCleanup(td.cleanup);self.root=Path(td.name).resolve()
        self.front=self.root/'admin';self.front.mkdir()
        (self.front/'package.json').write_text('{"dependencies":{"react":"1"}}')
        (self.front/'node_modules/@playwright/test').mkdir(parents=True)
        (self.front/'node_modules/@playwright/test/cli.js').write_text('')
        (self.front/'e2e').mkdir();(self.front/'e2e/login.spec.ts').write_text('test("login",()=>{})')
        (self.front/'playwright.config.ts').write_text('export default { webServer: { command: "npm run dev", url: process.env.PLAYWRIGHT_BASE_URL } };')
        self.back=self.root/'backend';self.back.mkdir();(self.back/'gaston-e2e.json').write_text('{}')
        (self.front/'gaston-web-e2e.json').write_text(json.dumps({'backend_project':'backend','frontend':'playwright_webServer'}))
    def test_setup_readiness_uses_private_mcp_not_claude_registration(self):
        import playwright_tools as tools
        package=self.root/tools.MCP_HARNESS/'node_modules/@playwright/mcp'
        package.mkdir(parents=True)
        (package/'package.json').write_text(json.dumps({'bin':{'playwright-mcp':'cli.js'}}),encoding='utf-8')
        entry=package/'cli.js'
        entry.write_text('// private executable fixture',encoding='utf-8')
        with patch.object(tools,'node_major',return_value=22), \
             patch.object(tools.shutil,'which',side_effect=lambda name: 'node' if name in ('node','npm','npx') else None), \
             patch.object(tools,'package_installed',return_value=True), \
             patch.object(tools,'chromium_installed',return_value=True), \
             patch.object(tools.subprocess,'run',side_effect=AssertionError('no provider registration probe')):
            state=tools.setup_readiness(self.root)
            self.assertTrue(all(state.values()),state)
            self.assertTrue(tools.environment_ready(self.root,('claude',)))
            entry.unlink()
            state=tools.setup_readiness(self.root)
            self.assertEqual([name for name,ready in state.items() if not ready],['Private Lead Playwright MCP'])
            self.assertFalse(tools.environment_ready(self.root,('claude',)))

    def test_scoped_docker_gateway_is_forwarded_only_when_requested(self):
        with patch.dict(os.environ, {'DOCKER_HOST':'unix:///var/run/docker.sock',
                                     'DOCKER_CONTEXT':'host-context'}, clear=False):
            ordinary=web._environment()
            self.assertNotIn('DOCKER_HOST',ordinary)
            self.assertNotIn('DOCKER_CONTEXT',ordinary)
            scoped=web._environment(allow_docker=True)
            self.assertEqual(scoped['DOCKER_HOST'],'tcp://127.0.0.2:2375')
            self.assertNotEqual(scoped['DOCKER_HOST'],'unix:///var/run/docker.sock')
            self.assertNotIn('DOCKER_CONTEXT',scoped)

    def test_run_browser_forwards_only_the_scoped_docker_gateway(self):
        calls=[]
        def execute(argv, **kwargs):
            calls.append((argv,kwargs))
            return {'exit_code':0}
        def launcher(root, project, *, browser_check):
            return {'status':browser_check('http://127.0.0.1:18080')['status'],
                    'process_cleanup':'complete'}
        with patch.dict(os.environ, {'DOCKER_HOST':'unix:///var/run/docker.sock'}, clear=False), \
             patch.object(web.shutil,'which',return_value='node'), \
             patch.object(managed_backend,'run',side_effect=launcher):
            result=web.run_browser(self.root,'admin',execute=execute,allow_docker=True)
        self.assertEqual(result['status'],'pass',result)
        self.assertEqual(calls[0][1]['env']['DOCKER_HOST'],'tcp://127.0.0.2:2375')

    def test_verification_tool_schemas_expose_timeout_and_scoped_docker(self):
        tools={tool['name']:tool for tool in vm.TOOLS}
        for name in ('run_project_web_tests','run_task_acceptance_check','run_backend_tests'):
            with self.subTest(tool=name):
                schema=tools[name]['inputSchema']
                self.assertIn('timeout_seconds',schema['properties'])
                self.assertEqual(schema['properties']['timeout_seconds']['maximum'],
                                 1200 if name=='run_backend_tests' else 3600)
                self.assertIn('default 600',tools[name]['description'])
                self.assertIn('allow_docker',schema['properties'])

    def test_long_browser_budget_reaches_executor_and_is_bounded(self):
        calls=[]
        def execute(argv, **kwargs):
            calls.append(kwargs)
            return {'exit_code':0}
        def launcher(root, project, *, browser_check):
            return browser_check('http://127.0.0.1:18080')
        with patch.object(web.shutil,'which',return_value='node'):
            for budget in (600,1200,2400,3600):
                result=web.run_browser(self.root,'admin',execute=execute,managed_run=launcher,timeout_seconds=budget)
                self.assertEqual(result['status'],'pass',result)
                self.assertEqual(calls[-1]['timeout'],budget)
            for budget in (0,3601,True):
                result=web.run_browser(self.root,'admin',execute=execute,managed_run=launcher,timeout_seconds=budget)
                self.assertEqual(result['status'],'blocked',result)
        self.assertEqual(len(calls),4)

    def test_public_browser_budget_reaches_isolated_worker(self):
        with patch.object(vm,'ROOT',self.root), patch('network_isolation.run_worker',return_value={'status':'pass'}) as worker:
            result=vm.run_project_web_tests('admin',timeout_seconds=3600)
            self.assertEqual(result['status'],'pass',result)
            self.assertEqual(worker.call_args.kwargs['options']['timeout_seconds'],3600)
            self.assertEqual(worker.call_args.kwargs['timeout'],3900)
            result=vm.run_project_web_tests('admin',timeout_seconds=3601)
            self.assertEqual(result['status'],'blocked',result)
            worker.assert_called_once()

    def test_reviewed_invocation_contract_reaches_public_worker_without_file_write(self):
        contract={'files':[{'source':'config.conf','target':'/etc/nginx/nginx.conf'}],
                  'hosted_compatibility':{'image':'cached','web_port':4173}}
        with patch.object(vm,'ROOT',self.root), patch.object(vm,'_grant_docker',return_value=None), \
             patch('network_isolation.run_worker',return_value={'status':'pass'}) as worker:
            denied=vm.run_project_web_tests('admin',docker_fixture_contract=contract)
            self.assertEqual(denied['status'],'blocked')
            worker.assert_not_called()
            result=vm.run_project_web_tests('admin',allow_docker=True,docker_fixture_contract=contract)
            self.assertEqual(result['status'],'pass')
            self.assertEqual(worker.call_args.kwargs['options']['docker_fixture_contract'],contract)
            self.assertTrue(worker.call_args.kwargs['allow_docker'])
        self.assertFalse((self.front/'gaston-docker-fixtures.json').exists())

    def test_separate_frontend_and_api_urls(self):
        calls=[]
        def execute(argv,**kwargs):
            calls.append((argv,kwargs))
            return {'exit_code':0}
        def launcher(root,project,*,browser_check):
            self.assertEqual(project,'backend')
            return {'status':browser_check('http://127.0.0.1:18080')['status'],'process_cleanup':'complete'}
        with patch.object(web.shutil,'which',return_value='node'),patch.object(managed_backend,'run',side_effect=launcher):
            result=web.run_browser(self.root,'admin',execute=execute)
        self.assertEqual(result['lifecycle'],'managed_backend_and_playwright_webServer')
        env=calls[0][1]['env']
        self.assertEqual(env['AGENTIC_TEST_API_BASE_URL'],'http://127.0.0.1:18080')
        self.assertEqual(env['PLAYWRIGHT_BASE_URL'],'http://127.0.0.1:'+env['GASTON_WEB_PORT'])
        self.assertEqual(env['GASTON_API_BASE_URL'],env['AGENTIC_TEST_API_BASE_URL'])
    def test_missing_frontend_contract_blocks_before_launch(self):
        (self.front/'playwright.config.ts').write_text('export default {}')
        with patch.object(web.shutil,'which',return_value='node'),patch.object(managed_backend,'run') as launch:
            result=web.run_browser(self.root,'admin',execute=lambda *a,**k:{'exit_code':0})
        self.assertEqual(result['status'],'blocked')
        launch.assert_not_called()
