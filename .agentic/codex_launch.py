"""Run Codex Lead conversations without spending model calls on housekeeping."""
from __future__ import annotations

from functools import lru_cache
import re

from model_menu import _run_codex_probe
from task_runtime import MCP_TOOL_TIMEOUT_SECONDS

# Older Codex versions reject the unknown setting and refuse to start at all.
# 0.148.0 is the oldest release checked to accept it.
MINIMUM_VERSION = (0, 148, 0)


@lru_cache(maxsize=4)
def codex_version(cwd) -> tuple[int, ...] | None:
    result = _run_codex_probe(['--version'], cwd=cwd, timeout=15)
    match = re.search(r'(?<!\d)(\d+)\.(\d+)\.(\d+)', result.get('stdout') or '')
    return tuple(map(int, match.groups())) if result.get('exit_code') == 0 and match else None


def supported(cwd) -> bool:
    version = codex_version(cwd)
    return version is not None and version >= MINIMUM_VERSION


def builder_wait_args(cwd) -> list[str]:
    """Keep one Builder wait to one Lead model call.

    Codex runs MCP calls inside a script cell that returns to the model after
    30 seconds by default, then again about every 10 seconds, resending the
    whole conversation each time. Let the cell last as long as the call may.
    The tool timeout and developer interruption still end it earlier.
    """
    if not supported(cwd):
        return []
    return ['-c', f'features.code_mode.default_exec_yield_time_ms={MCP_TOOL_TIMEOUT_SECONDS * 1000}']
