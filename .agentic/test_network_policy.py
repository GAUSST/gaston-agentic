"""Offline-by-default regression coverage for managed backend verification."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import backend_runner
import managed_backend
import network_isolation
import verification_mcp as vm


class BackendRunnerOfflinePolicyTests(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory();self.addCleanup(td.cleanup)
        self.root=Path(td.name).resolve()
        self.project=self.root/'backend';self.project.mkdir()
        (self.project/'pom.xml').write_text('<project/>')
        self.calls=[]
        def run(argv,**kwargs):
            self.calls.append((argv,kwargs))
            return subprocess.CompletedProcess(argv,0,stdout='Tests run: 1, Failures: 0, Errors: 0, Skipped: 0',stderr='')
        self.stack=patch.object(backend_runner,'project_state',side_effect=lambda root:Path(root)/'.agentic')
        self.stack.start();self.addCleanup(self.stack.stop)
        self.jdks=patch.object(backend_runner,'installed_jdks',return_value=[])
        self.jdks.start();self.addCleanup(self.jdks.stop)
        import platform_compat
        self.subproc=patch.object(platform_compat,'prepare_subprocess',side_effect=lambda argv,env:(argv,env,{}))
        self.subproc.start();self.addCleanup(self.subproc.stop)
        self.run=patch.object(backend_runner.subprocess,'run',side_effect=run)
        self.run.start();self.addCleanup(self.run.stop)
        self.maven=patch.object(backend_runner.shutil,'which',side_effect=lambda name:'/usr/bin/mvn' if name=='mvn' else None)
        self.maven.start();self.addCleanup(self.maven.stop)
        self.run_env=patch.dict(os.environ,{'HTTP_PROXY':'http://proxy.invalid:8080','HTTPS_PROXY':'http://proxy.invalid:8080','NO_PROXY':'*'})
        self.run_env.start();self.addCleanup(self.run_env.stop)

    def test_backend_runner_defaults_to_offline_and_strips_proxy_environment(self):
        result=backend_runner._run(self.root,'backend')
        self.assertEqual(result['status'],'pass',result)
        argv,kwargs=self.calls[-1]
        self.assertIn('-o',argv)
        self.assertFalse(result['network_allowed'])
        self.assertEqual(result['network_policy'],'offline')
        self.assertEqual(result['network_usage'],'unknown')
        self.assertIsNone(result['network_attempted'])
        self.assertNotIn('HTTP_PROXY',kwargs['env'])
        self.assertNotIn('HTTPS_PROXY',kwargs['env'])
        self.assertNotIn('NO_PROXY',kwargs['env'])

    def test_dependency_activity_is_reported_separately_from_permission(self):
        self.assertEqual(backend_runner.dependency_network_usage('Downloaded from central','',True),'download_observed')
        self.assertEqual(backend_runner.dependency_network_usage('Downloading from central','',True),'request_observed')
        self.assertEqual(backend_runner.dependency_network_usage('Could not transfer artifact: status code: 401','',True),'request_observed')
        self.assertEqual(backend_runner.dependency_network_usage('BUILD SUCCESS','',True),'unknown')
        self.assertEqual(backend_runner.dependency_network_usage('BUILD SUCCESS','',False),'unknown')
        self.assertIsNone(backend_runner.dependency_network_attempted('unknown'))
        self.assertTrue(backend_runner.dependency_network_attempted('request_observed'))
        self.assertFalse(backend_runner.dependency_network_attempted('not_used_by_build_tool'))



class DockerOfflineDiagnosticTests(unittest.TestCase):
    def test_specific_docker_errors_not_misclassified_as_cache_or_general_failure(self):
        import offline_postgres
        self.assertTrue(offline_postgres.docker_blocked('DOCKER_HOST unix:///var/run/docker.sock is not listening: SocketException: Operation not permitted'))
        self.assertFalse(offline_postgres.docker_blocked('Operation not permitted'))
        self.assertFalse(offline_postgres.docker_blocked('Docker integration business assertion failed'))


class WrapperCacheCompatibilityTests(unittest.TestCase):
    def _check(self, relative, *, executable='maven', expected=True, binary=None):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            properties = root/'wrapper.properties'
            version = 'apache-maven-3.10.0' if executable == 'maven' else 'gradle-8.8'
            properties.write_text('distributionUrl=https://example.invalid/'+version+'-bin.zip', encoding='utf-8')
            home = root/'user-home'
            dists = home/'wrapper/dists'
            dists.mkdir(parents=True)
            if relative:
                path = dists/relative/(binary or ('mvn' if executable == 'maven' else 'gradle'))
                path.parent.mkdir(parents=True)
                path.write_text('cached fixture', encoding='utf-8')
            self.assertIs(backend_runner._wrapper_distribution_cached(properties, home, executable), expected)

    def test_only_script_maven_cache_matches_reported_linux_layout(self):
        self._check('apache-maven-3.10.0/dae9a06d/bin')

    def test_traditional_maven_cache_remains_supported(self):
        self._check('apache-maven-3.10.0-bin/hash/apache-maven-3.10.0/bin')
        self._check('apache-maven-3.10.0/bin')

    def test_gradle_nested_cache_remains_supported(self):
        self._check('gradle-8.8-bin/hash/gradle-8.8/bin', executable='gradle')
        self._check('gradle-8.8/dae9a06d/bin', executable='gradle', expected=False)

    def test_wrong_pin_missing_binary_and_unrelated_paths_remain_blocked(self):
        for layout in ('apache-maven-3.9.9/dae9a06d/bin',
                       'apache-maven-3.10.00/dae9a06d/bin',
                       'unrelated/apache-maven-3.10.0/dae9a06d/bin',
                       'apache-maven-3.10.0/not-a-url-hash/bin',
                       'apache-maven-3.10.0/dae9a06d/lib',
                       'apache-maven-3.10.0/lib', None):
            with self.subTest(layout=layout):
                self._check(layout, expected=False)
        self._check('apache-maven-3.10.0/dae9a06d/bin', binary='mvnDebug', expected=False)

    @unittest.skipUnless(os.name == 'nt', 'Windows wrapper command names')
    def test_windows_only_script_cache_accepts_cmd(self):
        self._check('apache-maven-3.10.0/dae9a06d/bin', binary='mvn.cmd')


class ExplicitApprovalTests(unittest.TestCase):
    def test_online_backend_run_requires_verbatim_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch.object(vm,'ROOT',root),patch.object(backend_runner,'discover',return_value=[{'path':'backend'}]),patch.object(backend_runner,'run') as run,patch.object(vm,'_grant_network',return_value=None):
                denied=vm.run_backend_tests('backend',allow_network=True)
                self.assertEqual(denied['status'],'blocked')
                run.assert_not_called()
                run.return_value={'status':'pass','network_usage':'download_observed'}
                approved=vm.run_backend_tests('backend',allow_network=True,explicit_developer_approval=True,
                                              approval_quote='I approve dependency access for this check')
                self.assertEqual(approved['status'],'pass')
                self.assertTrue(approved['network_allowed'])
                self.assertEqual(approved['network_policy'],'approved_online')
                self.assertEqual(approved['network_usage'],'download_observed')
                self.assertFalse(run.call_args.kwargs['offline'])
                self.assertTrue(run.call_args.kwargs['allow_network'])

    def test_real_provider_event_exact_scope_and_atomic_replay(self):
        from session_store import Store
        import token_intelligence as ti
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            transcript=root/'native.jsonl'
            sid='12345678-1234-1234-1234-123456789abc'
            quote=vm._network_approval_prompt('backend_test','backend',goal='test',test_filter='ExampleTest')
            event={'type':'event_msg','timestamp':'2026-11-28T22:00:00Z',
                   'payload':{'type':'user_message','message':quote}}
            transcript.write_text(json.dumps(event)+'\n',encoding='utf-8')
            with patch.object(vm,'ROOT',root),patch.object(vm,'LIVE_SERVER',True),\
                 patch.object(vm,'_authorized_delegate',return_value=True),\
                 patch.object(Store,'get',return_value={'id':sid}),\
                 patch.object(ti,'_native_file',return_value=transcript),\
                 patch.dict(os.environ,{'GASTON_LEAD_PROVIDER':'codex'}):
                self.assertEqual(vm._grant_network('backend_test','other',quote,goal='test',test_filter='ExampleTest')['status'],'blocked')
                self.assertEqual(vm._grant_network('backend_test','backend',quote,goal='verify',test_filter='ExampleTest')['status'],'blocked')
                self.assertEqual(vm._grant_network('backend_test','backend',quote,goal='test',test_filter='OtherTest')['status'],'blocked')
                self.assertIsNone(vm._grant_network('backend_test','backend',quote,goal='test',test_filter='ExampleTest'))
                self.assertEqual(vm._grant_network('backend_test','backend',quote,goal='test',test_filter='ExampleTest')['status'],'blocked')
                event['timestamp']='2026-11-28T22:01:00Z'
                with transcript.open('a',encoding='utf-8') as out:out.write(json.dumps(event)+'\n')
                self.assertIsNone(vm._grant_network('backend_test','backend',quote,goal='test',test_filter='ExampleTest'))

    def test_natural_language_consent_is_bound_to_requested_internet_scope(self):
        from session_store import Store
        import token_intelligence as ti
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);transcript=root/'native.jsonl'
            def append(event):
                with transcript.open('a',encoding='utf-8') as out:out.write(json.dumps(event)+'\n')
            def user(message,n):
                append({'type':'event_msg','timestamp':str(n),'payload':{'type':'user_message','message':message}})
            def assistant(message):
                append({'type':'event_msg','payload':{'type':'agent_message','message':message}})
            user('Prepare dependencies',1)
            check={'operation':'prepare_dependencies','project':'backend','goal':'test-compile'}
            with patch.object(vm,'ROOT',root),patch.object(vm,'LIVE_SERVER',True), \
                 patch.object(vm,'_authorized_delegate',return_value=True), \
                 patch.object(Store,'get',return_value={'id':'12345678-1234-1234-1234-123456789abc'}), \
                 patch.object(ti,'_native_file',return_value=transcript),patch.dict(os.environ,{'GASTON_LEAD_PROVIDER':'codex'}), \
                 patch.object(backend_runner,'discover',return_value=[{'path':'backend'}]):
                prompt=vm.request_network_approval([check])
                self.assertEqual(prompt['status'],'approval_required',prompt)
                self.assertIsNotNone(vm._grant_network('prepare_dependencies','backend','Prepare dependencies',goal='test-compile'))
                assistant(prompt['approval_prompt'])
                quote='I authorize that download and any needed retries.'
                user(quote,2)
                self.assertIsNotNone(vm._grant_network('prepare_dependencies','backend','invented quote',goal='test-compile'))
                self.assertIsNotNone(vm._grant_network('backend_test','backend',quote,goal='test'))
                for _ in range(2):
                    self.assertIsNone(vm._grant_network('prepare_dependencies','backend',quote,goal='test-compile'))
                user('No, stop',3)
                self.assertIsNotNone(vm._grant_network('prepare_dependencies','backend',quote,goal='test-compile'))
                self.assertIsNotNone(vm._grant_network('prepare_dependencies','backend','No, stop',goal='test-compile'))
                user('Ask again',4)
                prompt=vm.request_network_approval([check])
                user('yes',5)
                self.assertIsNotNone(vm._grant_network('prepare_dependencies','backend','yes',goal='test-compile'))

    def test_native_browser_and_command_approval_is_exact_and_not_legacy(self):
        from session_store import Store
        import token_intelligence as ti
        import workspace_checks
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();(root/'app').mkdir();transcript=root/'native.jsonl'
            def append(event):
                with transcript.open('a',encoding='utf-8') as out:out.write(json.dumps(event)+'\n')
            def user(message,n):
                append({'type':'event_msg','timestamp':str(n),'payload':{'type':'user_message','message':message}})
            user('Run the existing project tests',1)
            argv=[sys.executable,'-V'];reports=['report.xml']
            checks=[{'operation':'browser_test','project':'app','goal':'native_browser'},
                    {'operation':'native_tests','project':'app','goal':'native_tests','argv':argv,'reports':reports}]
            with patch.object(vm,'ROOT',root),patch.object(vm,'LIVE_SERVER',True), \
                 patch.object(vm,'_authorized_delegate',return_value=True), \
                 patch.object(Store,'get',return_value={'id':'12345678-1234-1234-1234-123456789abc'}), \
                 patch.object(ti,'_native_file',return_value=transcript),patch.dict(os.environ,{'GASTON_LEAD_PROVIDER':'codex'}), \
                 patch.object(workspace_checks,'web_projects',return_value=['app']):
                requested=vm.request_network_approval(checks)
                self.assertEqual(requested['status'],'approval_required',requested)
                self.assertIn('no Gaston isolation',requested['approval_prompt'])
                self.assertIn('argv=',requested['approval_prompt'])
                append({'type':'event_msg','payload':{'type':'agent_message','message':requested['approval_prompt']}})
                quote='I approve those specific host test runs.'
                user(quote,2)
                self.assertIsNone(vm._grant_network('browser_test','app',quote,goal='native_browser'))
                self.assertIsNotNone(vm._grant_network('browser_test','app',quote,goal='native_browser_docker'))
                self.assertIsNotNone(vm._grant_network('browser_test','app',quote,goal='native_browser',test_filter='other'))
                scope=requested['checks'][1]
                self.assertTrue(vm._consume_network_request(scope,quote))
                self.assertFalse(vm._consume_network_request({**scope,'argv':[sys.executable,'--version']},quote))
                self.assertFalse(vm._consume_network_request({**scope,'reports':['other.xml']},quote))
                user('Stop',3)
                self.assertFalse(vm._consume_network_request(scope,quote))
                self.assertIsNotNone(vm._grant_network('browser_test','app',quote,goal='native_browser'))

    def test_fabricated_quote_does_not_start_online_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch.object(vm,'ROOT',root),patch.object(backend_runner,'discover',return_value=[{'path':'backend'}]),patch.object(backend_runner,'run') as run:
                quote=vm._network_approval_prompt('backend_test','backend',goal='test')
                result=vm.run_backend_tests('backend',allow_network=True,explicit_developer_approval=True,approval_quote=quote)
                self.assertEqual(result['status'],'blocked')
                self.assertEqual(result['approval_prompt'],quote)
                run.assert_not_called()

    def test_task_acceptance_rejects_unapproved_online_run_before_execution(self):
        with patch.object(vm,'_authorized_delegate',return_value=True),patch.object(vm,'_task_folder',return_value=Path('/unused')):
            result=vm.run_task_acceptance_check('task-12345678','backend',allow_network=True)
        self.assertEqual(result['status'],'blocked')
        self.assertFalse(result['network_allowed'])
        self.assertFalse(result['network_attempted'])


class ManagedApiOfflinePolicyTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('GASTON_REAL_JDK')=='1','native JDK hosted fixture')
    def test_real_native_jdk_discovery(self):
        home=Path(os.environ['JAVA_HOME']).resolve()
        selected=[entry for entry in backend_runner.installed_jdks() if Path(entry['home'])==home]
        self.assertEqual(len(selected),1,selected)
        self.assertGreaterEqual(selected[0]['version'],17)
        self.assertEqual(backend_runner._jdk_version(home),selected[0]['version'])

    @unittest.skipUnless(os.name=='nt' and os.environ.get('GASTON_REAL_JDK')=='1',
                         'native Windows managed application launcher fixture')
    def test_real_windows_maven_shim_starts_and_stops_local_api(self):
        import socket
        from project_layout import project_state
        with tempfile.TemporaryDirectory(prefix='Gaston managed API spaces ') as tmp:
            root=Path(tmp).resolve();project=self._project(root)
            cache=project_state(root)/'local/backend-dependencies'
            props=project/'.mvn/wrapper/maven-wrapper.properties';props.parent.mkdir(parents=True)
            props.write_text('distributionUrl=https://example.invalid/apache-maven-3.10.0-bin.zip',encoding='utf-8')
            cached=cache/'maven-user/wrapper/dists/apache-maven-3.10.0/ab12/bin/mvn.cmd'
            cached.parent.mkdir(parents=True);cached.write_text('@echo off\n',encoding='utf-8')
            # This real native batch process exercises launcher argument and
            # lifetime behavior only. It does not assert network isolation or
            # execute a fake developer approval.
            wrapper=project/'mvnw.cmd'
            wrapper.write_text('@echo off\n"'+sys._base_executable+'" "%~dp0fixture.py" %*\nexit /b %ERRORLEVEL%\n',
                               encoding='utf-8')
            script="""import json,os,sys
