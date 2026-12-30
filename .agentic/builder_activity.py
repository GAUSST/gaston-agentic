"""Say in a few words what a running Builder is doing, from its own event log."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

import orchestration as orch

MAX_TEXT = 60
# `/bin/bash -lc '…'` and `powershell.exe -Command '…'`, as Codex logs commands.
SHELL_WRAPPER = re.compile(r'''^\s*(?:"[^"]*"|\S+)\s+(?:-l?c|-(?:NoProfile\s+-)?Command)\s+(['"])(.*)\1\s*$''', re.I | re.S)
# Values set in front of a command can be secrets, and never say what it does.
LEADING_VALUES = re.compile(r'''^\s*(?:export\s+)?[A-Za-z_]\w*=(?:"[^"]*"|'[^']*'|[^\s;&]*)(?:\s*(?:&&|;))?\s*''')
CLAUDE_EDITS = ('Edit', 'Write', 'MultiEdit', 'NotebookEdit')
CLAUDE_READS = ('Read', 'Grep', 'Glob')


def _short(text: str) -> str:
    text = ' '.join(text.split())
    return text if len(text) <= MAX_TEXT else text[:MAX_TEXT - 1].rstrip() + '…'


def _command(value) -> str | None:
    if not isinstance(value, str):
        return None
    wrapped = SHELL_WRAPPER.match(value)
    text = wrapped[2] if wrapped else value
    while (match := LEADING_VALUES.match(text)) and match.end():
        text = text[match.end():]
    text = _short(text)
    return 'running ' + text if text else None


def edited_paths(folder: Path, *, since: float = 0) -> set[str]:
    """Every file this task's logs show being edited with a provider's edit tool."""
    found = set()
    for log in Path(folder).glob('build*.log'):
        try:
            if log.is_symlink() or log.stat().st_mtime < since:
                continue
            reader = Activity(folder)
            reader.read(log)
        except OSError:
            continue
        found |= reader.changed
    return found


class Activity:
    """Follow the newest log of one task; each call reads only what was added."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.log = None
        self.position = 0
        self.changed = set()
        self.latest = None

    def describe(self, stage: str) -> str:
        """Describe the current action, or repeat the stage when nothing is known."""
        waiting = orch.read_record(self.folder / 'activity.json').get('text')
        if isinstance(waiting, str) and waiting:
            return waiting
        if stage != 'implementing':
            return stage
        try:
            self._read()
        except OSError:
            pass
        count = len(self.changed)
        files = f'{count} file{"" if count == 1 else "s"} changed so far' if count else ''
        return ', '.join(x for x in (self.latest or stage, files) if x)

    def _read(self):
        logs = [p for pattern in ('build*.log', 'report-build*.log') for p in self.folder.glob(pattern)]
        if not logs:
            return
        newest = max(logs, key=lambda p: p.stat().st_mtime_ns)
        if newest != self.log or newest.stat().st_size < self.position:
            self.log, self.position, self.latest = newest, 0, None
            self.changed.clear()
        self.read(newest)

    def read(self, log: Path):
        with log.open('rb') as stream:
            stream.seek(self.position)
            for raw in stream:
                if not raw.endswith(b'\n'):
                    break  # Still being written; read it whole next time.
                self.position += len(raw)
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    self._codex(event)
                    self._claude(event)

    def _path(self, value) -> str | None:
        if not isinstance(value, str) or not value:
            return None
        # The task folder is <project>/<state>/runs/<task>.
        root = self.folder.resolve().parents[2]
        try:
            return Path(os.path.relpath(Path(value).resolve(), root)).as_posix() if Path(value).is_absolute() else Path(value).as_posix()
        except (OSError, ValueError):
            return Path(value).name

    def _edited(self, values):
        paths = [p for p in map(self._path, values) if p]
        self.changed.update(paths)
        if paths:
            self.latest = 'editing ' + _short(paths[-1])

    def _codex(self, event):
        item = event.get('item')
        if event.get('type') not in ('item.started', 'item.completed') or not isinstance(item, dict):
            return
        kind = item.get('type')
        if kind == 'file_change':
            changes = item.get('changes')
            if event['type'] == 'item.completed' and item.get('status') not in ('failed', 'declined'):
                self._edited([c.get('path') for c in changes if isinstance(c, dict)] if isinstance(changes, list) else [])
        elif event['type'] == 'item.started':
            if kind == 'command_execution':
                self.latest = _command(item.get('command')) or self.latest
            elif kind == 'web_search':
                self.latest = 'searching the web'
            elif kind == 'mcp_tool_call':
                self.latest = 'using ' + _short(str(item.get('tool') or 'a tool'))

    def _claude(self, event):
        message = event.get('message')
        if event.get('type') != 'assistant' or not isinstance(message, dict) or not isinstance(message.get('content'), list):
            return
        for block in message['content']:
            if not isinstance(block, dict) or block.get('type') != 'tool_use':
                continue
            name = str(block.get('name') or 'a tool')
            given = block.get('input') if isinstance(block.get('input'), dict) else {}
            if name in CLAUDE_EDITS:
                self._edited([given.get('file_path') or given.get('notebook_path')])
            elif name in CLAUDE_READS:
                target = self._path(given.get('file_path'))
                self.latest = 'reading ' + _short(target) if target else 'searching the code'
            elif name in ('Bash', 'PowerShell'):
                self.latest = _command(given.get('command')) or self.latest
            elif name in ('WebSearch', 'WebFetch'):
                self.latest = 'searching the web'
            elif name == 'StructuredOutput':
                self.latest = 'writing its report'
            else:
                self.latest = 'using ' + _short(name.rsplit('__', 1)[-1])
