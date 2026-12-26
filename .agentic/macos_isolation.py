"""macOS isolation for managed verification, built on the system Seatbelt sandbox.

macOS has no private network namespace, so loopback is shared with the rest of
the machine. The boundary is therefore made of four parts:

1. A kernel-enforced profile, inherited by every descendant, permits only
   loopback TCP and denies the ports of every service that was already listening
   and of the macOS services that start on demand.
2. System services that could open a connection or start a program on behalf of
   a check are unreachable, because Mach lookups use a short allow list.
3. The fixed profile cannot exclude a service that another program starts later.
   A watcher outside the sandbox stops the check when it sees the check connect
   to one. A new port alone changes nothing: programs open them all the time.
4. Every process of a run is found by the kernel-held sandbox it inherited, not by
   parentage, so detached and renamed processes are stopped too.

This is not a filesystem sandbox. A result counts as isolated only after the worker
has tested the boundary from inside and the caller has confirmed cleanup.
"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
import errno
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

SANDBOX_EXEC = '/usr/bin/sandbox-exec'
NETSTAT = '/usr/sbin/netstat'
LSOF = '/usr/sbin/lsof'
PS = '/bin/ps'
WATCH_INTERVAL_SECONDS = .5
WATCH_CLOSELY_SECONDS = .05  # While a service that the profile does not deny is open.
CLEANUP_SECONDS = 10
# launchd starts the macOS printing service whenever something asks about printers,
# and it stops again when idle. It can appear during any check, so it is always denied.
ON_DEMAND_PORTS = frozenset({631})

# Name lookups, logging, preferences, fonts and power assertions only. Nothing here
# can open a network connection or launch a program for the caller. In particular
# launchd, Launch Services, Apple events, trustd and nsurlsessiond are absent.
MACH_SERVICES = (
    'com.apple.system.opendirectoryd.libinfo', 'com.apple.system.opendirectoryd.membership',
    'com.apple.system.notification_center', 'com.apple.system.logger',
    'com.apple.logd', 'com.apple.logd.events', 'com.apple.diagnosticd',
    'com.apple.SystemConfiguration.configd',
    'com.apple.cfprefsd.daemon', 'com.apple.cfprefsd.agent', 'com.apple.bsd.dirhelper',
    'com.apple.fonts', 'com.apple.FontObjectsServer', 'com.apple.PowerManagement.control',
    'com.apple.SecurityServer',
)


class SeatbeltUnavailable(RuntimeError):
    pass


class LocalServiceReached(RuntimeError):
    pass


def _run(argv, *, timeout=15):
    try:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                errors='replace', timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SeatbeltUnavailable('Could not inspect this Mac: ' + Path(argv[0]).name) from exc
    return result


# --- What is already listening on this Mac -------------------------------------------

def parse_listeners(text):
    """(address, port) of each TCP listener in `netstat -an -p tcp` output."""
    found = set()
    for line in text.splitlines():
        fields = line.split()
        if len(fields) >= 6 and fields[0].startswith('tcp') and fields[5] == 'LISTEN':
            address, _, port = fields[3].rpartition('.')
            if port.isdigit():
                found.add((address, int(port)))
    return found


def parse_connections(text):
    """(local address, local port, remote address, remote port, pid) from `netstat -anv -p tcp`.

    Closed connections stay listed for a while, with the process that made them.
    """
    found = []
    for line in text.splitlines():
        fields = line.split(None, 6)
        if len(fields) < 7 or not fields[0].startswith('tcp') or fields[5] == 'LISTEN':
            continue
        local, _, local_port = fields[3].rpartition('.')
        remote, _, remote_port = fields[4].rpartition('.')
        # Four counters, then `pid` or, since macOS 15, `process name:pid`.
        owner = re.match(r'(?:\d+\s+){4}(?:.*?:)?(\d+)\s', fields[6] + ' ')
        if local_port.isdigit() and remote_port.isdigit():
            found.append((local, int(local_port), remote, int(remote_port), int(owner.group(1)) if owner else 0))
    return found


def parse_owned(text):
    """(address, port) of each listener in `lsof -Fn` output, in netstat's spelling."""
    found = set()
    for line in text.splitlines():
        if line.startswith('n'):
            address, _, port = line[1:].rpartition(':')
            if port.isdigit():
                found.add((address.strip('[]'), int(port)))
    return found


