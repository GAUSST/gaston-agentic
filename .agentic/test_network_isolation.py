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
    def test_unsupported_platform_fails_closed(self):
        with patch.object(network_isolation.sys, 'platform', 'win32'):
            with self.assertRaises(network_isolation.IsolationUnavailable):
                network_isolation.isolated_command([sys.executable, '-c', 'pass'])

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
    def fixture(self, root, address, port):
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
import socket
def probe():
    try:
        conn = socket.create_connection(ENDPOINT, timeout=2)
    except OSError:
        pass
    else:
        conn.close()
        raise AssertionError('External IP connection escaped')
    try:
        conn = socket.socket(socket.AF_UNIX)
    except PermissionError:
        pass
    else:
        conn.close()
        raise AssertionError('Host Unix socket creation escaped')
""".replace('ENDPOINT', repr((address, port)))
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
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as listener:
            listener.bind((address, 0))
            listener.listen()
            port = listener.getsockname()[1]
            with socket.create_connection((address, port), timeout=2):
                pass
            peer, _ = listener.accept()
            peer.close()
            root = Path(tmp)
            project, jdk = self.fixture(root, address, port)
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
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as listener:
            listener.bind((address, 0))
            listener.listen()
            port = listener.getsockname()[1]
            root = Path(tmp)
            backend, jdk = self.fixture(root, address, port)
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
            for result in (backend_runner.run(root, 'backend'),
                           managed_backend.run(root, 'backend')):
                self.assertEqual(result['status'], 'blocked', result)
                self.assertEqual(result['reason_code'], 'NETWORK_ISOLATION_UNAVAILABLE')
                self.assertFalse(result['network_enforced'])
                self.assertFalse(result['network_attempted'])



class NativeProjectTestEvidence(unittest.TestCase):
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
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp).resolve();folder=root/'project';folder.mkdir()
            script=folder/'project_test.py'
            script.write_text("""import socket, unittest
from pathlib import Path
class ProjectTest(unittest.TestCase):
    def test_actual_behavior(self):
        self.assertEqual(sum([1,2]),3)
        with self.assertRaises(PermissionError):socket.socket(socket.AF_UNIX)
result=unittest.TextTestRunner().run(unittest.defaultTestLoader.loadTestsFromTestCase(ProjectTest))
assert result.wasSuccessful()
Path('report.xml').write_text('<testsuite><testcase name="test_actual_behavior"/></testsuite>')
""")
            result=network_isolation.run_worker('native_tests',root,'project',
                options={'argv':[sys.executable,str(script)],'reports':['report.xml'],'timeout_seconds':20},timeout=40)
            self.assertEqual(result['status'],'pass',result)
            self.assertEqual(result['tests'],1)
            self.assertTrue(result['network_enforced'])
            self.assertFalse(result['network_allowed'])

if __name__ == '__main__':
    unittest.main()
