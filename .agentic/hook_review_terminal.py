"""Foreground-only native Codex review terminal handoff on Linux.

Never send consent, prompts, slash commands or process termination signals.
The only synthetic input is the native empty-composer quit shortcut, with the
second press conditional on the actual quit reminder. All unknown states leave
the user in the native UI. No terminal bytes are persisted.
"""
from __future__ import annotations
import os
import re
import sys
import time

_CSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
_OSC = re.compile(r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)')
_ESC = re.compile(r'\x1b[()][A-Za-z0-9]|\x1b[@-_]')
_QUIT = re.compile(r'(?:⌃d|ctrl\s*\+\s*d|\^d)\s+again to quit',re.I)


def _text(data):
    text=data.decode('utf-8','replace')
    return _ESC.sub('',_CSI.sub('',_OSC.sub('',text)))


class NativeReviewExit:
    """Conservative one-shot state machine; trust evidence is read-only."""

    def __init__(self, initial_digest):
        self.initial_digest=initial_digest
        self.raw=b''
        self.review_seen=False
        self.input_seen=False
        self.composer_seen=False
        self.disabled=False
        self.first_at=None
        self.second_sent=False
        self.last_input=None

    def input(self, data, now):
        if not data:
            return
        if self.composer_seen or self.first_at is not None:
            # The human has taken over the chat. Never close it automatically.
            self.disabled=True
        if self.review_seen:
            self.input_seen=True
            self.last_input=now
            self.raw=b''

    def output(self, data):
        self.raw=(self.raw+data)[-65536:]
        plain=_text(self.raw)
        if not self.review_seen and 'Hooks need review' in plain and 'Trust all and continue' in plain:
            self.review_seen=True
        if self.review_seen and self.input_seen and 'Ask Codex to do anything' in plain and 'for shortcuts' in plain:
            self.composer_seen=True

    def next_key(self, now, snapshot, declaration_matches):
        if self.disabled or self.second_sent or not declaration_matches:
            return None
        digest=snapshot.get('record_digest')
        if snapshot.get('status')!='trust_recorded' or not digest or digest==self.initial_digest:
            return None
        if self.first_at is not None:
            if now-self.first_at>1.5:
                self.disabled=True
                return None
            if _QUIT.search(_text(self.raw)):
                self.second_sent=True
                return b'\x04'
            return None
        if (self.review_seen and self.input_seen and self.composer_seen
                and self.last_input is not None and now-self.last_input>=0.35):
            self.first_at=now
            self.raw=b''
            return b'\x04'
        return None


def available():
    return sys.platform=='linux' and sys.stdin.isatty() and sys.stdout.isatty() and sys.stderr.isatty()


def _write_all(fd, data):
    while data:
        size=os.write(fd,data)
        data=data[size:]


def run_native_review(command, *, cwd, env, snapshot, declaration_matches,
                      input_fd=None, output_fd=None):
    """Relay the human's real terminal to a private, foreground review PTY.

    The child owns its controlling terminal and is not a shared daemon or an
    enrolled chat. Wait for normal exit; on an external interruption closing
    the private PTY gives only its own terminal session the normal hangup.
    """
    import errno
    import fcntl
    import pty
    import select
    import termios
    import tty
    input_fd=sys.stdin.fileno() if input_fd is None else input_fd
    output_fd=sys.stdout.fileno() if output_fd is None else output_fd
    if not os.isatty(input_fd) or not os.isatty(output_fd):
        raise RuntimeError('Native review requires a real terminal')
    saved=termios.tcgetattr(input_fd)
    size=fcntl.ioctl(input_fd,termios.TIOCGWINSZ,b'\0'*8)
    state=NativeReviewExit(snapshot().get('record_digest'))
    sys.stdout.flush()
    sys.stderr.flush()
    pid,master=pty.fork()
    if pid==0:
        try:
            termios.tcsetattr(0,termios.TCSANOW,saved)
            fcntl.ioctl(0,termios.TIOCSWINSZ,size)
            os.chdir(cwd)
            os.execvpe(command[0],command,os.environ if env is None else env)
        except BaseException:
            os._exit(127)
    normal=False
    wait_status=None
    try:
        tty.setraw(input_fd)
        while True:
            current=fcntl.ioctl(input_fd,termios.TIOCGWINSZ,b'\0'*8)
            if current!=size:
                size=current
                fcntl.ioctl(master,termios.TIOCSWINSZ,size)
            ready,_,_=select.select([input_fd,master],[],[],0.1)
            # Prioritize real input over any automatic quit.
            if input_fd in ready:
                data=os.read(input_fd,65536)
                if not data:
                    break
                state.input(data,time.monotonic())
                _write_all(master,data)
            if master in ready:
                try:
                    data=os.read(master,65536)
                except OSError as exc:
                    if exc.errno!=errno.EIO:
                        raise
                    data=b''
                if not data:
                    normal=True
                    break
                _write_all(output_fd,data)
                state.output(data)
            if state.review_seen and state.input_seen and not state.disabled and not state.second_sent:
                key=state.next_key(time.monotonic(),snapshot(),declaration_matches())
                if key:
                    # A human key may have arrived during the read-only check.
                    pending,_,_=select.select([input_fd],[],[],0)
                    if pending:
                        state.disabled=True
                    else:
                        _write_all(master,key)
    finally:
        try:
            termios.tcsetattr(input_fd,termios.TCSANOW,saved)
        finally:
            os.close(master)
            if normal:
                _,wait_status=os.waitpid(pid,0)
            else:
                # Never force a process to exit and never claim readiness on
                # interrupted terminal ownership. Bound the cleanup wait.
                deadline=time.monotonic()+3
                while time.monotonic()<deadline:
                    ended,status=os.waitpid(pid,os.WNOHANG)
                    if ended:
                        wait_status=status
                        break
                    time.sleep(0.05)
    if not normal or wait_status is None:
        raise RuntimeError('Native review was interrupted; inspect sessions before continuing')
    return os.waitstatus_to_exitcode(wait_status)