def parse_unix_sockets(text):
    paths = set()
    for line in text.splitlines():
        fields = line.split(None, 8)
        if len(fields) == 9 and fields[1] in ('stream', 'dgram') and fields[8].startswith('/'):
            paths.add(fields[8])
    return paths


def tcp_table():
    result = _run([NETSTAT, '-anv', '-p', 'tcp'])
    if result.returncode or 'Active' not in result.stdout:
        raise SeatbeltUnavailable('Could not list the local services of this Mac')
    return result.stdout


def listeners():
    return parse_listeners(tcp_table())


def host_unix_sockets():
    result = _run([NETSTAT, '-an', '-f', 'unix'])
    if result.returncode or 'Active' not in result.stdout:
        raise SeatbeltUnavailable('Could not list the local sockets of this Mac')
    return parse_unix_sockets(result.stdout)


def user_temporary_directory():
    """Where a JVM puts its attach socket, whatever TMPDIR says."""
    try:
        return os.path.realpath(os.confstr(65537))  # _CS_DARWIN_USER_TEMP_DIR
    except (OSError, TypeError, ValueError) as exc:
        raise SeatbeltUnavailable('Could not find the temporary directory of this account') from exc


# --- The profile ---------------------------------------------------------------------

def _text(value):
    value = str(value)
    if any(ord(character) < 32 for character in value):
        raise SeatbeltUnavailable('A path with control characters cannot be isolated')
    return '"' + value.replace('\\', '\\\\').replace('"', '\\"') + '"'


def profile(*, root, temporary, user_temporary, sealed, ports, unix_sockets):
    """Seatbelt profile text. The last matching rule wins.

    The blanket denial names an address on purpose: after an unfiltered
    `(deny network*)`, macOS 15 ignores later denials of single loopback ports.
    """
    prefix = re.sub(r'([\\.+*?()\[\]{}|^$])', r'\\\1', _text(user_temporary)[1:-1])
    attach = '#"^%s/\\.java_pid[0-9]+(\\.tmp)?$"' % prefix
    local = ['(subpath %s)' % _text(path) for path in (temporary, root)] + ['(regex %s)' % attach]
    rules = [
        '(version 1)', '(allow default)',
        '(deny network-outbound (remote ip "*:*"))',
        '(deny network-outbound (remote unix-socket))',
        '(deny network-bind (local unix-socket))',
        '(allow network-outbound (remote tcp "localhost:*"))',
        *('(deny network-outbound (remote tcp "*:%d"))' % port for port in sorted(ports)),
        *('(allow network-bind (local unix-socket %s))' % place for place in local),
        *('(allow network-outbound (remote unix-socket %s))' % place for place in local),
        *('(deny network-outbound (remote unix-socket (literal %s)))' % _text(path)
          for path in sorted(unix_sockets)),
        '(deny file-read* file-write* (literal %s))' % _text(sealed),
        '(deny signal)', '(allow signal (target same-sandbox))',
        '(deny appleevent-send)', '(deny lsopen)', '(deny job-creation)',
        '(deny mach-lookup)',
        '(allow mach-lookup %s (global-name-regex #"^org\\.chromium\\."))' % ' '.join(
            '(global-name %s)' % _text(name) for name in MACH_SERVICES),
    ]
    return '\n'.join(rules)


# --- Which processes belong to a run -------------------------------------------------

