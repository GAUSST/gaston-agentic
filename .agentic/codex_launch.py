"""Start Codex Lead conversations without spending model calls on housekeeping."""
from __future__ import annotations

from contextlib import contextmanager
from functools import lru_cache
import json
import os
import queue
import re
import subprocess
import threading
import time

from model_menu import _run_codex_probe
from task_runtime import MCP_TOOL_TIMEOUT_SECONDS

# Older Codex versions reject the unknown setting and refuse to start at all.
# 0.148.0 is the oldest release checked to accept both features below.
MINIMUM_VERSION = (0, 148, 0)
SESSION_TIMEOUT_SECONDS = 30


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


class _AppServer:
    """Minimal bounded client for the local Codex app-server protocol."""

    def __init__(self, process, deadline):
        self.process, self.deadline, self.next_id = process, deadline, 0
        self.lines = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            for line in self.process.stdout:
                self.lines.put(line)
        except (OSError, ValueError):
            pass
        finally:
            self.lines.put(None)

    def _send(self, message):
        self.process.stdin.write(json.dumps(message) + '\n')
        self.process.stdin.flush()

    def close(self):
        # Closing a pipe that a blocked reader still holds would wait forever.
        self.reader.join(timeout=2)
        for stream in (self.process.stdin, self.process.stdout):
            try:
                if stream is self.process.stdin or not self.reader.is_alive():
                    stream.close()
            except OSError:
                pass

    def notify(self, method):
        self._send({'method': method})

    def call(self, method, params):
        self.next_id += 1
        self._send({'id': self.next_id, 'method': method, 'params': params})
        while True:
            line = self.lines.get(timeout=max(0.01, self.deadline - time.monotonic()))
            if line is None:
                raise RuntimeError('Codex app-server closed early')
            message = json.loads(line)
            # Notifications and server requests are irrelevant to this exchange.
            if not isinstance(message, dict) or message.get('id') != self.next_id or 'method' in message:
                continue
            if not isinstance(message.get('result'), dict):
                raise RuntimeError(f'Codex app-server refused {method}')
            return message['result']


@contextmanager
def _app_server(cwd, env=None):
    """Yield (server, process), or (None, None) when this Codex cannot be asked."""
    from platform_compat import popen_kwargs, prepare_subprocess
    from task_runtime import stop_owned_process
    if not supported(cwd):
        yield None, None
        return
    command, env, shim = prepare_subprocess(['codex', 'app-server'], env)
    if shim:
        yield None, None  # A PowerShell-wrapped .cmd does not forward a live stdin.
        return
    process = server = None
    try:
        process = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True, encoding='utf-8', errors='replace',
                                   **popen_kwargs())
        server = _AppServer(process, time.monotonic() + SESSION_TIMEOUT_SECONDS)
        server.call('initialize', {'clientInfo': {'name': 'gaston', 'version': '1'},
                                   'capabilities': {'experimentalApi': True}})
        server.notify('initialized')
        yield server, process
    finally:
        if process is not None:
            if process.poll() is None:
                stop_owned_process(process, isolated_group=os.name != 'nt')
            if server is not None:
                server.close()


_FAILURES = (OSError, ValueError, RuntimeError, AttributeError, KeyError, TypeError,
             queue.Empty, subprocess.SubprocessError)


def create_session(instructions: str, *, cwd, model='', env=None) -> str | None:
    """Save a new native conversation holding only the role instructions.

    No turn is started, so no model is called. Return None when this Codex
    cannot do it; the caller then uses the ordinary first model turn.
    """
    from token_intelligence import _native_file
    try:
        with _app_server(cwd, env) as (server, process):
            if server is None:
                return None
            started = server.call('thread/start', {'cwd': str(cwd), **({'model': model} if model else {})})
            session_id = (started.get('thread') or {}).get('id')
            server.call('thread/inject_items', {'threadId': session_id, 'items': [
                {'type': 'message', 'role': 'developer', 'content': [{'type': 'input_text', 'text': instructions}]}]})
            # Closing stdin is the normal way to end the server and flush the file.
            process.stdin.close()
            process.wait(timeout=10)
            return session_id if _native_file('codex', session_id) else None
    except _FAILURES:
        return None


def hooks_approved(root, is_gaston_hook) -> bool | None:
    """Ask Codex itself whether it accepts the project's Gaston hooks as they are now.

    Codex approves the exact command, so an update that changes the engine path
    needs a new approval. None means this Codex gave no usable answer.
    """
    try:
        with _app_server(root) as (server, _):
            if server is None:
                return None
            listed = server.call('hooks/list', {'cwds': [str(root)]})
            states = [hook['trustStatus'] for entry in listed['data'] for hook in entry['hooks']
                      if is_gaston_hook(hook.get('command') or '')]
            return all(state == 'trusted' for state in states) if states else None
    except _FAILURES:
        return None