from pathlib import Path
from http.server import BaseHTTPRequestHandler,HTTPServer
from urllib.parse import urlparse
port=urlparse(os.environ['AGENTIC_TEST_API_BASE_URL']).port
assert '-o' in sys.argv,sys.argv
assert '-Dmaven.repo.local='+str(Path(os.environ['MAVEN_USER_HOME']).parent/'maven-repository') in sys.argv,sys.argv
assert '-Dspring-boot.run.arguments=--server.address=127.0.0.1 --server.port='+str(port) in sys.argv,sys.argv
Path('fixture-port.txt').write_text(str(port))
import psutil
Path('fixture-process.json').write_text(json.dumps({'pid':os.getpid(),'created':psutil.Process().create_time()}))
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers()
        self.wfile.write(b'{"status":"UP"}')
HTTPServer(('127.0.0.1',port),Handler).serve_forever()
"""
            (project/'fixture.py').write_text(script,encoding='utf-8')
            # Cold Windows PowerShell/module initialization took up to the
            # previous 20-second fixture deadline on hosted CI. Retain a bounded
            # startup budget, without changing production timeouts or assertions.
            result=managed_backend._run(root,'backend',startup_timeout=120,suite_timeout=60)
            diagnostic=result.get('startup_diagnostic_log') or result.get('log_path')
            evidence=(root/diagnostic).read_text(encoding='utf-8',errors='replace')[-4000:] if diagnostic else ''
            self.assertEqual(result['status'],'pass',(result,evidence,(project/'fixture-port.txt').exists()))
            self.assertEqual(result['api_test_counts'],{'passed':1,'total':1})
            self.assertEqual(result['process_cleanup'],'complete')
            self.assertEqual(result['endpoint_cleanup'],'confirmed_closed')
            self.assertIn('not OS-network-isolated',result['network_scope'])
            port=int((project/'fixture-port.txt').read_text())
            import psutil
            identity=json.loads((project/'fixture-process.json').read_text())
            try:
                process=psutil.Process(identity['pid'])
                self.assertNotEqual(process.create_time(),identity['created'],
                                    'Owned fixture process is still alive')
            except psutil.NoSuchProcess:
                pass
            self.assertFalse(any(entry.status==psutil.CONN_LISTEN and entry.laddr
                                 and entry.laddr.port==port
                                 for entry in psutil.net_connections(kind='tcp')),
                             'TCP listener is still active on fixture port')
            with self.assertRaises(OSError):
                socket.create_connection(('127.0.0.1',port),timeout=3)

    def _project(self,root):
        project=root/'backend';project.mkdir()
        (project/'pom.xml').write_text('<project/>')
        (project/'gaston-e2e.json').write_text(json.dumps({
            'main_class':'com.example.TestApp','suite':'src/test/e2e/suite.json',
            'readiness_path':'/health','readiness_status':200,
        }))
        java=project/'src/test/java/com/example/TestApp.java'
        java.parent.mkdir(parents=True);java.write_text('package com.example; public class TestApp { public static void main(String[] args) {} }')
        suite=project/'src/test/e2e/suite.json'
        suite.parent.mkdir(parents=True);suite.write_text(json.dumps({'cases':[{'name':'health','path':'/health','expected_status':200,'expect_json':{'status':'UP'}}]}))
        return project

    def test_managed_api_launches_maven_offline_and_persists_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();self._project(root)
            state=root/'.agentic'
            env={'PATH':os.environ.get('PATH',''),'MAVEN_USER_HOME':str(state/'local/backend-dependencies/maven-user')}
            cache=state/'local/backend-dependencies'
            calls=[]
            class Proc:
                def poll(self):return None
            def launch(argv,**kwargs):
                calls.append(argv);return Proc(),None
            results=[
                subprocess.CompletedProcess(['curl'],0,stdout='200\r\n',stderr=''),
                subprocess.CompletedProcess(['api_checks.py'],0,stdout='API assertions passed',stderr=''),
            ]
            with patch.object(managed_backend,'project_state',side_effect=lambda root:state),\
                 patch.object(managed_backend,'_env',return_value=(env,cache)),\
                 patch.object(managed_backend.shutil,'which',side_effect=lambda name:{'curl':'/usr/bin/curl','mvn':'/usr/bin/mvn'}.get(name)),\
                 patch.object(backend_runner,'select_jdk',return_value={'home':'/fake-jdk'}),\
                 patch.object(backend_runner,'required_java_release',return_value=None),\
                 patch.object(backend_runner,'installed_jdks',return_value=[]),\
                 patch.object(managed_backend,'_launch',side_effect=launch),\
                 patch.object(managed_backend.subprocess,'run',side_effect=results),\
                 patch.object(managed_backend,'_stop',return_value=None),\
                 patch.object(managed_backend,'_confirm_endpoint_closed') as closed:
                result=managed_backend._run(root,'backend')
            closed.assert_called_once()
            self.assertEqual(result['status'],'pass',result)
            self.assertIn('-o',calls[0])
            self.assertFalse(result['network_allowed'])
            self.assertEqual(result['network_policy'],'offline')
            self.assertEqual(result['network_usage'],'unknown')
            self.assertIsNone(result['network_attempted'])
            self.assertIn('not OS-network-isolated',result['network_scope'])
            self.assertTrue(result['log_path'])
            log=root/result['log_path']
            self.assertTrue(log.is_file())
            self.assertIn('API assertions passed',log.read_text(encoding='utf8'))

    def test_managed_endpoint_cleanup_waits_for_refusal(self):
        import errno
        from unittest.mock import MagicMock
        probe=MagicMock()
        probe.__enter__.return_value.connect_ex.side_effect=[0,errno.ETIMEDOUT,10061]
        with patch('platform_compat.WINDOWS',False), \
             patch.object(managed_backend.socket,'socket',return_value=probe), \
             patch.object(managed_backend.time,'sleep') as sleep:
            managed_backend._confirm_endpoint_closed(12345)
        self.assertEqual(probe.__enter__.return_value.connect_ex.call_count,3)
        self.assertEqual(sleep.call_count,2)

    def test_managed_endpoint_cleanup_never_treats_timeout_as_closure(self):
        import errno
        from unittest.mock import MagicMock
        probe=MagicMock()
        for code in (0,errno.ETIMEDOUT,errno.EACCES):
            with self.subTest(code=code),patch('platform_compat.WINDOWS',False),patch.object(managed_backend.socket,'socket',return_value=probe):
                probe.__enter__.return_value.connect_ex.return_value=code
                with self.assertRaisesRegex(RuntimeError,'closure could not be confirmed'):
                    managed_backend._confirm_endpoint_closed(12345,timeout=0)

    def test_windows_endpoint_requires_no_listener_and_failed_connection(self):
        import errno
        from unittest.mock import MagicMock
        probe=MagicMock()
        for code,present,closed in ((10035,False,True),(10061,True,False),
                                    (0,False,False),(errno.EACCES,False,False),
                                    (errno.ETIMEDOUT,True,False),(10061,False,True)):
            with self.subTest(code=code,present=present),patch('platform_compat.WINDOWS',True), \
                 patch.object(managed_backend.socket,'socket',return_value=probe), \
                 patch.object(managed_backend,'_windows_listener_present',return_value=present):
                probe.__enter__.return_value.connect_ex.return_value=code
                if closed:
                    managed_backend._confirm_endpoint_closed(12345,timeout=0)
                else:
                    with self.assertRaisesRegex(RuntimeError,'closure could not be confirmed'):
                        managed_backend._confirm_endpoint_closed(12345,timeout=0)

    def test_managed_application_lifetime_tracks_only_owned_descendants(self):
        from unittest.mock import Mock
        proc=Mock()
        job=Mock()
        proc.poll.return_value=None
        self.assertTrue(managed_backend._application_running(proc,job))
        proc.poll.return_value=0
        job.active_processes.return_value=1
        self.assertTrue(managed_backend._application_running(proc,job))
        self.assertFalse(managed_backend._application_running(proc,None))
        job.active_processes.return_value=0
        self.assertFalse(managed_backend._application_running(proc,job))
        proc.poll.return_value=1
        job.active_processes.return_value=2
        self.assertFalse(managed_backend._application_running(proc,job))

    def test_managed_api_online_run_requires_explicit_approval(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            with patch.object(managed_backend.subprocess,'Popen') as popen:
                result=managed_backend.run(root,'backend',allow_network=True)
            self.assertEqual(result['status'],'blocked')
            self.assertFalse(result['network_allowed'])
            popen.assert_not_called()


class PublicIsolationBoundaryTests(unittest.TestCase):
    def test_unavailable_isolation_blocks_backend_and_api_before_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.object(network_isolation, 'isolated_command',
                              side_effect=network_isolation.IsolationUnavailable('unavailable')), \
                 patch.object(backend_runner, '_run') as backend, \
                 patch.object(managed_backend, '_run') as api:
                for result in (backend_runner.run(root, 'backend'),
                               managed_backend.run(root, 'backend')):
                    self.assertEqual(result['status'], 'blocked')
                    self.assertEqual(result['reason_code'], 'NETWORK_ISOLATION_UNAVAILABLE')
                    self.assertFalse(result['network_allowed'])
                    self.assertFalse(result['network_enforced'])
                    self.assertFalse(result['network_attempted'])
                backend.assert_not_called()
                api.assert_not_called()

    def test_worker_launch_failure_never_retries_without_boundary(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Model a supported host even when this portable policy test runs
            # on Windows or macOS; do not inspect the real host's /proc.
            with patch.object(network_isolation.sys, 'platform', 'linux'), \
                 patch.object(network_isolation, '_host_socket_paths', return_value=[]), \
                 patch.object(network_isolation, 'isolated_command', return_value=['isolator']), \
                 patch.object(network_isolation.subprocess, 'run',
                              return_value=subprocess.CompletedProcess(['isolator'], 1, '', 'setup failed')) as launch, \
                 patch.object(backend_runner, '_run') as backend:
                result = backend_runner.run(Path(tmp), 'backend')
                self.assertEqual(result['status'], 'blocked')
                self.assertIsNone(result['network_enforced'])
                launch.assert_called_once()
                backend.assert_not_called()


if __name__=='__main__':unittest.main()
