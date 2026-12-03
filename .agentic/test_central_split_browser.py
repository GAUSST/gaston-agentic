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

    @unittest.skipUnless(os.environ.get('GASTON_NATIVE_BROWSER_MODULES'),'opt-in real cross-platform Chromium')
    def test_real_native_playwright_existing_config_without_server_or_docker(self):
        import shutil
        modules=Path(os.environ['GASTON_NATIVE_BROWSER_MODULES']).resolve()
        shutil.copytree(modules,self.front/'node_modules',dirs_exist_ok=True)
        (self.front/'gaston-web-e2e.json').unlink()
        (self.front/'playwright.config.ts').write_text('export default { testDir: "./e2e", workers: 1 };')
        (self.front/'e2e/login.spec.ts').write_text(
            "import {test,expect} from '@playwright/test';\n"
            "test('native Chromium', async ({page}) => {\n"
            "  await page.setViewportSize({width:390,height:844});\n"
            "  await page.setContent('<h1>Native Chromium fixture</h1>');\n"
            "  await expect(page.getByRole('heading',{name:'Native Chromium fixture'})).toBeVisible();\n"
            "});\n")
        result=web.run_browser(self.root,'admin',execute=web.execute_owned,native_host=True,timeout_seconds=90)
        self.assertEqual(result['status'],'pass',result)
        self.assertEqual(result['lifecycle'],'project_playwright_config')
        self.assertIn('1 passed',result['evidence']['stdout'])

    def test_native_browser_requires_approval_and_never_falls_back(self):
        with patch.object(vm,'ROOT',self.root),patch.object(vm,'_run_native_browser') as native, \
             patch('network_isolation.run_worker',return_value={'status':'blocked','reason_code':'NETWORK_ISOLATION_UNAVAILABLE'}) as offline:
            self.assertEqual(vm.run_project_web_tests('admin',allow_network=True)['reason_code'],'NETWORK_APPROVAL_REQUIRED')
            result=vm.run_project_web_tests('admin')
            self.assertEqual(result['status'],'blocked')
            self.assertIn('native_execution_option',result)
            offline.assert_called_once()
            native.assert_not_called()

    def test_approved_host_browser_uses_native_process_without_docker(self):
        (self.front/'gaston-web-e2e.json').unlink()
        (self.front/'playwright.config.ts').write_text('export default { use: { baseURL: "http://127.0.0.1:4173" } };')
        (self.front/'node_modules/@playwright/test/cli.js').write_text('print("synthetic native command executed")')
        import sys
        with patch.object(vm,'ROOT',self.root),patch.object(vm,'LOCAL',self.root/'logs'), \
             patch.object(vm,'_grant_network',return_value=None) as grant, \
             patch.object(web.shutil,'which',return_value=sys.executable), \
             patch('network_isolation.run_worker') as isolated, \
             patch.dict(os.environ,{'PLAYWRIGHT_BASE_URL':''}):
            result=vm.run_project_web_tests('admin',allow_network=True,explicit_developer_approval=True,approval_quote='fixture consent')
        self.assertEqual(result['status'],'pass',result)
        self.assertEqual(result['lifecycle'],'project_playwright_config')
        self.assertIn('synthetic native command executed',result['evidence']['stdout'])
        self.assertEqual(result['execution_mode'],'native_host')
        self.assertFalse(result['network_enforced'])
        self.assertFalse(result['docker_allowed'])
        grant.assert_called_once_with('browser_test','admin','fixture consent',goal='native_browser',test_filter=None)
        isolated.assert_not_called()

    def test_approved_native_docker_preserves_project_backend_url(self):
        (self.front/'gaston-web-e2e.json').write_text(json.dumps({'backend_project':'backend','frontend':'playwright_webServer','container_backend':True}))
        calls=[]
        def execute(argv,**kwargs):
            calls.append(kwargs)
            return {'exit_code':0}
        def launch(root,backend,*,browser_check,native_docker):
            self.assertTrue(native_docker)
            return browser_check('http://127.0.0.1:18080')
        def docker_env(env):
            env['DOCKER_HOST']='unix:///example/local.sock'
            return env
        with patch.object(vm,'ROOT',self.root),patch.object(vm,'_grant_network',return_value=None) as grant, \
             patch.object(vm,'execute',side_effect=execute),patch.object(web.shutil,'which',return_value='node'), \
             patch.object(managed_backend,'_run',side_effect=launch), \
             patch.object(managed_backend,'local_docker_environment',side_effect=docker_env), \
             patch('network_isolation.run_worker') as isolated:
            result=vm.run_project_web_tests('admin',allow_network=True,allow_docker=True,
                explicit_developer_approval=True,approval_quote='fixture consent',visible=True)
        self.assertEqual(result['status'],'pass',result)
        self.assertEqual(result['docker_cleanup'],'not_independently_verified')
        self.assertEqual(calls[0]['env']['GASTON_CONTAINER_API_BASE_URL'],'http://127.0.0.1:18080')
        self.assertEqual(calls[0]['env']['DOCKER_HOST'],'unix:///example/local.sock')
        self.assertFalse(result['network_enforced'])
        grant.assert_called_once_with('browser_test','admin','fixture consent',goal='native_browser_docker',test_filter=None)
        isolated.assert_not_called()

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
