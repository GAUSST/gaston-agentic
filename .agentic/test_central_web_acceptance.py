"""Offline project-scope and browser lifecycle regressions."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import verification_brief as brief
import web_acceptance as web
import managed_backend


class WebAcceptanceTests(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root=Path(td.name).resolve()
        self.admin=self.make_web('kapitale-admin',browser=False)
        self.legacy=self.make_web('kapitale-backend/web-e2e',browser=True)
        self.calls=[]

    def make_web(self, rel, browser):
        folder=self.root/rel
        folder.mkdir(parents=True)
        (folder/'package.json').write_text(json.dumps({'dependencies':{'react':'1'},'scripts':{'typecheck':'tsc --noEmit','lint':'eslint .','build':'vite build','test':'vitest run'}}))
        (folder/'node_modules/@playwright/test').mkdir(parents=True)
        (folder/'node_modules/@playwright/test/cli.js').write_text('')
        if browser:
            (folder/'playwright.config.ts').write_text('export default { use: { baseURL: process.env.PLAYWRIGHT_BASE_URL } };')
            (folder/'e2e').mkdir()
            (folder/'e2e/smoke.spec.ts').write_text('test("example", async()=>{});')
        return folder

    def execute(self, argv, **kwargs):
        self.calls.append((argv,kwargs))
        return {'exit_code':0,'stdout':'28 tests passed','stderr':''}

    def test_http_slice_requires_local_project_checks_not_legacy_browser(self):
        result=brief.produce(self.root,{'goal':'Typed HTTP layer','work_plan_id':'plan-1'},
                             {'changed_files':['kapitale-admin/src/api/http.ts']},{})
        gates={(x['name'].split('__')[0],x['cwd']) for x in result['selected_checks']}
        self.assertIn(('web_verify','kapitale-admin'),gates)
        self.assertNotIn(('web_e2e','kapitale-backend/web-e2e'),gates)
        self.assertFalse(result['missing_gates'],result)

    def test_integrated_checkpoint_requires_affected_browser_suite(self):
        result=brief.produce(self.root,{'goal':'Checkpoint','work_plan_id':'plan-1','checkpoint_acceptance':True},
                             {'changed_files':['kapitale-admin/src/api/http.ts']},{})
        self.assertIn('web_e2e:kapitale-admin',result['missing_gates'])
        self.assertFalse(any(x['cwd']=='kapitale-backend/web-e2e' for x in result['selected_checks']))

    def test_local_checks_execute_real_scripts(self):
        with patch.object(web.shutil,'which',return_value='npm'):
            result=web.run_local(self.root,'kapitale-admin',execute=self.execute)
        self.assertEqual(result['status'],'pass',result)
        self.assertEqual(set(result['checks']),{'typecheck','lint','build','test'})
        self.assertTrue(all(k['cwd']==self.admin for _,k in self.calls))

    def test_reviewed_local_checks_run_only_selected_scripts(self):
        import acceptance_audit as audit
        task={'goal':'Button cursor','work_plan_id':'plan-1'}
        build={'changed_files':['kapitale-admin/src/Button.tsx']}
        initial=brief.produce(self.root,task,build,{})
        gate=next(c['name'] for c in initial['selected_checks'] if c['name'].startswith('web_verify'))
        scope={gate:{'project':'kapitale-admin','reason':'Inspected cursor-only change; typecheck and lint are the relevant local checks.',
                     'selections':[{'local_check':'typecheck'},{'local_check':'lint'}]}}
        plan=brief.produce(self.root,task,build,{},focused_checks=scope)
        self.assertEqual(plan['focused_checks'],scope,plan)
        with patch.object(web.shutil,'which',return_value='npm'):
            result=web.run_local(self.root,'kapitale-admin',execute=self.execute,local_check='lint')
            self.assertEqual(set(result['checks']),{'lint'})
            self.assertEqual(len(self.calls),1)
            self.assertEqual(web.run_local(self.root,'kapitale-admin',execute=self.execute,local_check='unknown')['status'],'blocked')
        row=lambda name:{'gate':'web_verify','result':'pass','parameters':{'project':'kapitale-admin','local_check':name}}
        self.assertEqual(audit.summarize(plan,[row('lint')])['status'],'incomplete')
        self.assertEqual(audit.summarize(plan,[row('lint'),row('typecheck')])['status'],'pass')
        self.assertEqual(audit.summarize(initial,[row('lint'),row('typecheck')])['status'],'incomplete')
        explicit=brief.produce(self.root,{**task,'required_checks':[gate]},build,{},focused_checks=scope)
        self.assertFalse(explicit['focused_checks'])

    def test_local_failure_never_passes(self):
        with patch.object(web.shutil,'which',return_value='npm'):
            result=web.run_local(self.root,'kapitale-admin',execute=lambda *a,**k:{'exit_code':1})
        self.assertEqual(result['status'],'fail')

    def test_title_filter_uses_grep_not_file_argument(self):
        (self.legacy/'playwright.config.ts').write_text('export default { webServer: {command: "npm start"} };')
        with patch.object(web.shutil,'which',return_value='node'):
            result=web.run_browser(self.root,'kapitale-backend/web-e2e',execute=self.execute,
                                   test_filter='title:reset password')
            self.assertEqual(result['status'],'pass',result)
            self.assertIn('--grep=reset password',self.calls[-1][0])
            self.assertNotIn('title:reset password',self.calls[-1][0])
            result=web.run_browser(self.root,'kapitale-backend/web-e2e',execute=self.execute,
                                   test_filter='title: ')
            self.assertEqual(result['status'],'blocked')
            self.assertEqual(len(self.calls),1)
            result=web.run_browser(self.root,'kapitale-backend/web-e2e',execute=self.execute,
                                   test_filter='smoke.spec.ts')
            self.assertEqual(result['status'],'pass',result)
            self.assertIn('smoke.spec.ts',self.calls[-1][0])

    def test_native_webserver_needs_no_export(self):
        (self.legacy/'playwright.config.ts').write_text('export default { webServer: { command: "npm run dev", url: "http://127.0.0.1:4173" } };')
        with patch.object(web.shutil,'which',return_value='node'):
            result=web.run_browser(self.root,'kapitale-backend/web-e2e',execute=self.execute)
        self.assertEqual(result['status'],'pass',result)
        self.assertEqual(result['lifecycle'],'playwright_webServer')
        self.assertNotIn('PLAYWRIGHT_BASE_URL',self.calls[0][1]['env'])

    def test_quoted_webserver_property_uses_native_lifecycle(self):
        for key in ('"webServer"', "'webServer'"):
            with self.subTest(key=key):
                self.calls.clear()
                (self.legacy/'playwright.config.ts').write_text(
                    'export default { '+key+': { command: "npm run dev", url: "http://127.0.0.1:4173" } };')
                with patch.object(web.shutil,'which',return_value='node'):
                    result=web.run_browser(self.root,'kapitale-backend/web-e2e',execute=self.execute)
                self.assertEqual(result['status'],'pass',result)
                self.assertEqual(result['lifecycle'],'playwright_webServer')
                self.assertEqual(len(self.calls),1)

    def test_nested_backend_launch_supplies_fresh_url_only_to_child(self):
        backend=self.legacy.parent
        (backend/'pom.xml').write_text('<project/>')
        (backend/'gaston-e2e.json').write_text('{}')
        def launch(root,relative_path,*,browser_check):
            self.assertEqual(relative_path,'kapitale-backend')
            result=browser_check('http://127.0.0.1:49152')
            return {'status':result['status'],'managed_application':True,'process_cleanup':'complete'}
        with patch.object(web.shutil,'which',return_value='node'), patch.object(managed_backend,'run',side_effect=launch):
            result=web.run_browser(self.root,'kapitale-backend/web-e2e',execute=self.execute)
        self.assertEqual(result['status'],'pass',result)
        self.assertEqual(self.calls[0][1]['env']['PLAYWRIGHT_BASE_URL'],'http://127.0.0.1:49152')
        self.assertEqual(result['process_cleanup'],'complete')

    def test_no_contract_does_not_guess_unrelated_app(self):
        with patch.object(web.shutil,'which',return_value='node'):
            result=web.run_browser(self.root,'kapitale-backend/web-e2e',execute=self.execute)
        self.assertEqual(result['status'],'blocked')
        self.assertFalse(self.calls)


class ManagedStartupEvidenceTests(unittest.TestCase):
    def test_api_and_browser_share_bounded_startup_budget(self):
        import inspect
        self.assertEqual(managed_backend.DEFAULT_STARTUP_TIMEOUT,240)
        for launch in (managed_backend.run, managed_backend._run):
            self.assertEqual(inspect.signature(launch).parameters['startup_timeout'].default,240)
        self.assertLessEqual(managed_backend.DEFAULT_STARTUP_TIMEOUT+60,300)

    def run_probes(self, responses, *, exit_code=None, budget=1):
        import subprocess
        from types import SimpleNamespace
        now=[0.0]
        def sleep(seconds):
            now[0]+=seconds
        proc=SimpleNamespace(poll=lambda:exit_code)
        def probe(*args,**kwargs):
            value=responses.pop(0)
            if isinstance(value,Exception):
                raise value
            return SimpleNamespace(returncode=value[0],stdout=value[1])
        with patch.object(managed_backend.time,'monotonic',side_effect=lambda:now[0]), \
             patch.object(managed_backend.time,'sleep',side_effect=sleep), \
             patch.object(managed_backend.subprocess,'run',side_effect=probe) as run:
            result=managed_backend._wait_for_readiness(proc,None,curl='curl',
                base='http://127.0.0.1:54321',ready_path='/health',ready_status=200,
                env={},startup_timeout=budget)
        return result,run.call_count

    def test_pre_cleanup_launcher_exit_is_distinct_from_timeout(self):
        result,calls=self.run_probes([],exit_code=7)
        self.assertEqual(result['startup_outcome'],'STARTUP_LAUNCHER_EXITED')
        self.assertEqual(result['startup_exit_code'],7)
        self.assertEqual(calls,0)

    def test_readiness_deadline_preserves_last_http_status(self):
        result,calls=self.run_probes([(0,'503'),(0,'503')])
        self.assertEqual(result['startup_outcome'],'STARTUP_DEADLINE_EXCEEDED')
        self.assertEqual(result['startup_elapsed_seconds'],1)
        self.assertEqual(result['readiness_last_http_status'],503)
        self.assertEqual(result['readiness_probe_count'],2)
        self.assertIsNone(result['startup_exit_code'])
        self.assertEqual(calls,2)

    def test_transient_probe_timeout_does_not_abort_live_launcher(self):
        import subprocess
        result,calls=self.run_probes([subprocess.TimeoutExpired('curl',.1),(0,'200')])
        self.assertEqual(result['startup_outcome'],'READY')
        self.assertEqual(result['readiness_probe_timeouts'],1)
        self.assertEqual(result['readiness_probe_count'],2)
        self.assertEqual(result['readiness_last_http_status'],200)
        self.assertEqual(calls,2)


if __name__=='__main__':
    unittest.main()
