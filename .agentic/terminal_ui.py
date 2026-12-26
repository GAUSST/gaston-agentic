"""Small dependency-free terminal presentation layer for Gaston setup.

ANSI is opt-in for actual terminals and never leaks into redirected output,
NO_COLOR, dumb terminals, or test logs. This module never changes setup state.
"""
from __future__ import annotations
import os
import shutil
import subprocess
import sys
import textwrap
import threading
import time
from contextlib import contextmanager, redirect_stdout
from contextvars import ContextVar

CODES = {'blue': '94', 'green': '32', 'amber': '33', 'red': '31',
         'muted': '90', 'bold': '1'}


def supports_color(stream=None) -> bool:
    stream = sys.stdout if stream is None else stream
    return (not os.environ.get('NO_COLOR') and 'NO_COLOR' not in os.environ
            and os.environ.get('TERM', '') != 'dumb'
            and os.environ.get('CLICOLOR') != '0'
            and bool(getattr(stream, 'isatty', lambda: False)()))


def paint(text, tone: str, *, stream=None) -> str:
    value = str(text)
    if tone not in CODES or not supports_color(stream):
        return value
    return f'\x1b[{CODES[tone]}m{value}\x1b[0m'


@contextmanager
def slow_step(label: str, *, first=3.0, every=15.0, prefix='Still'):
    """Say what is running when a startup step is slow; print nothing when it is quick."""
    done = threading.Event()
    started = time.monotonic()

    def report():
        delay = first
        while not done.wait(delay):
            print(f'  {prefix} {label} ({time.monotonic() - started:.0f}s)...', flush=True)
            delay = every

    reporter = threading.Thread(target=report, daemon=True)
    reporter.start()
    try:
        yield
    finally:
        done.set()
        reporter.join()


SYMBOLS = {'ok': ('✓', '+', 'green'), 'failed': ('✗', 'x', 'red'), 'note': ('!', '!', 'amber'),
           'waiting': ('·', '-', 'muted'), 'running': ('⠹', '*', 'blue')}
SPINNER = '⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏'


def _encodable(text: str, stream=None) -> bool:
    stream = sys.stdout if stream is None else stream
    try:
        text.encode(getattr(stream, 'encoding', None) or 'ascii')
        return True
    except (LookupError, UnicodeEncodeError):
        return False


def symbol(state: str, *, stream=None) -> str:
    """A status mark, in plain ASCII on a console that cannot print the usual one."""
    mark, plain, tone = SYMBOLS[state]
    return paint(mark if _encodable(mark, stream) else plain, tone, stream=stream)


def status_line(state: str, label: str, value: str = '', *, width: int = 18, indent: int = 2) -> None:
    text = f'{label:<{width}} {value}' if value else label
    print(' ' * indent + symbol(state) + ' ' + text, flush=True)


def shorten(names, *, limit: int = 3, more: str = '+{} more') -> str:
    """Name a few entries and count the rest, so a large project stays readable."""
    names = list(names)
    if len(names) <= limit + 1:
        return ', '.join(names)
    return ', '.join([*names[:limit], more.format(len(names) - limit)])


def can_redraw(stream=None) -> bool:
    stream = sys.stdout if stream is None else stream
    if not getattr(stream, 'isatty', lambda: False)() or os.environ.get('TERM') == 'dumb':
        return False
    # The classic Windows console prints cursor codes as text.
    return os.name != 'nt' or bool(os.environ.get('WT_SESSION') or os.environ.get('TERM'))


# Output of external commands goes here while a Checklist step runs.
_COMMAND_LOG: ContextVar = ContextVar('gaston_command_log', default=None)


def command_output() -> dict:
    """subprocess arguments that keep a command's output out of a running checklist."""
    log = _COMMAND_LOG.get()
    if log is None:
        return {}
    log.flush()
    return {'stdout': log, 'stderr': subprocess.STDOUT, 'stdin': subprocess.DEVNULL}


class Checklist:
    """Steps that run without questions: what is done, what runs now, what follows.

    While a step runs, everything it and its commands print goes to the log.
    """

    def __init__(self, labels, log):
        self.rows = [{'label': label, 'state': 'waiting', 'time': None} for label in labels]
        self.log = log
        self.out = sys.stdout
        size = shutil.get_terminal_size(fallback=(90, 24))
        self.columns = size.columns
        self.redraw = can_redraw(self.out) and len(self.rows) + 2 < size.lines
        self.frame = 0
        self.width = min(max((len(row['label']) for row in self.rows), default=0) + 2, max(20, size.columns - 14))
        if self.redraw:
            self._write(''.join(self._text(row) + '\n' for row in self.rows))

    def _write(self, text):
        self.out.write(text)
        self.out.flush()

    def _text(self, row):
        mark = symbol(row['state'], stream=self.out)
        if row['state'] == 'running' and _encodable(SPINNER, self.out):
            mark = paint(SPINNER[self.frame % len(SPINNER)], 'blue', stream=self.out)
        elapsed = f"{row['time']:>4.0f}s" if row['time'] is not None and row['time'] >= 1 else ''
        return f"  {mark} {row['label'][:self.width]:<{self.width}} {elapsed}".rstrip()

    def _paint(self):
        self._write(f'\x1b[{len(self.rows)}A' + ''.join('\r\x1b[2K' + self._text(row) + '\n' for row in self.rows))

    def run(self, index: int, work):
        """Run one step. work() returns None when it succeeded, else a reason."""
        row, done, started = self.rows[index], threading.Event(), time.monotonic()
        row.update(state='running', time=0)

        def animate():
            while not done.wait(.12 if self.redraw else 15):
                row['time'] = time.monotonic() - started
                if self.redraw:
                    self.frame += 1
                    self._paint()
                else:
                    self._write(self._text(row) + '\n')

        painter = threading.Thread(target=animate, daemon=True)
        painter.start()
        token = _COMMAND_LOG.set(self.log)
        reason = 'interrupted'
        try:
            print(f'\n== {row["label"]}', file=self.log, flush=True)
            with redirect_stdout(self.log):
                reason = work()
            return reason
        finally:
            _COMMAND_LOG.reset(token)
            self.log.flush()
            done.set()
            painter.join()
            row.update(state='failed' if reason else 'ok', time=time.monotonic() - started)
            self._paint() if self.redraw else self._write(self._text(row) + '\n')


