"""Real child-process isolation tests, independent of dependency flags."""
from __future__ import annotations
import os
import json
from pathlib import Path
import tempfile
import shutil
import socket
import subprocess
import sys
import unittest
from unittest.mock import patch
import network_isolation

class IsolationTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform=='linux','Isolated launcher is Linux-only')
    def test_isolated_process_cancel_and_timeout(self):
        import threading,time
        event=threading.Event()
        token=network_isolation.VERIFICATION_CANCEL.set(event)
        timer=threading.Timer(.1,event.set);timer.start()
        start=time.monotonic()
        try:
            with self.assertRaises(InterruptedError):
                network_isolation._execute_isolated([sys.executable,'-c','import time; time.sleep(60)'],
                    cwd='.',env=os.environ.copy(),timeout=60)
            self.assertLess(time.monotonic()-start,5)
        finally:
            timer.cancel();network_isolation.VERIFICATION_CANCEL.reset(token)
        with self.assertRaises(subprocess.TimeoutExpired):
            network_isolation._execute_isolated([sys.executable,'-c','import time; time.sleep(60)'],
                cwd='.',env=os.environ.copy(),timeout=.1)
        result=network_isolation._execute_isolated([sys.executable,'-c','print("ready")'],
                cwd='.',env=os.environ.copy(),timeout=3)
        self.assertEqual((result.returncode,result.stdout.strip()),(0,'ready'))

    def test_browser_run_context_preserves_result_and_observed_host_load(self):
        original={'status':'fail','network_allowed':False,'evidence':{'exit_code':1}}
        with patch.object(network_isolation,'_run_worker_request',return_value=original) as run, \
             patch.object(network_isolation,'_host_load',side_effect=[[1,2,3],[4,5,6]]), \
             patch.object(network_isolation.os,'cpu_count',return_value=8):
            result=network_isolation.run_worker('web_browser','root','web',
                options={'visible':False,'timeout_seconds':900},timeout=1200,allow_docker=True)
            run.assert_called_once_with('web_browser','root','web',options={'visible':False,'timeout_seconds':900},timeout=1200,allow_docker=True)
        for key,value in original.items():
            self.assertEqual(result[key],value)
        context=result['browser_run_context']
        self.assertEqual(context['logical_cpu_count'],8)
        self.assertEqual(context['host_load_average_before'],[1,2,3])
        self.assertEqual(context['host_load_average_after'],[4,5,6])
        self.assertEqual(context['timeout_seconds'],900)
        self.assertTrue(context['engine_release'].startswith('v'))

    def test_host_load_unavailable_is_not_an_error(self):
        with patch.object(network_isolation.os,'getloadavg',side_effect=OSError('unavailable'),create=True):
            self.assertIsNone(network_isolation._host_load())

    @unittest.skipUnless(sys.platform=='darwin','macOS Seatbelt capability characterization')
    def test_macos_port_scope_is_not_private_loopback_ownership(self):
        """Real OS probe: an allowed port may belong to an unrelated host.

        This is deliberately not an offline-worker acceptance test. It
        demonstrates why merely allowing selected localhost ports cannot
        substitute for a worker-owned private network namespace.
        """
        sandbox=Path('/usr/bin/sandbox-exec')
        if not sandbox.is_file():
            self.skipTest('macOS Seatbelt launcher unavailable; native worker remains disabled')
        with socket.socket() as allowed, socket.socket() as unrelated:
            for listener in (allowed,unrelated):
                listener.bind(('127.0.0.1',0));listener.listen(8);listener.settimeout(3)
            a,b=allowed.getsockname()[1],unrelated.getsockname()[1]
            for listener in (allowed,unrelated):
                with socket.create_connection(listener.getsockname(),timeout=2):
                    peer,_=listener.accept();peer.close()
            profile='(version 1)(allow default)(deny network*)'+(
                '(allow network-outbound (remote ip "localhost:%d"))'%a)
            probe="""import json,socket,sys
def connects(port):
    try:
        with socket.create_connection(('127.0.0.1',int(port)),timeout=2):return True
    except OSError:return False
print(json.dumps([connects(port) for port in sys.argv[1:]]))
"""
            child="""import json,subprocess,sys
source,*ports=sys.argv[1:]
one=subprocess.run([sys.executable,'-I','-c',source,*ports],capture_output=True,text=True,check=True,timeout=8)
two=subprocess.run([sys.executable,'-I','-c',source,*ports],capture_output=True,text=True,check=True,timeout=8)
print(json.dumps([json.loads(one.stdout),json.loads(two.stdout)]))
"""
            observed=subprocess.run([str(sandbox),'-p',profile,sys.executable,'-I','-c',child,probe,str(a),str(b)],
                capture_output=True,text=True,timeout=25)
            if observed.returncode!=0:
                self.skipTest('Seatbelt capability probe could not run; no native worker enabled')
            evidence=json.loads(observed.stdout)
            self.assertEqual(len(evidence),2)
            self.assertTrue(all(isinstance(row,list) and len(row)==2 and all(type(x) is bool for x in row) for row in evidence))
            print('macOS Seatbelt host port reachability (allowed,unrelated): '+json.dumps(evidence),flush=True)
            # A successful connection to the explicitly allowed HOST listener
            # proves port filtering alone does not establish ownership.
            # If both connections are refused, this mechanism also cannot
            # demonstrate the positive local service capability.
            for row in evidence:
                self.assertFalse(row[1],'Seatbelt profile admitted an unrelated host port')
            for row in evidence:
                if row[0]:
                    peer,_=allowed.accept();peer.close()
            unrelated.settimeout(.1)
            with self.assertRaises(socket.timeout):unrelated.accept()
            result=network_isolation.run_worker('api','.','.',options={},timeout=5)
            self.assertEqual(result['status'],'blocked')
            self.assertFalse(result['network_enforced'])
            if not any(row[0] for row in evidence):
                self.skipTest('Seatbelt did not demonstrate even the permitted local connection; native worker remains disabled')

    def test_unsupported_platform_fails_closed(self):
        for platform in ('win32', 'darwin'):
            with self.subTest(platform=platform), patch.object(network_isolation.sys, 'platform', platform):
                with self.assertRaises(network_isolation.IsolationUnavailable):
                    network_isolation.isolated_command([sys.executable, '-c', 'pass'])
                with patch('docker_gateway.session') as docker, patch.object(network_isolation, '_run_worker') as worker:
                    for operation in ('backend', 'api', 'web_browser', 'native_tests'):
                        result = network_isolation.run_worker(operation, '.', '.', options={}, timeout=5, allow_docker=True)
                        self.assertEqual(result['status'], 'blocked', result)
                        self.assertFalse(result['network_enforced'])
                    docker.assert_not_called()
                    worker.assert_not_called()

    @unittest.skipUnless(sys.platform == 'linux', 'Linux namespace implementation')
    def test_pid_namespace_uses_a_matching_procfs_view(self):
        probe = (
            "import os; from pathlib import Path; "
            "visible = int(Path('/proc/self').resolve().name); "
            "assert visible == os.getpid(), "
            "f'procfs PID {visible} != namespace PID {os.getpid()}'"
        )
        command = network_isolation.isolated_command(
            [sys.executable, '-I', '-c', probe])
        result = subprocess.run(command, capture_output=True, text=True, timeout=25)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(sys.platform == 'linux', 'Linux namespace implementation')
    def test_real_child_and_grandchild_cannot_reach_host_nonloopback(self):
        # Discover a host non-loopback address without contacting an external service.
        addresses = subprocess.check_output(['hostname', '-I'], text=True).split()
        address = next((a for a in addresses if '.' in a and not a.startswith('127.')), None)
        self.assertIsNotNone(address, 'Fixture requires a host non-loopback IPv4 address')
        with socket.socket() as host:
            host.bind((address, 0))
            host.listen()
            port = host.getsockname()[1]
            with socket.create_connection((address, port), timeout=2):
                pass
            peer, _ = host.accept()
            peer.close()
            probe = '''
import socket, sys
try:
    s = socket.create_connection((sys.argv[1], int(sys.argv[2])), timeout=2)
except OSError:
    sys.exit(0)
else:
    s.close()
    sys.exit(9)
'''
            child = '''
import socket, subprocess, sys
with socket.socket() as server:
    server.bind(('127.0.0.1', 0))
    server.listen()
    with socket.create_connection(server.getsockname(), timeout=2):
        peer, _ = server.accept()
        peer.close()
probe, address, port = sys.argv[1:]
for _ in range(2):
    p = subprocess.run([sys.executable, '-I', '-c', probe, address, port], timeout=5)
    if p.returncode:
        sys.exit(p.returncode)
try:
    s = socket.create_connection((address, int(port)), timeout=2)
except OSError:
    sys.exit(0)
else:
    s.close()
    sys.exit(9)
'''
            command = network_isolation.isolated_command(
                [sys.executable, '-I', '-c', child, probe, address, str(port)])
            result = subprocess.run(command, capture_output=True, text=True, timeout=25)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            host.settimeout(0.25)
            with self.assertRaises(socket.timeout):
                host.accept()


    @unittest.skipUnless(sys.platform == 'linux', 'Linux namespace implementation')
    def test_dns_and_udp_egress_blocked_in_child_and_grandchild(self):
        # A controlled local listener is a positive control for direct DNS/UDP
        # traffic. No public resolver or Internet dependency is involved.
        address = next(a for a in subprocess.check_output(['hostname', '-I'], text=True).split()
                       if '.' in a and not a.startswith('127.'))
        packet = bytes.fromhex('123401000001000000000000076578616d706c6507696e76616c69640000010001')
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as host:
            host.bind((address, 0))
            host.settimeout(2)
            endpoint = host.getsockname()
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
                client.sendto(packet, endpoint)
            self.assertEqual(host.recvfrom(512)[0], packet)
            probe = '''
import socket, sys
address, port, query = sys.argv[1:]
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
    try:
        udp.sendto(bytes.fromhex(query), (address, int(port)))
    except OSError:
        pass
    else:
        raise SystemExit('External UDP/DNS send unexpectedly succeeded')
with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as server:
    server.bind(('127.0.0.1', 0))
    server.settimeout(2)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
        client.sendto(bytes.fromhex(query), server.getsockname())
    assert server.recvfrom(512)[0] == bytes.fromhex(query)
'''
            child = '''
import subprocess, sys
source, *args = sys.argv[1:]
exec(compile(source, '<dns-probe>', 'exec'))
subprocess.run([sys.executable, '-I', '-c', source, *args], check=True, timeout=10)
'''
            # The first exec sees sys.argv as child args, so run the same probe
            # in the initial child and independently in its descendant.
            child = child.replace("exec(compile(source, '<dns-probe>', 'exec'))",
                                  "sys.argv = ['dns-probe', *args]\nexec(compile(source, '<dns-probe>', 'exec'))")
            command = network_isolation.isolated_command(
                [sys.executable, '-I', '-c', child, probe, address,
                 str(endpoint[1]), packet.hex()])
            result = subprocess.run(command, capture_output=True, text=True, timeout=25)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            host.settimeout(0.25)
            with self.assertRaises(socket.timeout):
                host.recvfrom(512)


