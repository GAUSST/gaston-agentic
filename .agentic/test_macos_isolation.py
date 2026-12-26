"""macOS isolation: parsing and policy everywhere, the real boundary on a Mac."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import macos_isolation as mac
import network_isolation


class PolicyTests(unittest.TestCase):
    def test_netstat_and_lsof_describe_a_listener_the_same_way(self):
        netstat = ('Active Internet connections (including servers)\n'
                   'Proto Recv-Q Send-Q  Local Address          Foreign Address        (state)\n'
                   'tcp4       0      0  127.0.0.1.49174        *.*                    LISTEN\n'
                   'tcp6       0      0  ::1.49175              *.*                    LISTEN\n'
                   'tcp46      0      0  *.8080                 *.*                    LISTEN\n'
                   'tcp4       0      0  10.0.0.2.52000         1.2.3.4.443            ESTABLISHED\n')
        lsof = 'p1377\nf3\nn127.0.0.1:49174\nf4\nn[::1]:49175\nf5\nn*:8080\n'
        expected = {('127.0.0.1', 49174), ('::1', 49175), ('*', 8080)}
        self.assertEqual(mac.parse_listeners(netstat), expected)
        self.assertEqual(mac.parse_owned(lsof), expected)

    def test_unix_socket_paths_may_contain_spaces(self):
        text = ('Active LOCAL (UNIX) domain sockets\n'
                'Address          Type   Recv-Q Send-Q            Inode             Conn             Refs          Nextref Addr\n'
                'f2ad1 stream      0      0                0 bbe1                0                0 /var/run/mDNSResponder\n'
                'f2ad2 stream      0      0 aa1                0                0                0 /Users/a b/x.sock\n'
                'f2ad3 stream      0      0                0 bbe2                0                0\n')
        self.assertEqual(mac.parse_unix_sockets(text), {'/var/run/mDNSResponder', '/Users/a b/x.sock'})

    def profile(self, **changes):
        values = {'root': '/Users/dev/my "app"', 'temporary': '/private/tmp/g/tmp', 'user_temporary': '/private/var/T',
                  'sealed': '/private/tmp/g/seal', 'ports': {5432, 80}, 'unix_sockets': {'/private/var/T/.java_pid1'}}
        return mac.profile(**{**values, **changes})

    def test_denials_of_running_services_come_after_the_loopback_permission(self):
        text = self.profile()
        allowed = text.index('(allow network-outbound (remote tcp "localhost:*"))')
        self.assertLess(text.index('(deny network-outbound (remote ip "*:*"))'), allowed)
        self.assertLess(allowed, text.index('(deny network-outbound (remote tcp "*:80"))'))
        self.assertLess(allowed, text.index('(deny network-outbound (remote tcp "*:5432"))'))
        self.assertLess(text.index('(allow network-outbound (remote unix-socket'),
                        text.index('(deny network-outbound (remote unix-socket (literal "/private/var/T/.java_pid1")))'))
        self.assertIn('(subpath "/Users/dev/my \\"app\\"")', text)
        for service in ('launchd', 'launchservicesd', 'nsurlsessiond', 'trustd', 'dnssd'):
            self.assertNotIn(service, text)

    def test_the_printing_service_may_start_during_a_check(self):
        self.assertIn(631, mac.ON_DEMAND_PORTS)
        watcher = mac.Watcher(self.Members(), mac.ON_DEMAND_PORTS)
        with patch.object(mac, 'tcp_table', return_value=self.HEADER + self.row('127.0.0.1.631', '*.*', 'LISTEN', 'cupsd:9')):
            watcher.inspect()
        self.assertEqual(watcher.foreign, set())

    def test_a_path_cannot_add_rules_to_the_profile(self):
        with self.assertRaises(mac.SeatbeltUnavailable):
            self.profile(root='/a\n(allow network*)')

    HEADER = ('Active Internet connections (including servers)\n'
              'Proto Recv-Q Send-Q  Local Address  Foreign Address  (state)  rxbytes txbytes rhiwat shiwat process:pid state options\n')

    @staticmethod
    def row(local, remote, state, owner):
        return 'tcp4 0 0 %s %s %s 10 20 131072 131072 %s 00102 00000008\n' % (local, remote, state, owner)

    def test_the_owner_of_a_connection_is_read_from_old_and_new_netstat(self):
        text = self.HEADER + ''.join(self.row('127.0.0.1.50001', '127.0.0.1.9000', 'TIME_WAIT', owner)
                                     for owner in ('Google Chrome He:812', '812 0', 'a:b:812'))
        self.assertEqual(mac.parse_connections(text), [('127.0.0.1', 50001, '127.0.0.1', 9000, 812)]*3)
        self.assertEqual(mac.parse_connections(self.HEADER + self.row('*.9000', '*.*', 'LISTEN', 'x:812')), [])

    class Members:
        def __init__(self, pids=()): self.pids = pids
        def processes(self): return list(self.pids)
        def contains(self, pid): return pid in self.pids

    def watcher(self, *tables, owned=(), members=()):
        watcher = mac.Watcher(self.Members(members), {1})
        tables = [self.HEADER + ''.join(self.row(*row) for row in table) for table in tables]
        with patch.object(mac, 'tcp_table', side_effect=lambda: tables.pop(0) if len(tables) > 1 else tables[0]), \
             patch.object(mac, '_alive', side_effect=lambda pid: pid == 500), \
             patch.object(watcher, '_owned', return_value=set(owned)):
            for _ in range(2):
                watcher.inspect()
        return watcher

    OLD, NEW = ('127.0.0.1.1', '*.*', 'LISTEN', 'db:500'), ('*.9000', '*.*', 'LISTEN', 'editor:500')

    def test_a_port_opened_by_another_program_does_not_stop_a_check(self):
        watcher = self.watcher([self.OLD, self.NEW])
        self.assertEqual((watcher.found, watcher.foreign, watcher.unattributed), (None, {9000}, set()))
        for name, watcher in (('already denied', self.watcher([self.OLD])),
                              ('opened by the check', self.watcher([self.NEW], owned={('*', 9000)})),
                              ('closed at once', self.watcher([self.NEW], [self.OLD]))):
            with self.subTest(name):
                self.assertEqual((watcher.found, watcher.foreign), (None, set()))

    def test_only_a_connection_of_the_check_itself_stops_it(self):
        def connected(pid, state='TIME_WAIT', port=9000):
            return self.watcher([self.NEW, ('127.0.0.1.50001', '127.0.0.1.%d' % port, state, 'node:%d' % pid)], members=[700])
        self.assertEqual(connected(700).found, 9000)
        self.assertEqual(connected(700, 'ESTABLISHED').found, 9000)
        self.assertIsNone(connected(700, port=9001).found)
        other = connected(500)
        self.assertEqual((other.found, other.unattributed), (None, set()))

    def test_a_connection_nobody_can_be_named_for_is_reported(self):
        gone = self.watcher([self.NEW, ('127.0.0.1.50001', '127.0.0.1.9000', 'TIME_WAIT', 'curl:600')], members=[700])
        service_side = self.watcher([self.NEW, ('127.0.0.1.9000', '127.0.0.1.50001', 'TIME_WAIT', 'editor:500')], members=[700])
        for watcher in (gone, service_side):
            self.assertEqual((watcher.found, watcher.unattributed), (None, {9000}))

    def test_worker_result_is_never_enforced_after_a_boundary_failure(self):
        class Current:
            boundary = {}
            def environment(self, inherited): return {}
            def execute(self, *args, **kwargs): raise self.failure
        for failure, code in ((mac.LocalServiceReached('port 9000'), 'LOCAL_SERVICE_REACHED'),
                              (mac.SeatbeltUnavailable('not stopped'), 'NETWORK_ISOLATION_UNAVAILABLE'),
                              (InterruptedError(), 'VERIFICATION_CANCELLED'),
                              (subprocess.TimeoutExpired('x', 1), 'NETWORK_ISOLATION_UNAVAILABLE')):
            current = Current()
            current.failure = failure
            with self.subTest(code=code), patch.object(mac, 'session') as session:
                session.return_value.__enter__.return_value = current
                session.return_value.__exit__.return_value = False
                result = network_isolation._run_macos_worker('backend', '.', '.', {}, 5, None, None)
            self.assertEqual((result['status'], result['reason_code']), ('blocked', code))
            self.assertIsNone(result['network_enforced'])

    def test_scoped_docker_is_refused_before_docker_is_contacted(self):
        with patch.object(network_isolation.sys, 'platform', 'darwin'), patch('docker_gateway.session') as docker, \
             patch.object(network_isolation, '_run_macos_worker') as worker:
            result = network_isolation.run_worker('backend', '.', '.', options={}, timeout=5, allow_docker=True)
        self.assertEqual((result['status'], result['reason_code']), ('blocked', 'DOCKER_FIXTURE_UNAVAILABLE'))
        self.assertIs(result['network_enforced'], False)
        docker.assert_not_called()
        worker.assert_not_called()


@unittest.skipUnless(sys.platform == 'darwin', 'Real macOS sandbox')
class RealBoundaryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()

    def execute(self, source, *args, timeout=40, during=None, cancel=None):
        script = self.root/'check.py'
        script.write_text(source, encoding='utf-8')
        with mac.session(self.root) as current:
            self.current = current
            if during:
                threading.Thread(target=during, daemon=True).start()
            return current.execute([sys.executable, '-I', str(script), *map(str, args)], cwd=self.root,
                                   env=current.environment(os.environ), timeout=timeout, cancel=cancel)

    def test_this_mac_passes_its_own_boundary_test(self):
        self.assertIsNone(mac.unavailable_reason())

    def test_boundary_test_fails_outside_the_sandbox(self):
        with mac.session(self.root) as current, self.assertRaises(mac.SeatbeltUnavailable):
            mac.prove_boundary(current.boundary)

    def test_child_and_grandchild_reach_only_the_services_of_the_check(self):
        from test_network_isolation import host_address
        address = host_address()
        unix_path = self.root/'host.sock'
        with socket.create_server(('127.0.0.1', 0)) as four, \
             socket.create_server(('::1', 0), family=socket.AF_INET6) as six, \
             socket.create_server((address, 0)) as outer, socket.socket(socket.AF_UNIX) as unix, \
             socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp:
            unix.bind(str(unix_path))
            unix.listen()
            udp.bind(('127.0.0.1', 0))
            targets = [[2, 1, ['127.0.0.1', four.getsockname()[1]]], [30, 1, ['::1', six.getsockname()[1]]],
                       [2, 1, ['0.0.0.0', four.getsockname()[1]]], [30, 1, ['::ffff:127.0.0.1', four.getsockname()[1]]],
                       [2, 1, [address, outer.getsockname()[1]]], [1, 1, str(unix_path)],
                       [2, 2, ['127.0.0.1', udp.getsockname()[1]]], [2, 2, ['224.0.0.251', 5353]],
                       [1, 1, '/var/run/mDNSResponder']]
            for family, kind, target in targets[:2] + targets[4:7]:  # They are reachable without the sandbox.
                with socket.socket(family, kind) as client:
                    client.settimeout(2)
                    client.connect(tuple(target) if isinstance(target, list) else target)
                    if kind == 2:
                        client.send(b'control')
            for server in (four, six, outer, unix):
                server.accept()[0].close()
            self.assertEqual(udp.recv(20), b'control')
            result = self.execute('''
import json, socket, subprocess, sys
opened = []
for family, kind, target in json.loads(sys.argv[1]):
    with socket.socket(family, kind) as client:
        client.settimeout(2)
        try:
            client.connect(tuple(target) if isinstance(target, list) else target)
            if kind == 2: client.send(b'x')
        except PermissionError: continue
        except OSError as error: opened.append([target, str(error)]); continue
        opened.append(target)
try: opened.append(socket.getaddrinfo('example.com', 443)[0][4])
except socket.gaierror: pass
for bind, connect, family in (('127.0.0.1', '127.0.0.1', 2), ('0.0.0.0', '127.0.0.1', 2), ('::1', '::1', 30), ('::', '::1', 30)):
    with socket.socket(family) as server:
        server.bind((bind, 0)); server.listen()
        socket.create_connection((connect, server.getsockname()[1]), 3).close()
print(json.dumps(opened))
if len(sys.argv) < 3:
    sys.exit(subprocess.run([sys.executable, '-I', __file__, sys.argv[1], 'child']).returncode)
''', json.dumps(targets))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.split(), ['[]', '[]'])
            for server in (four, six, outer, unix, udp):
                server.settimeout(.1)
                with self.assertRaises(socket.timeout):
                    server.recv(10) if server is udp else server.accept()

    def test_system_services_cannot_start_a_program_outside(self):
        marker = self.root/'outside'
        result = self.execute('''
import subprocess, sys, uuid
marker, label = sys.argv[1], 'gaston.test.' + uuid.uuid4().hex
for command in (['/bin/launchctl', 'submit', '-l', label, '--', '/usr/bin/touch', marker],
                ['/usr/bin/open', '-g', '-a', 'TextEdit'],
                ['/usr/bin/osascript', '-e', 'tell application "Finder" to activate'],
                ['/usr/bin/sandbox-exec', '-p', '(version 1)(allow default)', '/usr/bin/true']):
    code = subprocess.run(command, capture_output=True, timeout=20).returncode
    print(command[0], code)
    assert code, command
''', marker)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        time.sleep(.5)
        self.assertFalse(marker.exists())

    DETACHED = '''
import os, signal, sys, time
for _ in range(3):
    if os.fork() == 0:
        os.setsid()
        if os.fork() == 0:
            signal.signal(signal.SIGTERM, signal.SIG_IGN)
            os.environ.clear()
            print(os.getpid(), flush=True)
            os.closerange(0, 64)
            time.sleep(300)
        os._exit(0)
time.sleep(float(sys.argv[1]))
'''

    def assert_gone(self, pids):
        self.assertEqual(len(pids), 3)
        for pid in pids:
            with self.assertRaises(ProcessLookupError):
                os.kill(int(pid), 0)

    def test_detached_processes_are_stopped_and_unrelated_ones_are_not(self):
        with subprocess.Popen(['/bin/sleep', '60']) as unrelated, \
             subprocess.Popen(['/usr/bin/sandbox-exec', '-p', '(version 1)(allow default)(deny file-read* (subpath "/private/tmp"))',
                               '/bin/sleep', '60']) as other_sandbox:
            try:
                result = self.execute(self.DETACHED, 1)
                self.assert_gone(result.stdout.split())
                self.assertIsNone(unrelated.poll())
                self.assertIsNone(other_sandbox.poll())
            finally:
                unrelated.kill()
                other_sandbox.kill()

    def test_timeout_and_cancellation_stop_everything(self):
        source = self.DETACHED.replace("print(os.getpid(), flush=True)", "open('pid-%d' % os.getpid(), 'w').close()")
        with self.assertRaises(subprocess.TimeoutExpired):
            self.execute(source, 60, timeout=2)
        self.assert_gone([path.name[4:] for path in self.root.glob('pid-*')])
        for path in self.root.glob('pid-*'):
            path.unlink()
        cancel = threading.Event()
        with self.assertRaises(InterruptedError):
            self.execute(source, 60, cancel=cancel, during=lambda: (time.sleep(2), cancel.set()))
        self.assert_gone([path.name[4:] for path in self.root.glob('pid-*')])

    def later_service(self, close_first=False, hold=0):
        """A program that starts a service after the check began."""
        def serve():
            time.sleep(1)
            server = socket.create_server(('127.0.0.1', 0))
            self.addCleanup(server.close)
            self.port = server.getsockname()[1]
            (self.root/'port.new').write_text(str(self.port))
            (self.root/'port.new').rename(self.root/'port')
            while True:
                try:
                    client = server.accept()[0]
                except OSError:
                    return
                time.sleep(hold)
                if not close_first:
                    client.recv(1)
                client.close()
        return serve

    FIND = '''
import os, socket, subprocess, sys, time
while not os.path.exists('port'): time.sleep(.05)
port = int(open('port').read())
'''

    def test_a_service_started_by_somebody_else_does_not_stop_the_check(self):
        serve = self.later_service()
        def during():
            threading.Thread(target=serve, daemon=True).start()
            while not (self.root/'port').exists():
                time.sleep(.05)
            for _ in range(5):  # Its own users do not matter either.
                socket.create_connection(('127.0.0.1', self.port)).close()
                time.sleep(.2)
        result = self.execute(self.FIND + "time.sleep(3); print('done')", during=during)
        self.assertEqual(result.stdout.strip(), 'done', result.stderr)
        self.assertEqual(self.current.foreign_ports, [self.port])
        self.assertEqual(self.current.unattributed_ports, [])

    def test_the_check_is_stopped_when_it_connects_to_such_a_service(self):
        connect = "socket.create_connection(('127.0.0.1', port)).close()"
        for name, source in (('connection closed at once', connect + "; time.sleep(20)"),
                             ('last action of the check', connect),
                             ('open connection', "c = socket.create_connection(('127.0.0.1', port)); time.sleep(20)")):
            with self.subTest(name), self.assertRaisesRegex(mac.LocalServiceReached, 'another program opened during'):
                (self.root/'port').unlink(missing_ok=True)
                self.execute(self.FIND + source, during=self.later_service())

    def test_an_on_demand_system_service_neither_stops_the_check_nor_is_reachable(self):
        with socket.socket() as service:
            service.bind(('127.0.0.1', 0))  # Reserved, but not listening until the check runs.
            port = service.getsockname()[1]
            with patch.object(mac, 'ON_DEMAND_PORTS', frozenset({port})):
                result = self.execute('''
import socket, sys, time
time.sleep(3)
try: socket.create_connection(('127.0.0.1', int(sys.argv[1])), 2)
except PermissionError: print('denied')
''', port, during=lambda: (time.sleep(1), service.listen()))
            self.assertEqual(result.stdout.strip(), 'denied', result.stderr)
            socket.create_connection(('127.0.0.1', port), 2).close()  # It was listening all along.

    def test_a_service_of_the_check_itself_does_not(self):
        result = self.execute('''
import socket, time
servers = [socket.create_server((name, 0)) for name in ('127.0.0.1', '')]
servers.append(socket.create_server(('::1', 0), family=socket.AF_INET6))
time.sleep(3)
print('done')
''')
        self.assertEqual(result.stdout.strip(), 'done', result.stderr)

    def test_unix_sockets_work_in_the_workspace_and_for_java(self):
        result = self.execute('''
import os, socket, sys
for path in ('project.sock', os.path.join(sys.argv[1], '.java_pid%d' % os.getpid())):
    with socket.socket(socket.AF_UNIX) as server, socket.socket(socket.AF_UNIX) as client:
        server.bind(path); server.listen()
        try: client.connect(path)
        finally: os.unlink(path)
try: socket.socket(socket.AF_UNIX).bind(os.path.join(sys.argv[1], 'gaston-other.sock'))
except PermissionError: print('done')
''', mac.user_temporary_directory())
        self.assertEqual((result.returncode, result.stdout.strip()), (0, 'done'), result.stderr)

    def test_private_files_are_removed(self):
        self.execute('')
        self.assertFalse(self.current.directory.exists())

    def test_real_java_serves_connects_and_attaches(self):
        home = os.environ.get('JAVA_HOME')
        if not home or not shutil.which('jcmd', path=home + '/bin'):
            self.skipTest('Requires a JDK in JAVA_HOME')
        source = self.root/'Probe.java'
        source.write_text('''
import com.sun.net.httpserver.HttpServer; import java.net.*; import java.net.http.*;
public class Probe { public static void main(String[] args) throws Exception {
  var server = HttpServer.create(new InetSocketAddress(0), 0);
  server.createContext("/", e -> { e.sendResponseHeaders(200, 2); e.getResponseBody().write("ok".getBytes()); e.close(); });
  server.start();
  try {
    var uri = URI.create("http://localhost:" + server.getAddress().getPort() + "/");
    System.out.println(HttpClient.newHttpClient().send(HttpRequest.newBuilder(uri).build(), HttpResponse.BodyHandlers.ofString()).body());
    InetAddress.getLocalHost();
    var attach = new ProcessBuilder(args[0] + "/bin/jcmd", "" + ProcessHandle.current().pid(), "VM.version").inheritIO().start();
    System.out.println("attach " + attach.waitFor());
    try { InetAddress.getByName("example.com"); System.out.println("resolved"); } catch (UnknownHostException expected) { }
  } finally { server.stop(0); }
} }''', encoding='utf-8')
        result = self.execute('''
import os, subprocess, sys
sys.exit(subprocess.run([sys.argv[1] + '/bin/java', sys.argv[2], sys.argv[1]],
    env={**os.environ, 'JAVA_TOOL_OPTIONS': os.environ['GASTON_WORKER_JAVA_OPTIONS']}).returncode)
''', home, source)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn('ok\n', result.stdout)
        self.assertIn('attach 0', result.stdout, result.stderr)
        self.assertNotIn('resolved', result.stdout)


if __name__ == '__main__':
    unittest.main()
