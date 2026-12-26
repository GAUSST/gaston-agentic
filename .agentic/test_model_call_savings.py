"""Guards for work that must not cost extra model calls or repeated context."""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import textwrap
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import backend_runner
import code_quality
import codex_launch
import eng
import orchestration as orch
import session_store
import task_runtime
import test_v36
import verification_mcp as vm

SESSION = '01a2b077-426d-7b61-9aa5-666f7415e280'


def probe(version):
    return {'exit_code': 0, 'stdout': f'codex-cli {version}\n'}


class CodexWaitTests(unittest.TestCase):
    def setUp(self):
        codex_launch.codex_version.cache_clear()
        self.addCleanup(codex_launch.codex_version.cache_clear)

    def test_one_script_cell_outlasts_the_whole_builder_wait(self):
        with patch.object(codex_launch, '_run_codex_probe', return_value=probe('0.180.0')):
            args = codex_launch.builder_wait_args('/project')
        self.assertEqual(args[0], '-c')
        name, value = args[1].split('=')
        self.assertEqual(name, 'features.code_mode.default_exec_yield_time_ms')
        self.assertGreater(int(value), task_runtime.BUILDER_WAIT_SECONDS * 1000)

    def test_versions_that_would_refuse_the_setting_never_receive_it(self):
        for answer in (probe('0.147.9'), probe('0.130.0'), {'exit_code': 0, 'stdout': 'unknown'},
                       {'exit_code': 1, 'stdout': 'codex-cli 0.180.0'}, {'exit_code': None, 'reason': 'cli_unavailable'}):
            with self.subTest(answer=answer), patch.object(codex_launch, '_run_codex_probe', return_value=answer):
                codex_launch.codex_version.cache_clear()
                self.assertEqual(codex_launch.builder_wait_args('/project'), [])


if __name__ == '__main__':
    unittest.main()
