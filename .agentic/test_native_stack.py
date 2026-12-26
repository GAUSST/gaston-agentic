"""Native acceptance routing, setup safety, and independent evidence."""
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import acceptance_audit
import native_stack
import verification_brief
import mobile_acceptance
import setup_wizard

class NativeStackTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.put('api/package.json',{'dependencies':{'express':'*'}})
        self.put('mobile/package.json',{'dependencies':{'react-native':'*'}})
        self.put('django/manage.py','')
        self.put('php/composer.json',{'require':{'laravel/framework':'*'}})
        self.unit={'argv':['npm','run','test:unit'],'reports':['unit.xml'],'timeout_seconds':60}
        self.integration={'argv':['npm','run','test:integration'],'reports':['integration.xml'],'timeout_seconds':120}
    def put(self,path,data):
        p=self.root/path;p.parent.mkdir(parents=True,exist_ok=True)
        p.write_text(json.dumps(data) if isinstance(data,dict) else data,encoding='utf-8')
        return p
    def contract(self,project,**checks):
        self.put(project+'/gaston-native-tests.json',{'version':1,'checks':checks})
    def plan(self,paths,**task):
        return verification_brief.produce(self.root,task,{'changed_files':paths},{'checks':[]})
    def test_independent_native_server_gates(self):
        for project in ('api','django','php'):
            self.contract(project,native_unit=self.unit,native_integration=self.integration)
        plan=self.plan(['api/src/routes.js','django/views.py','php/app/Controller.php'],checkpoint_acceptance=True)
        self.assertEqual(plan['missing_gates'],[],plan)
        self.assertEqual({(c['cwd'],c['name'].split('__')[0]) for c in plan['selected_checks']},
                         {(p,k) for p in ('api','django','php') for k in ('native_unit','native_integration')})
        calls=acceptance_audit.pending_calls('test',plan,acceptance_audit.summarize(plan,[]))
        self.assertEqual(len(calls),6)
        self.assertTrue(all(c['tool']=='run_native_project_tests' and c['arguments']['full_suite'] for c in calls))
    def test_missing_and_invalid_contracts_are_gaps(self):
        self.contract('api',native_unit=self.unit)
        plan=self.plan(['api/routes.js'],checkpoint_acceptance=True)
        self.assertTrue(any('native_integration' in k for k in plan['missing_gates']),plan)
        self.contract('api',native_unit={**self.unit,'reports':['../outside.xml']})
        self.assertEqual(native_stack.gates(self.root,'api'),{})
    def test_react_native_device_separate_from_unit(self):
        self.contract('mobile',native_unit=self.unit)
        plan=self.plan(['mobile/App.tsx'],require_device_e2e=True)
        self.assertFalse(any('flutter' in c['name'] or 'web_' in c['name'] for c in plan['selected_checks']),plan)
        self.assertTrue(any('mobile_e2e' in k for k in plan['missing_gates']))
        self.put('mobile/gaston-android-e2e.json',{'version':1,'build_argv':['npm','run','android:test:apk'],'apk':'android/app/build/app.apk'})
        plan=self.plan(['mobile/App.tsx'],require_device_e2e=True)
        self.assertEqual(plan['missing_gates'],[],plan)
        self.assertEqual({c['name'].split('__')[0] for c in plan['selected_checks']},{'native_unit','mobile_e2e'})
        self.assertEqual(mobile_acceptance.android_contract(self.root/'mobile')[1],'android/app/build/app.apk')
    def test_receipt_must_match_project_and_suite(self):
        self.contract('api',native_unit=self.unit,native_integration=self.integration)
        plan=self.plan(['api/routes.js'],checkpoint_acceptance=True)
        def evidence(kind,contract):
            return {'gate':kind,'result':'pass','parameters':{'project':'api','native_command':contract['argv'],'native_reports':contract['reports'],'native_timeout':contract['timeout_seconds']},'evidence':{'native_tests':True,'network_enforced':True,'tests':2,'skipped':0,'failures':0}}
        unit=evidence('native_unit',self.unit)
        integration=evidence('native_integration',self.integration)
        self.assertEqual(acceptance_audit.summarize(plan,[unit])['status'],'incomplete')
        self.assertEqual(acceptance_audit.summarize(plan,[unit,integration])['status'],'pass')
        integration['evidence']['failures']=1
        self.assertEqual(acceptance_audit.summarize(plan,[unit,integration])['status'],'incomplete')
        integration['evidence']['failures']=0
        integration['parameters']['native_reports']=['old.xml']
        self.assertEqual(acceptance_audit.summarize(plan,[unit,integration])['status'],'incomplete')
    def test_setup_uses_lockfiles_and_does_not_install_without_approval(self):
        self.put('api/package-lock.json',{})
        with patch.object(native_stack.shutil,'which',return_value='/bin/tool'):
            self.assertEqual(native_stack.dependency_plan(self.root/'api',{'Node.js backend'}),[['npm','ci']])
            with patch('native_stack.subprocess.run') as run:
                self.assertEqual(native_stack.missing_commands(self.root),[('api',[['npm','ci']])])
                run.assert_not_called()  # The plan shows the commands; only accepting it runs them.
        self.put('api/pnpm-lock.yaml','')
        self.assertIsNone(native_stack.package_manager(self.root/'api'))
    def test_native_database_prerequisites_do_not_require_java(self):
        with patch.object(setup_wizard,'ok_bin',return_value=True),patch.object(setup_wizard.host_setup,'mysql_ready',return_value=True),patch.object(setup_wizard.host_setup,'daemon_id',return_value='local'):
            report=setup_wizard.backend_test_readiness(self.root,None,database='mysql',native_backend=True)
        self.assertNotIn('Java >= 17',report)
        self.assertTrue(any('MySQL' in key for key in report))