class PublicWorkerTests(unittest.TestCase):
    def fixture(self, root, address, port, host_socket_path):
        project = root / 'backend'
        project.mkdir()
        (project / 'pom.xml').write_text('<project/>')
        properties = project / '.mvn/wrapper/maven-wrapper.properties'
        properties.parent.mkdir(parents=True)
        # Reproduce the deployed Maven only-script wrapper cache exactly:
        # backend, managed API and browser gates must all accept this layout.
        properties.write_text('distributionUrl=https://example.invalid/apache-maven-3.10.0-bin.zip')
        cached = root / '.agentic/local/backend-dependencies/maven-user/wrapper/dists/apache-maven-3.10.0/dae9a06d/bin/mvn'
        cached.parent.mkdir(parents=True)
        cached.write_text('cached fixture')
        jdk = root / 'jdk/bin'
        jdk.mkdir(parents=True)
        for name in ('java', 'javac'):
            binary = jdk / name
            binary.write_text('#!/bin/sh\necho javac 25\n')
            binary.chmod(0o755)
        probe = """
import socket, tempfile
from pathlib import Path
def probe():
    try:
        conn = socket.create_connection(ENDPOINT, timeout=2)
    except OSError:
        pass
    else:
        conn.close()
        raise AssertionError('External IP connection escaped')
    host_socket = Path(HOST_SOCKET)
    if host_socket.is_socket():
        raise AssertionError('Host pathname Unix socket remained visible')
    try:
        with socket.socket(socket.AF_UNIX) as conn:
            conn.connect(str(host_socket))
    except OSError:
        pass
    else:
        raise AssertionError('Host pathname Unix socket remained reachable')
    with tempfile.TemporaryDirectory(prefix='gaston-private-', dir='/tmp') as temp:
        path = str(Path(temp)/'worker.sock')
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(path); server.listen()
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(path)
                peer, _ = server.accept()
                peer.close()
""".replace('ENDPOINT', repr((address, port))).replace('HOST_SOCKET', repr(str(host_socket_path)))
        wrapper = project / 'mvnw'
        wrapper.write_text('#!' + sys.executable + '\n' + probe + """
import json, os, subprocess, sys
from pathlib import Path
from urllib.parse import urlparse
from http.server import BaseHTTPRequestHandler, HTTPServer
assert '-o' in sys.argv
probe()
subprocess.run([sys.executable, '-c', 'from probe import probe; probe()'], check=True)
Path('wrapper-ran').write_text('yes')
if 'spring-boot:test-run' not in sys.argv:
    print('Tests run: 1, Failures: 0, Errors: 0, Skipped: 0')
    sys.exit(0)
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps({'status': 'UP'}).encode())
HTTPServer(('127.0.0.1', urlparse(os.environ['AGENTIC_TEST_API_BASE_URL']).port), Handler).serve_forever()
""")
        wrapper.chmod(0o755)
        (project / 'probe.py').write_text(probe)
        source = project / 'src/test/java/example/Launcher.java'
        source.parent.mkdir(parents=True)
        source.write_text('class Launcher {}')
        suite = project / 'src/test/http.json'
        suite.write_text(json.dumps({'cases': [{'name': 'health', 'path': '/health',
                      'expected_status': 200, 'expect_json': {'status': 'UP'}}]}))
        driver = project / 'src/test/driver.py'
        driver.write_text(probe + """
from pathlib import Path
import os, urllib.request
probe()
with urllib.request.urlopen(os.environ['AGENTIC_TEST_API_BASE_URL'] + '/health', timeout=2) as response:
    assert response.status == 200
Path('driver-ran').write_text('yes')
""")
        (project / 'gaston-e2e.json').write_text(json.dumps({
            'main_class': 'example.Launcher', 'suite': 'src/test/http.json',
            'readiness_path': '/health', 'scenario_driver': 'src/test/driver.py'}))
        return project, jdk.parent

    @unittest.skipUnless(sys.platform == 'linux', 'Linux native isolation worker')
    def test_backend_and_api_workers_deny_egress_and_share_api_loopback(self):
        import backend_runner
        import managed_backend
        address = next(a for a in subprocess.check_output(['hostname', '-I'], text=True).split()
                       if '.' in a and not a.startswith('127.'))
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as listener, socket.socket(socket.AF_UNIX) as host_unix:
            listener.bind((address, 0))
            listener.listen()
            port = listener.getsockname()[1]
            with socket.create_connection((address, port), timeout=2):
                pass
            peer, _ = listener.accept()
            peer.close()
            root = Path(tmp)
            host_socket_path = root/'host.sock'
            host_unix.bind(str(host_socket_path)); host_unix.listen()
            project, jdk = self.fixture(root, address, port, host_socket_path)
            with patch.dict(os.environ, {'JAVA_HOME': str(jdk), 'GASTON_ENGINE_MODE': 'legacy'}):
                backend = backend_runner.run(root, 'backend', timeout=30)
                self.assertEqual(backend['status'], 'pass', backend)
                self.assertIs(backend['network_enforced'], True)
                self.assertFalse(backend['network_allowed'])
                self.assertTrue((project / 'wrapper-ran').is_file())
                (project / 'wrapper-ran').unlink()
                api = managed_backend.run(root, 'backend', startup_timeout=15, suite_timeout=15)
                self.assertEqual(api['status'], 'pass', api)
                self.assertIs(api['network_enforced'], True)
                self.assertTrue(api['managed_application'])
                self.assertEqual(api['scenario_driver_exit_code'], 0)
                self.assertEqual(api['process_cleanup'], 'complete')
                self.assertTrue((project / 'wrapper-ran').is_file())
                self.assertTrue((project / 'driver-ran').is_file())
            listener.settimeout(0.25)
            with self.assertRaises(socket.timeout):
                listener.accept()


    @unittest.skipUnless(sys.platform == 'linux', 'Linux native isolation worker')
    def test_managed_browser_driver_shares_backend_loopback(self):
        self.assertIsNotNone(shutil.which('node'), 'CI fixture requires Node')
        address = next(a for a in subprocess.check_output(['hostname', '-I'], text=True).split()
                       if '.' in a and not a.startswith('127.'))
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as listener, socket.socket(socket.AF_UNIX) as host_unix:
            listener.bind((address, 0))
            listener.listen()
            port = listener.getsockname()[1]
            root = Path(tmp)
            host_socket_path = root/'host.sock'
            host_unix.bind(str(host_socket_path)); host_unix.listen()
            backend, jdk = self.fixture(root, address, port, host_socket_path)
            front = root / 'admin'
            (front / 'node_modules/@playwright/test').mkdir(parents=True)
            (front / 'e2e').mkdir()
            (front / 'package.json').write_text('{"dependencies":{"react":"1"}}')
            (front / 'e2e/login.spec.ts').write_text('test("login",()=>{})')
            (front / 'playwright.config.ts').write_text(
                'export default { webServer: { command: "npm run dev", url: process.env.PLAYWRIGHT_BASE_URL } };')
            (front / 'gaston-web-e2e.json').write_text(json.dumps({
                'backend_project': 'backend', 'frontend': 'playwright_webServer'}))
            # Real Node process used as a deterministic driver fixture; this
            # tests shared namespace plumbing, not Chromium compatibility.
            script = """
const http = require('http');
const fs = require('fs');
const assert = require('assert');
const endpoint = ENDPOINT;
const api = process.env.AGENTIC_TEST_API_BASE_URL;
assert.strictEqual(api, process.env.GASTON_API_BASE_URL);
assert.notStrictEqual(api, process.env.PLAYWRIGHT_BASE_URL);
http.get(api + '/health', r => {
  assert.strictEqual(r.statusCode, 200);
  r.resume();
  r.on('end', () => {
    const req = http.get(endpoint, response => {
      response.resume();
      process.exit(9);
    });
    req.on('error', () => fs.writeFileSync('browser-driver-ran', 'yes'));
    req.setTimeout(2000, () => req.destroy(new Error('timeout')));
  });
}).on('error', e => { console.error(e); process.exit(8); });
""".replace('ENDPOINT', json.dumps('http://' + address + ':' + str(port)))
            (front / 'node_modules/@playwright/test/cli.js').write_text(script)
            with patch.dict(os.environ, {'JAVA_HOME': str(jdk), 'GASTON_ENGINE_MODE': 'legacy'}):
                result = network_isolation.run_worker('web_browser', root, 'admin',
                                                      options={'visible': False}, timeout=60)
            self.assertEqual(result['status'], 'pass', result)
            self.assertIs(result['network_enforced'], True)
            self.assertEqual(result['process_cleanup'], 'complete')
            self.assertTrue((front / 'browser-driver-ran').is_file())
            self.assertTrue((backend / 'wrapper-ran').is_file())
            listener.settimeout(0.25)
            with self.assertRaises(socket.timeout):
                listener.accept()

    @unittest.skipIf(sys.platform == 'linux', 'Unsupported native isolation platforms')
    def test_unsupported_public_worker_refuses_to_execute(self):
        import backend_runner
        import managed_backend
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            results = [
                backend_runner.run(root, 'backend'),
                managed_backend.run(root, 'backend'),
                network_isolation.run_worker('web_browser', root, 'backend',
                                             options={}, timeout=10),
                network_isolation.run_worker('native_tests', root, 'backend',
                                             options={}, timeout=10),
            ]
            for result in results:
                self.assertEqual(result['status'], 'blocked', result)
                self.assertEqual(result['reason_code'], 'NETWORK_ISOLATION_UNAVAILABLE')
                self.assertFalse(result['network_enforced'])
                self.assertFalse(result['network_attempted'])