@contextmanager
def busy(label: str):
    """Name a check before it starts and clear the line when its result can be printed."""
    if not can_redraw():
        from setup_i18n import CURRENT_LANGUAGE
        prefix = 'Toujours en cours :' if CURRENT_LANGUAGE.get() == 'fr' else 'Still'
        with slow_step(label[:1].lower() + label[1:], prefix=prefix):
            yield
        return
    out, done, started = sys.stdout, threading.Event(), time.monotonic()
    label = label[:max(10, shutil.get_terminal_size(fallback=(90, 24)).columns - 12)]

    def animate():
        frame = 0
        while True:
            mark = SPINNER[frame % len(SPINNER)] if _encodable(SPINNER, out) else '*'
            elapsed = time.monotonic() - started
            out.write('\r\x1b[2K  ' + paint(mark, 'blue', stream=out) + ' ' + label + (f'  {elapsed:.0f}s' if elapsed >= 1 else ''))
            out.flush()
            frame += 1
            if done.wait(.12):
                break
        out.write('\r\x1b[2K')
        out.flush()

    painter = threading.Thread(target=animate, daemon=True)
    painter.start()
    try:
        yield
    finally:
        done.set()
        painter.join()


def section(label: str, *, indent=2) -> None:
    print(' ' * indent + paint(label, 'blue'))


def heading_line(title: str, detail: str = '') -> None:
    print(paint(title, 'bold') + ('  ' + paint(detail, 'muted') if detail else ''), flush=True)


def result(label: str, status: str, *, detail: str = '', indent: int = 4) -> None:
    """Consistent machine-readable state labels, independently of ANSI color."""
    tone = {'OK': 'green', 'READY': 'green', 'MISSING': 'red',
            'FAILED': 'red', 'ERROR': 'red', 'WARNING': 'amber',
            'TIMEOUT': 'amber', 'SKIPPED': 'muted', 'INFO': 'muted',
            'OPTIONAL': 'muted', 'DEFERRED': 'muted'}.get(status, 'muted')
    prefix = paint(f'{status:<8}', tone)
    print(' ' * indent + prefix + '  ' + str(label))
    if detail:
        note(detail, indent=indent + 10, tone='muted' if status in ('INFO', 'OPTIONAL','SKIPPED') else None)


def note(message: str, *, indent: int = 4, tone: str | None = 'muted') -> None:
    """Wrap explanatory notes; never truncate useful failure information."""
    width = max(38, min(104, shutil.get_terminal_size(fallback=(90, 24)).columns) - indent)
    paragraphs = str(message).splitlines() or ['']
    for paragraph in paragraphs:
        for line in textwrap.wrap(paragraph, width=width, break_long_words=False,
                                  break_on_hyphens=False) or ['']:
            print(' ' * indent + (paint(line, tone) if tone else line))


def prompt_label(question: str, *, default: str | None = None) -> str:
    """Color only the question; never hide or obscure the explicit default."""
    if default:
        first, sep, tail = question.partition(default)
        if sep:
            return paint(first, 'blue') + paint(sep + tail, 'muted')
    return paint(question, 'blue')


def _terminal_mode_restorer(fd):
    """Capture actual host modes, not guessed terminal defaults."""
    if os.name != 'nt':
        import termios
        saved = termios.tcgetattr(fd)
        return lambda: termios.tcsetattr(fd, termios.TCSANOW, saved)

    import ctypes
    from ctypes import wintypes
    import msvcrt
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetConsoleMode.restype = wintypes.BOOL
    kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.SetConsoleMode.restype = wintypes.BOOL
    handle = msvcrt.get_osfhandle(fd)
    mode = wintypes.DWORD()
    if not kernel.GetConsoleMode(handle, ctypes.byref(mode)):
        # Redirected streams and emulated terminals have no native console
        # mode to snapshot. The provider's normal shutdown remains essential.
        return None

    def restore():
        if not kernel.SetConsoleMode(handle, mode):
            raise ctypes.WinError(ctypes.get_last_error())
    return restore


@contextmanager
def preserve_terminal_modes():
    """Restore the caller's actual TTY/console modes after a native UI."""
    restorers = []
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if not getattr(stream, 'isatty', lambda: False)():
            continue
        try:
            fd = stream.fileno()
        except (AttributeError, OSError, ValueError):
            continue
        restore = _terminal_mode_restorer(fd)
        if restore is not None:
            restorers.append(restore)
    sys.stdout.flush()
    try:
        yield
    finally:
        errors = []
        for restore in reversed(restorers):
            try:
                restore()
            except Exception as exc:
                errors.append(exc)
        if errors:
            # Do not continue setup and claim readiness if we cannot restore
            # the console. Preserve the existing progress for another init.
            raise RuntimeError('Native terminal modes could not be restored; reopen the terminal and run dev init.') from errors[0]
