"""Capacity planning and safe managed local load testing contracts."""
import copy
import hashlib
import io
import tarfile
import zipfile
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

import performance_engineering as perf


class PerformanceTests(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name).resolve()
        self.mode=patch.dict(os.environ,{'GASTON_ENGINE_MODE':'central'})
        self.mode.start();self.addCleanup(self.mode.stop)
        state=self.root/'.gaston';state.mkdir()
        (state/'project.json').write_text(json.dumps({'schema':1,'kind':'gaston-project',
            'engine':'gaston-agentic-cli','created_with':'2.6.0'}))
        self.config={'preferences':{'provider_mode':'both','database_engine':'mysql',
                                    'builder':'codex','reviewer':'claude'},'models':{'codex_builder':'custom'}}
        (state/'config.json').write_text(json.dumps(self.config))
        self.valid=dict(target='http://127.0.0.1:8080',routes=[{'path':'/health'}],
            stages=[{'rps':10,'seconds':5}],max_vus=10,p95_ms=200,p99_ms=500,
            error_percent=1,isolated_target_confirmed=True,request_budget=50)

    def plan(self, **changes):
        return perf.validate_plan(**{**self.valid,**changes})

    def summary(self, plan):
        def metric(**values):return {'values':values}
        raw={'metrics':{'http_reqs':metric(count=50,rate=10),
                        'http_req_duration':metric(med=30,**{'p(95)':100,'p(99)':150}),
                        'http_req_failed':metric(rate=0),'dropped_iterations':metric(count=0),
                        'vus_max':metric(max=10)}}
        for i in range(len(plan['routes'])):
            tag='{route:r'+str(i)+'}'
            for key in ('http_reqs','http_req_duration','http_req_failed'):
                raw['metrics'][key+tag]=copy.deepcopy(raw['metrics'][key])
        for name,expected in perf._thresholds(plan).items():
            raw['metrics'][name]['thresholds']={x:{'ok':True} for x in expected}
        return raw

    def test_workload_model(self):
        result=perf.estimate_workload(100000, .6, 25)
        self.assertEqual(result['estimated_peak_rps'],1000)
        self.assertEqual(result['target_benchmark_rps'],1250)
        self.assertIn('Not a measured capacity',result['note'])
        for value in (float('nan'),float('inf'),-1,True):
            with self.assertRaises(ValueError):perf.estimate_workload(100,value,25)

    def test_safe_local_target_and_explicit_budget(self):
        for target in ('https://example.org','http://localhost:80','http://127.0.0.1:80@evil.com',
                       'http://127.0.0.1:80/extra','http://127.0.0.1:70000','http://127.1:80'):
            with self.subTest(target=target),self.assertRaises(ValueError):self.plan(target=target)
        for change in ({'isolated_target_confirmed':False},{'request_budget':49},
                       {'stages':[{'rps':10,'seconds':1800},{'rps':20,'seconds':1}]},
                       {'routes':[{'path':'//example.org'}]}, {'routes':[{'path':'/../test'}]},
                       {'routes':[{'path':'/secret?key=123'}]}, {'routes':[{'path':'/send','method':'POST'}]}):
            with self.subTest(change=change),self.assertRaises(ValueError):self.plan(**change)

    def test_script_real_executor_thresholds_and_redirects(self):
        single=perf.script(self.plan())
        self.assertIn('constant-arrival-rate',single)
        self.assertIn('http.expectedStatuses',single)
        self.assertIn('redirects: 0',single)
        self.assertIn('requestBudget',single)
        self.assertIn('dropped_iterations',single)
        multiple=perf.script(self.plan(stages=[{'rps':10,'seconds':5},{'rps':20,'seconds':5}],request_budget=150))
        self.assertIn('ramping-arrival-rate',multiple)

    def test_fail_closed_evidence(self):
        plan=self.plan();raw=self.summary(plan)
        self.assertEqual(perf.summarize(plan,raw,0)['status'],'pass')
        self.assertEqual(perf.summarize(plan,{},0)['status'],'blocked')
        self.assertEqual(perf.summarize(plan,raw,124)['status'],'blocked')
        self.assertEqual(perf.summarize(plan,raw,99)['status'],'fail')
        broken=copy.deepcopy(raw);broken['metrics']['http_reqs']['values']['count']=0
        self.assertEqual(perf.summarize(plan,broken,0)['status'],'blocked')
        broken=copy.deepcopy(raw);broken['metrics']['dropped_iterations']['values']['count']=1
        self.assertEqual(perf.summarize(plan,broken,0)['status'],'fail')
        broken=copy.deepcopy(raw);broken['metrics']['http_req_duration{route:r0}']['values']['p(99)']=999
        self.assertEqual(perf.summarize(plan,broken,0)['status'],'fail')
        broken=copy.deepcopy(raw);broken['metrics']['http_req_duration'].pop('thresholds')
        self.assertEqual(perf.summarize(plan,broken,0)['status'],'fail')

    def test_native_skills_synced_without_download_or_setting_changes(self):
        import ui_quality
        with patch('ui_quality.shutil.which',return_value=None):
            ui_quality.reconcile(self.root,output=lambda *_:None)
        for rel in perf.TARGETS.values():self.assertTrue((self.root/rel).is_file())
        self.assertEqual(json.loads((self.root/'.gaston/config.json').read_text()),self.config)
        custom=self.root/perf.TARGETS['claude'];custom.write_text('developer custom')
        self.assertEqual(perf.reconcile(self.root,output=lambda *_:None)['skills']['claude'],'custom_preserved')
        perf.remove_owned_skills(self.root,output=lambda *_:None)
        self.assertEqual(custom.read_text(),'developer custom')
        self.assertFalse((self.root/perf.TARGETS['codex']).exists())

    def test_database_discovery_and_missing_k6(self):
        with patch('performance_engineering.shutil.which',return_value=None):
            status=perf.environment(self.root)
            self.assertEqual(status['configured_database'],'mysql')
            self.assertIn('sysbench',status['tools'])
            self.assertNotIn('pgbench',status['tools'])
            self.assertEqual(perf.run(self.root,'.',self.plan())['status'],'blocked')
        self.config['preferences']['database_engine']='postgresql'
        (self.root/'.gaston/config.json').write_text(json.dumps(self.config))
        self.assertIn('pgbench',perf.environment(self.root)['tools'])

    def test_optional_private_install_and_corruption(self):
        path=perf._private_k6(self.root)
        buffer=io.BytesIO()
        if os.name=='nt':
            with zipfile.ZipFile(buffer,'w') as z:z.writestr('release/k6.exe',b'fake executable')
            archive_type='windows-amd64.zip'
        else:
            with tarfile.open(fileobj=buffer,mode='w:gz') as t:
                info=tarfile.TarInfo('release/k6');info.size=len(b'fake executable')
                t.addfile(info,io.BytesIO(b'fake executable'))
            archive_type='linux-amd64.tar.gz'
        data=buffer.getvalue()
        asset=(archive_type,hashlib.sha256(data).hexdigest())
        with patch('performance_engineering.shutil.which',return_value=None),patch('performance_engineering._asset',return_value=asset),patch('performance_engineering._download') as download:
            self.assertEqual(perf.prepare_tools(self.root)['status'],'needs_approval')
            download.assert_not_called()
            download.side_effect=lambda url,p:p.write_bytes(b'invalid')
            with self.assertRaisesRegex(ValueError,'SHA-256 mismatch'):perf.prepare_tools(self.root,True,'yes')
            self.assertFalse(path.exists())
            download.side_effect=lambda url,p:p.write_bytes(data)
            self.assertEqual(perf.prepare_tools(self.root,True,'yes')['status'],'ready')
            self.assertEqual(perf.k6_binary(self.root),str(path))
            path.write_bytes(b'tampered')
            self.assertIsNone(perf.k6_binary(self.root))
            self.assertEqual(perf.prepare_tools(self.root,True,'yes')['status'],'blocked')

    def test_compare_only_matching_contexts(self):
        base='1'*32;candidate='2'*32;plan=self.plan()
        context={'build':'build-1','target_environment':'4 CPU constrained sandbox','dataset':'fixture-v1','workload':'read workload'}
        first={**perf.summarize(plan,self.summary(plan),0),'plan':plan,'project':'.',
               'context':context,'generator':{'logical_cpus':4},'k6_version':'k6 v1.3.0'}
        second=copy.deepcopy(first);second['context']['build']='build-2'
        second['metrics']['p95_ms']=125
        for identifier,result in ((base,first),(candidate,second)):
            path=self.root/'.gaston/local/performance-runs'/identifier/'report.json'
            path.parent.mkdir(parents=True);path.write_text(json.dumps(result))
        self.assertEqual(perf.compare(self.root,base,candidate)['changes']['p95_ms']['relative_percent'],25)
        second['context']['dataset']='different';path.write_text(json.dumps(second))
        with self.assertRaisesRegex(ValueError,'not comparable'):perf.compare(self.root,base,candidate)
        with self.assertRaises(ValueError):perf.compare(self.root,'../credentials',candidate)

    def test_permissions_and_runtime_guidance(self):
        import eng, verification_mcp
        self.assertIn('run_performance_benchmark',verification_mcp.CALLS)
        self.assertNotIn('run_performance_benchmark',eng.lead_safe_verification_names())
        self.assertNotIn('run_performance_benchmark',verification_mcp.CODEX_ROUTINE_TOOLS_V1)
        self.assertIn(perf.GUIDANCE,eng.builder_runtime_brief())
        self.assertEqual((eng.builder_runtime_brief()+eng.build_prompt({'goal':'Benchmark'},{})).count(perf.GUIDANCE),1)

    @unittest.skipUnless(os.getenv('GASTON_REAL_K6')=='1','opt-in actual k6 integration')
    def test_real_loopback_k6_success_and_redirect_failure(self):
        self.assertIsNotNone(shutil.which('k6'),'CI must install actual k6')
        observed={'forbidden':0}
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path=='/redirect':
                    self.send_response(302);self.send_header('Location','/forbidden');self.end_headers()
                elif self.path=='/forbidden':
                    observed['forbidden']+=1;self.send_response(200);self.end_headers()
                else:
                    self.send_response(200);self.end_headers()
            def log_message(self,*args):pass
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            opts=dict(target='http://127.0.0.1:'+str(server.server_port),stages=[{'rps':5,'seconds':3}],
                      max_vus=4,request_budget=15,p95_ms=1000,p99_ms=2000)
            result=perf.run(self.root,'.',self.plan(**opts),resource_pids=[os.getpid()])
            self.assertEqual(result['status'],'pass',result)
            self.assertGreater(result['metrics']['requests'],0)
            self.assertEqual(result['metrics']['dropped_iterations'],0)
            self.assertEqual(result['resource_samples'][0]['status'],'sampled')
            failed=perf.run(self.root,'.',self.plan(**opts,routes=[{'path':'/redirect'}]))
            self.assertEqual(failed['status'],'fail',failed)
            self.assertEqual(observed['forbidden'],0)
        finally:
            server.shutdown();server.server_close();thread.join(timeout=5)


if __name__=='__main__':unittest.main()
