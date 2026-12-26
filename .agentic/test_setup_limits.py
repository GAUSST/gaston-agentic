"""Setup probes whether isolated checks really run on this machine."""
import subprocess
import unittest
from unittest.mock import patch

import network_isolation as isolation


class IsolationProbeTests(unittest.TestCase):
    def test_macos_reports_the_result_of_its_own_boundary_test(self):
        for reason in (None, 'macOS isolation test failed: x'):
            with patch.object(isolation.sys, 'platform', 'darwin'), \
                 patch('macos_isolation.unavailable_reason', return_value=reason):
                self.assertEqual(isolation.unavailable_reason(), reason)

    def test_other_systems_are_reported_without_running_anything(self):
        with patch.object(isolation.sys, 'platform', 'win32'), \
             patch.object(isolation.subprocess, 'run', side_effect=AssertionError('no probe')):
            self.assertIn('not implemented on this OS', isolation.unavailable_reason())

    @patch.object(isolation.sys, 'platform', 'linux')
    def test_installed_tools_with_a_refusing_kernel_are_not_ready(self):
        refused = subprocess.CompletedProcess([], 1, '', 'unshare: write failed /proc/self/uid_map: Operation not permitted\n')
        with patch.object(isolation, 'isolated_command', return_value=['unshare', '--user', '--', 'x']), \
             patch.object(isolation.subprocess, 'run', return_value=refused) as run:
            self.assertIn('Operation not permitted', isolation.unavailable_reason())
        self.assertEqual(run.call_args.args[0][:3], ['unshare', '--user', '--'])

    @patch.object(isolation.sys, 'platform', 'linux')
    def test_a_working_probe_is_ready(self):
        with patch.object(isolation, 'isolated_command', return_value=['unshare', '--', 'x']), \
             patch.object(isolation.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')):
            self.assertIsNone(isolation.unavailable_reason())


if __name__ == '__main__':
    unittest.main()
