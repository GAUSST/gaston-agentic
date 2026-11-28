"""Real child-process isolation tests, independent of dependency flags."""
from __future__ import annotations
import os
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

if __name__ == '__main__':
    unittest.main()
