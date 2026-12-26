"""Which conversation a running Claude Code or Codex process has open.

Read-only evidence the CLIs keep themselves, used to tell an unrelated session
from the one Gaston drives. None means unknown and is never proof of absence.
Prompts and transcripts are not read.
"""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import uuid

_ROLLOUT = re.compile(r'rollout-[^/\\]*-([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\.jsonl$')
_STATE = re.compile(r'[/\\]state_\d+\.sqlite$')
_CLAUDE_SERVICE_FLAGS = ('--bg-pty-host', '--bg-spare')


def _started_after_birth(record, start) -> bool:
    """A record left by an earlier process with the same PID predates this one."""
    if platform.system() == 'Linux':
        return bool(start) and str(record.get('procStart')) == str(start)
    try:
        born = (int(start) / 1_000_000 if str(start).isdigit()
                else dt.datetime.strptime(' '.join(str(start).split()), '%a %b %d %H:%M:%S %Y').timestamp())
        # ps reports whole seconds; Claude writes milliseconds after starting.
        return record['startedAt'] / 1000 >= born - 1
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def claude_conversation(pid, start, *, home=None) -> set[str] | None:
    """Claude Code keeps sessions/<pid>.json current across /resume and /clear."""
    base = Path(home or os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()/'.claude')
    try:
        with (base/'sessions'/f'{pid}.json').open('rb') as stream:
            record = json.loads(stream.read(65536))
        if record.get('pid') != pid or not _started_after_birth(record, start):
            return None
        return {str(uuid.UUID(record['sessionId']))}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def codex_conversations(pid) -> set[str] | None:
    """Codex holds the rollout file of every conversation it has loaded open.

    Without one, only its open state database proves that this process keeps
    conversations itself. A terminal attached to the shared service has neither.
    """
    system = platform.system()
    try:
        if system == 'Linux':
            names = []
            for entry in Path(f'/proc/{pid}/fd').iterdir():
                try:
                    names.append(os.readlink(entry))
                except FileNotFoundError:
                    continue
        elif system == 'Darwin':
            listed = subprocess.run(['/usr/sbin/lsof', '-a', '-p', str(pid), '-Fn'], text=True,
                                    capture_output=True, timeout=5)
            names = [line[1:] for line in listed.stdout.splitlines() if line.startswith('n')]
        else:
            return None  # Windows does not list another process's files reliably.
    except (OSError, subprocess.SubprocessError):
        return None
    found = {match.group(1) for name in names if (match := _ROLLOUT.search(name))}
    return found if found or any(_STATE.search(name) for name in names) else None


def claude_service(argv) -> bool:
    """Claude's background supervisor and its idle workers hold no conversation.

    A worker that took a conversation has a session record, which wins over this.
    """
    return argv[1:3] == ['daemon', 'run'] or argv[1:2] == ['mcp'] or any(
        flag in argv[1:3] for flag in _CLAUDE_SERVICE_FLAGS)