class Membership:
    """Recognize processes by the sandbox they inherited and cannot leave.

    Other programs have sandboxes of their own that deny most paths, so one denied
    path proves nothing. Only this run's profile denies the sealed file and also
    allows its sibling; both names are random.
    """
    PATH_FILTER = 1
    NO_REPORT = 0x40000000

    def __init__(self, sealed, open_sibling):
        self.sealed, self.open_sibling = str(sealed).encode(), str(open_sibling).encode()
        try:
            self.check = ctypes.CDLL('/usr/lib/libSystem.dylib').sandbox_check
        except (OSError, AttributeError) as exc:
            raise SeatbeltUnavailable('This macOS version cannot identify sandboxed processes') from exc
        # Variadic on Apple silicon: only the fixed arguments may be declared.
        self.check.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int]
        self.check.restype = ctypes.c_int

    def _denied(self, pid, path):
        return self.check(pid, b'file-read-data', self.PATH_FILTER | self.NO_REPORT, ctypes.c_char_p(path))

    def contains(self, pid):
        return self._denied(pid, self.sealed) == 1 and self._denied(pid, self.open_sibling) == 0

    def processes(self):
        result = _run([PS, '-U', str(os.getuid()), '-o', 'pid='])
        found = [int(value) for value in result.stdout.split() if value.isdigit()]
        if os.getpid() not in found:
            raise SeatbeltUnavailable('Could not list the processes of this account')
        return [pid for pid in found if self.contains(pid)]

    def stop_all(self):
        """Stop every member, including ones started while stopping. Raise if any stays."""
        deadline = time.monotonic() + CLEANUP_SECONDS
        clear = 0
        while clear < 2:
            members = self.processes()
            clear = 0 if members else clear + 1
            for pid in members:
                try:
                    os.kill(pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            if members and time.monotonic() > deadline:
                raise SeatbeltUnavailable('Processes of the isolated check could not be stopped')
            time.sleep(.05)


def _loopback(address):
    return address.startswith('127.') or address == '::1' or address.startswith('::ffff:127.')


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    return True


class Watcher(threading.Thread):
    """Notice the check connecting to a local service that somebody else started meanwhile.

    It stops the check only on proof. A connection whose process cannot be named any
    more is reported in `unattributed`. One that is reset between two looks leaves no trace.
    """

    def __init__(self, membership, denied_ports):
        super().__init__(daemon=True)
        self.membership, self.denied_ports = membership, denied_ports
        self.finished = threading.Event()
        self.foreign = set()        # Ports opened by other programs during the check.
        self.unattributed = set()   # Those with a connection nobody can be named for.
        self.members = set()
        self.others = set()         # Connections known to be made by other programs.
        self.found = None
        self.failure = None

    def _owned(self):
        members = self.membership.processes()
        if not members:
            return set()
        return parse_owned(_run([LSOF, '-nP', '-a', '-p', ','.join(map(str, members)),
                                 '-iTCP', '-sTCP:LISTEN', '-Fn']).stdout)

    def _undenied(self, table):
        # The profile denies a port on every address, whoever listens there later.
        return {(address, port) for address, port in parse_listeners(table) if port not in self.denied_ports}

    def inspect(self):
        # A process can end right after it connects, so remember it before that.
        self.members.update(self.membership.processes())
        table = tcp_table()
        fresh = self._undenied(table)
        if fresh:
            owned = self._owned()
            self.foreign -= {port for _, port in owned}
            fresh -= owned
        if {port for _, port in fresh} - self.foreign:
            # The check's own server may have closed between the two listings.
            # Only a port that is still open and still not the check's is foreign.
            table = tcp_table()
            self.foreign |= {port for _, port in (fresh & self._undenied(table)) - self._owned()}
        if self.foreign:
            self._inspect_connections(parse_connections(table))

    def _inspect_connections(self, rows):
        clients = {}
        for local, local_port, remote, port, pid in rows:
            if port in self.foreign and _loopback(remote):
                clients[local_port, port] = pid
        for local, port, remote, remote_port, _ in rows:
            # Only the service's side is left when the service closed first.
            if port in self.foreign and _loopback(remote):
                clients.setdefault((remote_port, port), 0)
        for connection, pid in clients.items():
            if connection in self.others:
                continue
            if pid in self.members or pid and self.membership.contains(pid):
                self.found = connection[1]
                return
            if pid and _alive(pid):
                self.others.add(connection)
            else:
                self.unattributed.add(connection[1])

    def run(self):
        try:
            while self.found is None and not self.finished.wait(
                    WATCH_CLOSELY_SECONDS if self.foreign else WATCH_INTERVAL_SECONDS):
                self.inspect()
        except SeatbeltUnavailable as exc:
            self.failure = exc


# --- One isolated run ----------------------------------------------------------------

class Session:
    def __init__(self, root, directory):
        self.root = Path(root).resolve()
        self.directory = directory
        self.temporary = directory/'tmp'
        self.temporary.mkdir(mode=0o700)
        self.sealed = directory/secrets.token_hex(16)
        sibling = directory/secrets.token_hex(16)
        for path in (self.sealed, sibling):
            path.touch(mode=0o600)
        self.membership = Membership(self.sealed, sibling)
        # A service of our own that was there first: the worker must fail to reach it.
        self.canary = socket.create_server(('127.0.0.1', 0))
        try:
            self._prepare()
        except BaseException:
            self.canary.close()
            raise

    def _prepare(self):
        baseline = listeners()
        if self.canary.getsockname() not in baseline:
            raise SeatbeltUnavailable('The list of local services on this Mac is incomplete')
        self.denied_ports = {port for _, port in baseline} | ON_DEMAND_PORTS
        self.profile = profile(root=self.root, temporary=self.temporary,
                               user_temporary=user_temporary_directory(), sealed=self.sealed,
                               ports=self.denied_ports,
                               unix_sockets=host_unix_sockets())
        self.boundary = {'sealed': str(self.sealed), 'canary_port': self.canary.getsockname()[1],
                         'host_pid': os.getpid()}

    def calibrate(self):
        """Show on a live process that members are recognized and stopped.

        Without this, an unrecognized process would look like a finished cleanup.
        """
        process = subprocess.Popen(self.command(['/bin/sleep', '60']), stdin=subprocess.DEVNULL,
                                   stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, start_new_session=True)
        try:
            deadline = time.monotonic() + 10
            while not self.membership.contains(process.pid):
                if process.poll() is not None:
                    detail = process.stderr.read(400).decode('utf-8', 'replace').strip()
                    raise SeatbeltUnavailable('macOS refused the isolation profile: ' + detail)
                if time.monotonic() > deadline:
                    raise SeatbeltUnavailable('This macOS version does not identify sandboxed processes')
                time.sleep(.01)
            if self.membership.contains(os.getpid()):
                raise SeatbeltUnavailable('Sandboxed processes cannot be told apart from others')
            self.membership.stop_all()
            process.wait(timeout=5)
        except subprocess.TimeoutExpired as exc:
            raise SeatbeltUnavailable('A sandboxed process could not be stopped') from exc
        finally:
            if process.poll() is None:
                process.kill()
            process.wait(timeout=5)
            process.stderr.close()

    def environment(self, inherited):
        env = {key: value for key, value in inherited.items() if not key.startswith(('LD_', 'DYLD_'))}
        for key in ('SSH_AUTH_SOCK', 'DOCKER_HOST', 'DOCKER_CONTEXT', 'CONTAINER_HOST', 'PODMAN_HOST',
                    'DISPLAY', 'GPG_AGENT_INFO'):
            env.pop(key, None)
        hosts = self.directory/'hosts'
        names = {'localhost', socket.gethostname()}
        hosts.write_text(''.join('127.0.0.1 %s\n' % name for name in sorted(names)), encoding='utf-8')
        env.update(TMPDIR=str(self.temporary)+'/', TMP=str(self.temporary), TEMP=str(self.temporary))
        # Java connects to 127.0.0.1 through an IPv6-mapped address, which Seatbelt does
        # not treat as loopback. The hosts file replaces the unreachable system resolver.
        env['GASTON_WORKER_JAVA_OPTIONS'] = ('-Djava.net.preferIPv4Stack=true -Djdk.net.hosts.file=%s' % hosts)
        return env

    def command(self, argv):
        return [SANDBOX_EXEC, '-p', self.profile, *map(str, argv)]

    def execute(self, argv, *, cwd, env, timeout, cancel=None):
        deadline = time.monotonic() + timeout
        watcher = Watcher(self.membership, self.denied_ports)
        with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
            if cancel is not None and cancel.is_set():
                raise InterruptedError('Isolated verification cancelled before launch')
            process = subprocess.Popen(self.command(argv), cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                       stdout=out, stderr=err, start_new_session=True)
            try:
                watcher.start()
                while process.poll() is None:
                    if cancel is not None and cancel.is_set():
                        raise InterruptedError('Isolated verification cancelled')
                    if watcher.found is not None or watcher.failure is not None:
                        break
                    if time.monotonic() >= deadline:
                        raise subprocess.TimeoutExpired(argv, timeout)
                    try:
                        process.wait(timeout=.1)
                    except subprocess.TimeoutExpired:
                        pass
                watcher.finished.set()
                watcher.join(timeout=60)
                if watcher.is_alive():
                    raise SeatbeltUnavailable('The local service watcher did not finish')
                if watcher.failure is None and watcher.found is None:
                    watcher.inspect()
            finally:
                watcher.finished.set()
                # sandbox-exec becomes the command, so the leader may still be
                # outside the sandbox only before its first instruction.
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=5)
                self.membership.stop_all()
            if watcher.failure is not None:
                raise watcher.failure
            if watcher.found is not None:
                raise LocalServiceReached(
                    'The check connected to local port %d, which another program opened during the check. '
                    'Close that program, or start it before the check so that it is blocked' % watcher.found)
            self.foreign_ports = sorted(watcher.foreign)
            self.unattributed_ports = sorted(watcher.unattributed)
            self.canary.setblocking(False)
            try:
                self.canary.accept()[0].close()
            except BlockingIOError:
                pass
            else:
                raise SeatbeltUnavailable('The isolated check reached a service outside its boundary')
            out.seek(0)
            err.seek(0)
            return subprocess.CompletedProcess(argv, process.returncode, out.read().decode('utf-8', 'replace'),
                                               err.read().decode('utf-8', 'replace'))


