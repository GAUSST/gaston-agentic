"""Product-aware discovery and fresh Serena setup, without requiring real providers."""
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import stack_inventory
import setup_wizard
import workspace_checks
import serena_tools
import native_test_runner

class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.env=patch.dict(os.environ,{'GASTON_ENGINE_MODE':'central'})
        self.env.start();self.addCleanup(self.env.stop)
        self.put('.gaston/project.json',json.dumps({'schema':1,'kind':'gaston-project','engine':'gaston-agentic-cli','created_with':'2.7.0'}))

    def put(self,path,contents):
        p=self.root/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(contents,encoding='utf-8');return p

    def test_empty_and_mixed_product_discovery(self):
        self.assertEqual(stack_inventory.discover(self.root),[])
        self.put('mobile/package.json',json.dumps({'dependencies':{'react':'*','react-native':'*'}}))
        self.put('mobile/android/build.gradle','')
        self.put('mobile/android/app/build.gradle','')
        self.put('expo/package.json',json.dumps({'dependencies':{'expo':'*','react-native':'*','react-dom':'*'}}))
        self.put('expo/android/build.gradle','')
        self.put('website/index.html','<!doctype html><title>Example</title>')
        self.put('frontend/package.json',json.dumps({'dependencies':{'vue':'*'}}))
        self.put('api/package.json',json.dumps({'dependencies':{'express':'*'},'scripts':{'test:e2e':'node test.js'}}))
        self.put('django/manage.py','')
        self.put('python/pyproject.toml','[project]\ndependencies=["fastapi"]')
        self.put('php/composer.json','{"require":{"laravel/framework":"*"}}')
        self.put('java/pom.xml','<project/>')
        self.put('flutter/pubspec.yaml','dependencies:\n  flutter:\n    sdk: flutter\n')
        self.put('flutter/android/build.gradle','')
        self.put('api/node_modules/irrelevant/package.json','{"dependencies":{"react-dom":"*"}}')
        inventory={r['path']:r['technologies'] for r in stack_inventory.discover(self.root)}
        self.assertEqual(inventory['mobile'],['React Native'])
        self.assertEqual(inventory['api'],['Node.js backend'])
        self.assertEqual(inventory['django'],['Django'])
        self.assertEqual(inventory['python'],['FastAPI'])
        self.assertEqual(inventory['php'],['Laravel'])
        self.assertEqual(inventory['website'],['Static website'])
        self.assertEqual(inventory['expo'],['Expo','Web frontend / full stack'])
        self.assertEqual(set(setup_wizard.discover_stacks(self.root)['java']),{'java'})
        self.assertEqual(set(workspace_checks.web_projects(self.root)),{'expo','frontend','website'})
        cfg,_=workspace_checks.refresh(self.root,{'checks':[]})
        self.assertEqual(cfg['project']['stack_inventory'],stack_inventory.discover(self.root))
        self.assertFalse(any('mobile/android' in str(c) or c['cwd']=='api' for c in cfg['checks']))
        self.assertTrue(any(c['cwd']=='java' for c in cfg['checks']))
        self.assertTrue(any(c['cwd']=='flutter' for c in cfg['checks']))

    def test_serena_setup_is_required_without_auto_install_or_runtime_block(self):
        ask=Mock(return_value=False)
        with patch.object(serena_tools,'executable',return_value=None),patch.object(serena_tools,'supported',return_value=False),patch.object(serena_tools,'setup') as setup:
            self.assertFalse(serena_tools.setup_readiness(self.root,interactive=False,ask=ask))
            ask.assert_not_called()
            self.assertFalse(serena_tools.setup_readiness(self.root,interactive=True,ask=ask))
            self.assertTrue(ask.call_args.kwargs['default'])
            setup.assert_not_called()
            ask.return_value=True;setup.return_value=False
            self.assertFalse(serena_tools.setup_readiness(self.root,interactive=True,ask=ask))
            setup.assert_called_with(self.root,approved=True)
            setup.return_value=True
            self.assertTrue(serena_tools.setup_readiness(self.root,interactive=True,ask=ask))
        with patch.object(serena_tools,'supported',return_value=True),patch.object(serena_tools,'setup') as setup:
            ask.reset_mock()
            self.assertTrue(serena_tools.setup_readiness(self.root,interactive=True,ask=ask))
            ask.assert_not_called(); setup.assert_not_called()

    def test_serena_private_uv_bootstrap(self):
        scripts='Scripts' if os.name=='nt' else 'bin'
        python='python.exe' if os.name=='nt' else 'python'
        uv='uv.exe' if os.name=='nt' else 'uv'
        calls=[]
        def run(argv,**kwargs):
            calls.append((argv,kwargs))
            if argv[1:3]==['-m','venv']:
                self.put('.gaston/local/serena-bootstrap/'+scripts+'/'+python,'')
            if 'uv' in argv and 'pip' in argv and '--only-binary=:all:' in argv:
                self.put('.gaston/local/serena-bootstrap/'+scripts+'/'+uv,'')
            if 'venv' in argv and '--python' in argv:
                self.put('.gaston/local/serena-venv/'+scripts+'/'+python,'')
            return subprocess.CompletedProcess(argv,0)
        with patch.object(serena_tools.shutil,'which',return_value=None),patch.object(serena_tools,'executable',side_effect=[None,'compatible']),patch.object(serena_tools,'supported',side_effect=[False,True]),patch.object(serena_tools.subprocess,'run',side_effect=run):
            self.assertFalse(serena_tools.setup(self.root))
        with patch.object(serena_tools.shutil,'which',return_value=None),patch.object(serena_tools,'executable',side_effect=[None,'compatible']),patch.object(serena_tools,'supported',side_effect=[False,True]),patch.object(serena_tools.subprocess,'run',side_effect=run):
            self.assertTrue(serena_tools.setup(self.root,approved=True))
        self.assertEqual(len(calls),4)
        self.assertTrue(all(str(self.root/'.gaston/local/serena-python')==kw['env']['UV_PYTHON_INSTALL_DIR'] for _,kw in calls))

    @unittest.skipUnless(shutil.which('node'),'Node not installed')
    def test_actual_node_native_junit(self):
        self.put('node/example.test.cjs',"""const test=require('node:test'); const assert=require('node:assert/strict');
test('actual arithmetic',()=>assert.equal(2+3,5));""")
        argv=[shutil.which('node'),'--test','--test-reporter=junit','--test-reporter-destination=result.xml','example.test.cjs']
        report=native_test_runner.run(self.root,'node',argv,['result.xml'],timeout_seconds=30)
        self.assertEqual(report['status'],'pass',report)
        self.assertEqual(report['tests'],1)
        self.put('node/example.test.cjs',"""const test=require('node:test'); const assert=require('node:assert/strict');
test('actual failure',()=>assert.equal(2+3,6));""")
        report=native_test_runner.run(self.root,'node',argv,['result.xml'],timeout_seconds=30)
        self.assertEqual(report['status'],'fail',report)

    @unittest.skipUnless(shutil.which('php'),'PHP not installed')
    def test_actual_php_native_junit(self):
        self.put('php/booking.php',"""<?php
function book(array $taken, string $slot): int {
    return in_array($slot, $taken, true) ? 409 : 201;
}
""")
        self.put('php/check.php',"""<?php
require 'booking.php';
$cases = ['available' => book([], '09:00') === 201,
          'duplicate' => book(['09:00'], '09:00') === 409];
$xml = '<testsuite name="booking">';
$ok = true;
foreach ($cases as $name => $pass) {
    $xml .= '<testcase name="'.$name.'">'.($pass ? '' : '<failure/>').'</testcase>';
    $ok = $ok && $pass;
}
file_put_contents('result.xml', $xml.'</testsuite>');
exit($ok ? 0 : 1);
""")
        argv=[shutil.which('php'),'check.php']
        report=native_test_runner.run(self.root,'php',argv,['result.xml'],timeout_seconds=30)
        self.assertEqual(report['status'],'pass',report)
        self.assertEqual(report['tests'],2)
        self.put('php/booking.php','<?php function book(array $taken, string $slot): int {return 201;}')
        report=native_test_runner.run(self.root,'php',argv,['result.xml'],timeout_seconds=30)
        self.assertEqual(report['status'],'fail',report)

    @unittest.skipUnless(importlib.util.find_spec('django') and importlib.util.find_spec('pytest'),
                         'Django/pytest not installed')
    def test_actual_django_native_junit(self):
        self.put('django/test_routes.py',"""from django.conf import settings
settings.configure(SECRET_KEY='test-only',ROOT_URLCONF=__name__,ALLOWED_HOSTS=['testserver'],MIDDLEWARE=[])
import django
django.setup()
from django.urls import path
from django.http import JsonResponse
from django.test import Client
def status(request): return JsonResponse({'status':'ready'})
urlpatterns=[path('health/',status)]
def test_actual_django_route():
    response=Client().get('/health/')
    assert response.status_code==200
    assert response.json()=={'status':'ready'}
""")
        argv=[sys.executable,'-m','pytest','-q','--junitxml=result.xml','test_routes.py']
        report=native_test_runner.run(self.root,'django',argv,['result.xml'],timeout_seconds=60)
        self.assertEqual(report['status'],'pass',report)
        self.assertEqual(report['tests'],1)


if __name__=='__main__':
    unittest.main()