class NativeProjectTestEvidence(unittest.TestCase):
    def test_native_maven_reuses_pinned_wrapper_and_project_cache(self):
        import native_test_runner
        from project_layout import project_state
        with tempfile.TemporaryDirectory(prefix='Gaston Java ') as tmp:
            root=Path(tmp).resolve();folder=root/'backend';folder.mkdir()
            (folder/'pom.xml').write_text('<project/>',encoding='utf-8')
            wrapper=folder/('mvnw.cmd' if os.name=='nt' else 'mvnw')
            wrapper.write_text('fixture',encoding='utf-8');wrapper.chmod(0o755)
            props=folder/'.mvn/wrapper/maven-wrapper.properties';props.parent.mkdir(parents=True)
            props.write_text('distributionUrl=https://example.invalid/apache-maven-3.10.0-bin.zip',encoding='utf-8')
            cache=project_state(root)/'local/backend-dependencies'
            env={}
            with self.assertRaisesRegex(ValueError,'not cached'):
                native_test_runner._native_maven_command(root,folder,['mvn','-Dtest=Example','test'],env)
            cached=cache/'maven-user/wrapper/dists/apache-maven-3.10.0/ab12/bin'/('mvn.cmd' if os.name=='nt' else 'mvn')
            cached.parent.mkdir(parents=True);cached.write_text('fixture',encoding='utf-8')
            command=native_test_runner._native_maven_command(root,folder,['mvn','-Dtest=Example','test'],env)
            self.assertEqual(command,[str(wrapper),'-Dmaven.repo.local='+str(cache/'maven-repository'),'-o','-Dtest=Example','test'])
            self.assertEqual(env['MAVEN_USER_HOME'],str(cache/'maven-user'))
            explicit=['mvn','-o','-Dmaven.repo.local=/custom','test']
            self.assertEqual(native_test_runner._native_maven_command(root,folder,explicit,env),[str(wrapper),*explicit[1:]])
            other=[sys.executable,'-V']
            self.assertEqual(native_test_runner._native_maven_command(root,folder,other,env),other)

    def test_stale_and_failed_reports_are_not_success(self):
        import native_test_runner
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();folder=root/'project';folder.mkdir()
            report=folder/'report.xml'
            report.write_text('<testsuite><testcase name="old"/></testsuite>')
            with patch('web_acceptance.execute_owned',return_value={'exit_code':0}):
                result=native_test_runner.run(root,'project',[sys.executable,'-V'],['report.xml'])
            self.assertEqual(result['status'],'blocked',result)
            with patch('web_acceptance.execute_owned',return_value={'exit_code':1}):
                self.assertEqual(native_test_runner.run(root,'project',[sys.executable,'-V'],['report.xml'])['status'],'fail')
            self.assertEqual(native_test_runner.run(root,'project',[sys.executable,'-V'],['../report.xml'])['status'],'blocked')

    @unittest.skipUnless(sys.platform=='linux','Linux namespace worker')
    def test_real_native_command_returns_fresh_test_evidence_in_isolation(self):
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as host_unix:
            root=Path(tmp).resolve();folder=root/'project';folder.mkdir()
            host_socket_path=folder/'host.sock';host_unix.bind(str(host_socket_path));host_unix.listen()
            script=folder/'project_test.py'
            script.write_text("""import socket, tempfile, unittest
from pathlib import Path
class ProjectTest(unittest.TestCase):
    def test_actual_behavior(self):
        self.assertEqual(sum([1,2]),3)
        self.assertFalse(Path(HOST_SOCKET).is_socket())
        with socket.socket(socket.AF_UNIX) as client:
            with self.assertRaises(OSError):client.connect(HOST_SOCKET)
        with tempfile.TemporaryDirectory(prefix='private-',dir='/tmp') as temp:
            path=str(Path(temp)/'worker.sock')
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(path);server.listen()
                with socket.socket(socket.AF_UNIX) as client:
                    client.connect(path);peer,_=server.accept();peer.close()
result=unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(ProjectTest))
assert result.wasSuccessful()
Path('report.xml').write_text('<testsuite tests="1"><testcase name="test_actual_behavior"/></testsuite>')
""".replace('HOST_SOCKET',repr(str(host_socket_path))))
            result=network_isolation.run_worker('native_tests',root,'project',
                options={'argv':[sys.executable,str(script)],'reports':['report.xml'],'timeout_seconds':20},timeout=40)
            self.assertEqual(result['status'],'pass',result)
            self.assertEqual(result['tests'],1)
            self.assertTrue(result['network_enforced'])
            self.assertFalse(result['network_allowed'])

    @unittest.skipUnless(sys.platform=='linux', 'Linux namespace worker')
    def test_inaccessible_system_socket_does_not_block_offline_worker(self):
        if os.geteuid() != 0:
            sudo = shutil.which('sudo')
            if not sudo:
                self.skipTest('Passwordless sudo is required to create an unmapped system-owned socket fixture')
            try:
                subprocess.run([sudo, '-n', 'true'], check=True, capture_output=True, timeout=10)
            except (OSError, subprocess.SubprocessError):
                self.skipTest('Passwordless sudo is unavailable for the protected-socket fixture')
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            project = root/'project'
            project.mkdir()
            socket_path = project/'protected-system.sock'
            with socket.socket(socket.AF_UNIX) as protected:
                protected.bind(str(socket_path))
                protected.listen()
                os.chmod(socket_path, 0o600)
                foreign_uid = 65534 if os.getuid() != 65534 else 65533
                if os.geteuid() == 0:
                    os.chown(socket_path, foreign_uid, foreign_uid)
                else:
                    subprocess.run([sudo, '-n', 'chown', f'{foreign_uid}:{foreign_uid}',
                                    str(socket_path)], check=True, capture_output=True, timeout=10)
                script = project/'protected_socket_probe.py'
                script.write_text("""import pathlib, socket, sys
path = pathlib.Path(sys.argv[1])
assert path.is_socket(), 'protected system socket should remain visible'
with socket.socket(socket.AF_UNIX) as client:
    try:
        client.connect(str(path))
    except PermissionError:
        pass
    else:
        raise AssertionError('inaccessible host socket was reachable')
pathlib.Path('report.xml').write_text(
    '<testsuite tests="1"><testcase name="protected_socket"/></testsuite>')
""")
                result = network_isolation.run_worker(
                    'native_tests', root, 'project',
                    options={'argv':[sys.executable, str(script), str(socket_path)],
                             'reports':['report.xml'], 'timeout_seconds':20},
                    timeout=40)
            self.assertEqual(result['status'], 'pass', result)
            self.assertTrue(result['network_enforced'], result)
            self.assertFalse(result['network_allowed'], result)
            self.assertEqual(result['tests'], 1, result)

    @unittest.skipUnless(sys.platform=='linux', 'Linux namespace worker')
    def test_jvm_attach_works_with_private_unix_sockets_and_host_sockets_stay_hidden(self):
        import uuid
        java=shutil.which('java');javac=shutil.which('javac')
        if not java or not javac:
            self.skipTest('A JDK is required for the JVM Attach API regression')
        with tempfile.TemporaryDirectory() as tmp, socket.socket(socket.AF_UNIX) as host_project, \
             socket.socket(socket.AF_UNIX) as host_tmp, socket.socket(socket.AF_UNIX) as host_abstract:
            root=Path(tmp).resolve();folder=root/'project';folder.mkdir()
            project_socket=folder/'host.sock'
            host_project.bind(str(project_socket));host_project.listen()
            tmp_socket=Path(tempfile.gettempdir())/('gaston-host-'+uuid.uuid4().hex+'.sock')
            host_tmp.bind(str(tmp_socket));host_tmp.listen()
            abstract_name='gaston-host-'+uuid.uuid4().hex
            host_abstract.bind('\0'+abstract_name);host_abstract.listen()
            (folder/'AttachTarget.java').write_text('''public class AttachTarget {
                public static void main(String[] args) throws Exception {
                    System.out.println(ProcessHandle.current().pid());
                    System.out.flush();
                    Thread.sleep(30000);
                }
            }''')
            (folder/'AttachClient.java').write_text('''import com.sun.tools.attach.VirtualMachine;
                public class AttachClient {
                    public static void main(String[] args) throws Exception {
                        VirtualMachine vm=VirtualMachine.attach(args[0]);
                        vm.detach();
                        System.out.println("ATTACH_OK");
                    }
                }''')
            compile_result=subprocess.run([javac,'--add-modules','jdk.attach',
                str(folder/'AttachTarget.java'),str(folder/'AttachClient.java')],
                capture_output=True,text=True,timeout=60)
            self.assertEqual(compile_result.returncode,0,compile_result.stderr)
            script=folder/'attach_probe.py'
            script.write_text('''import pathlib, socket, subprocess, sys, tempfile
project_socket, tmp_socket, abstract_name, java = sys.argv[1:]
for host_path in (project_socket, tmp_socket):
    if pathlib.Path(host_path).is_socket():
        raise AssertionError("Host pathname socket is visible")
    with socket.socket(socket.AF_UNIX) as client:
        try: client.connect(host_path)
        except OSError: pass
        else: raise AssertionError("Host pathname socket is reachable")
with socket.socket(socket.AF_UNIX) as client:
    try: client.connect("\\0"+abstract_name)
    except OSError: pass
    else: raise AssertionError("Host abstract socket is reachable")
with tempfile.TemporaryDirectory(prefix="worker-local-",dir="/tmp") as temp:
    path=str(pathlib.Path(temp)/"local.sock")
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(path);server.listen()
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(path);peer,_=server.accept();peer.close()
target=subprocess.Popen([java,"-XX:+StartAttachListener","-cp",str(pathlib.Path.cwd()),"AttachTarget"],
                        stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
try:
    pid=target.stdout.readline().strip()
    if not pid: raise AssertionError("Target JVM did not start its attach listener")
    result=subprocess.run([java,"--add-modules","jdk.attach","-cp",str(pathlib.Path.cwd()),"AttachClient",pid],
                          capture_output=True,text=True,timeout=15)
    if result.returncode or "ATTACH_OK" not in result.stdout:
        raise AssertionError("JVM Attach API failed: "+result.stderr[-2000:])
finally:
    target.terminate()
    try: target.wait(timeout=5)
    except subprocess.TimeoutExpired: target.kill();target.wait()
pathlib.Path("report.xml").write_text('<testsuite tests="1"><testcase name="jvm_attach"/></testsuite>')
''')
            result=network_isolation.run_worker('native_tests',root,'project',
                options={'argv':[sys.executable,str(script),str(project_socket),str(tmp_socket),abstract_name,java],
                         'reports':['report.xml'],'timeout_seconds':30},timeout=60)
            self.assertEqual(result['status'],'pass',result)
            self.assertTrue(result['network_enforced'])
            self.assertFalse(result['network_allowed'])
            for listener,path in ((host_project,str(project_socket)),(host_tmp,str(tmp_socket))):
                with socket.socket(socket.AF_UNIX) as client:
                    client.connect(path)
                    peer,_=listener.accept();peer.close()
            with socket.socket(socket.AF_UNIX) as client:
                client.connect('\0'+abstract_name)
                peer,_=host_abstract.accept();peer.close()

if __name__ == '__main__':
    unittest.main()