@contextmanager
def session(root):
    if not os.access(SANDBOX_EXEC, os.X_OK):
        raise SeatbeltUnavailable('This Mac does not provide sandbox-exec')
    if os.geteuid() == 0:
        raise SeatbeltUnavailable('Isolated checks must run from an ordinary macOS account, not root')
    # Short, because a Unix socket path is limited to 103 bytes.
    directory = Path(tempfile.mkdtemp(prefix='gaston-', dir='/private/tmp'))
    current = None
    try:
        current = Session(root, directory)
        current.calibrate()
        yield current
    finally:
        if current is not None:
            current.canary.close()
        shutil.rmtree(directory, ignore_errors=True)


# --- Inside the sandbox --------------------------------------------------------------

def prove_boundary(boundary):
    """Test the boundary from inside before any project code runs. Contacts nobody."""
    def refused(action, what):
        try:
            action()
        except OSError as exc:
            if exc.errno in (errno.EPERM, errno.EACCES):
                return
            raise SeatbeltUnavailable('Could not confirm that %s is blocked' % what) from exc
        raise SeatbeltUnavailable('The sandbox does not block %s' % what)

    def connect(address):
        with socket.socket() as client:
            client.settimeout(3)
            client.connect(address)

    def send(address):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as client:
            client.sendto(b'gaston', address)

    refused(lambda: Path(boundary['sealed']).read_bytes(), 'its own seal')
    refused(lambda: connect(('127.0.0.1', boundary['canary_port'])), 'services that were already running')
    # 192.0.2.0/24 is reserved for documentation and never routed.
    refused(lambda: connect(('192.0.2.1', 443)), 'outside connections')
    refused(lambda: send(('192.0.2.1', 53)), 'outside datagrams')
    refused(lambda: os.kill(boundary['host_pid'], 0), 'signals to other programs')
    with socket.create_server(('127.0.0.1', 0)) as server:
        connect(server.getsockname())
        server.accept()[0].close()
    path = os.path.join(os.environ['TMPDIR'], 'probe.sock')
    with socket.socket(socket.AF_UNIX) as server, socket.socket(socket.AF_UNIX) as client:
        server.bind(path)
        server.listen(1)
        client.connect(path)
    os.unlink(path)


def unavailable_reason():
    """Run the real boundary test on this Mac. None when it holds."""
    try:
        with tempfile.TemporaryDirectory(prefix='gaston-probe-') as root, session(root) as current:
            result = current.execute(
                [sys.executable, '-I', str(Path(__file__).resolve()), '--prove', json.dumps(current.boundary)],
                cwd=root, env=current.environment(os.environ), timeout=30)
    except (SeatbeltUnavailable, LocalServiceReached, OSError, subprocess.SubprocessError) as exc:
        return 'macOS isolation is not available: ' + str(exc)
    if result.returncode:
        detail = (result.stderr.strip().splitlines() or ['no detail'])[-1][:200]
        return 'macOS isolation test failed: ' + detail
    return None


if __name__ == '__main__' and len(sys.argv) == 3 and sys.argv[1] == '--prove':
    try:
        prove_boundary(json.loads(sys.argv[2]))
    except (SeatbeltUnavailable, OSError, KeyError, ValueError) as error:
        sys.exit(str(error))
