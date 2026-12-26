"""Direct-IP isolation for managed verification.

Linux uses private namespaces, described below. macOS uses macos_isolation.

Worker-local AF_UNIX IPC is permitted for JVM attach and local tooling. A
private PID namespace has a matching /proc view. A private mount namespace hides
host /tmp and /run sockets and masks other reachable pathname sockets present at
launch. Host sockets protected by DAC permissions may remain visible but must
remain unreachable. Abstract sockets are isolated by the network namespace.
This is not a filesystem sandbox.
"""
from __future__ import annotations
import os
from pathlib import Path
import shutil
import subprocess
import sys
import socket
import ctypes
import errno
import json
import tempfile
import stat
import time
from contextvars import ContextVar

# Set by the managed MCP request, never by application test code.
VERIFICATION_CANCEL = ContextVar('isolated_verification_cancel', default=None)

UNSUPPORTED_SYSTEM = 'Native network isolation is not implemented on this OS'
NOT_ISOLATED_NOTICE = ('This check ran directly on this computer, not isolated. It could reach the Internet '
                       'and every service running here.')


class IsolationUnavailable(RuntimeError):
    pass


def isolation_implemented():
    """Whether Gaston has an isolated worker for this system, usable here or not."""
    return sys.platform in ('linux', 'darwin')


def not_isolated(result):
    """Label a check the developer approved to run directly on this computer."""
    return {**result, 'network_allowed': True, 'network_enforced': False,
            'network_policy': 'approved_online', 'isolation': 'none',
            'isolation_notice': NOT_ISOLATED_NOTICE}


def worker_environment(env):
    """Add what a tool needs to work inside the isolated worker.

    Runners pass on a short list of variables, so they add these explicitly.
    """
    options = os.environ.get('GASTON_WORKER_JAVA_OPTIONS')
    if options:
        env['JAVA_TOOL_OPTIONS'] = ' '.join(filter(None, (env.get('JAVA_TOOL_OPTIONS'), options)))
    return env

def isolated_command(argv, *, preserve_uid=False):
    """Return an argv that creates a private network and PID namespace."""
    if sys.platform != 'linux':
        raise IsolationUnavailable('Private namespaces are only available on Linux')
    import linux_userns
    builder = linux_userns.builder() if linux_userns.restricted() else None
    if builder:
        return _bubblewrap_command(builder, argv, preserve_uid=preserve_uid)
    unshare = shutil.which('unshare', path=os.defpath + ':/usr/sbin:/sbin')
    ip = shutil.which('ip', path=os.defpath + ':/usr/sbin:/sbin')
    setpriv = shutil.which('setpriv', path=os.defpath + ':/usr/sbin:/sbin')
    if not unshare or not ip or not setpriv:
        raise IsolationUnavailable('Linux isolation requires util-linux unshare/setpriv and iproute2')
    if not argv:
        raise ValueError('Expected a nonempty verification command')
    # PostgreSQL refuses UID 0. Preserve the real non-root UID only for
    # opted-in database fixtures; retain capabilities just for loopback setup.
    if preserve_uid and os.geteuid() == 0:
        raise IsolationUnavailable('Native PostgreSQL requires a non-root developer account')
    mapping = ['--map-current-user', '--keep-caps'] if preserve_uid else ['--map-root-user']
    return [unshare, '--user', *mapping, '--mount', '--net', '--pid',
            '--mount-proc', '--fork', '--kill-child', '--',
            sys.executable, '-I', str(Path(__file__).resolve()), ip, setpriv, *map(str, argv)]


def _worker_request(argv):
    return json.loads(argv[argv.index('--worker')+2]) if '--worker' in argv else {}


def _bubblewrap_command(builder, argv, *, preserve_uid):
    """Let bubblewrap build the same private space, where only it is allowed to.

    What it starts has no capability, so every mount happens here instead of in
    _enter(). The sizes and masked paths match _mount_private_socket_space().
    """
    if not argv:
        raise ValueError('Expected a nonempty verification command')
    request = _worker_request(argv)
    mounts = ['--perms', '1777', '--size', str(1 << 30), '--tmpfs', '/tmp',
              '--perms', '0755', '--size', str(32 << 20), '--tmpfs', '/run']
    var_run = Path('/var/run')
    if var_run.exists() and var_run.resolve() != Path('/run').resolve():
        mounts += ['--perms', '0755', '--size', str(16 << 20), '--tmpfs', '/var/run']
    root = Path(request.get('root', str(Path.cwd()))).resolve()
    if request.get('workspace_stage'):
        mounts += ['--bind', str(root), str(root)]  # Read from the host, so it needs no staging directory.
    for path in _sockets_to_mask(root, request.get('host_socket_paths', [])):
        mounts += ['--dev-bind', '/dev/null', str(path)]
    identity = [] if preserve_uid else ['--uid', '0', '--gid', '0']
    # The launcher's permission removes TMPDIR from the environment.
    return [builder, '--unshare-user', *identity, '--unshare-net', '--unshare-pid', '--die-with-parent',
            '--dev-bind', '/', '/', '--proc', '/proc', *mounts, '--setenv', 'TMPDIR', '/tmp', '--',
            sys.executable, '-I', str(Path(__file__).resolve()), '--prepared', *map(str, argv)]


def unavailable_reason():
    """Why offline managed verification cannot run on this machine, or None.

    Some Linux distributions install unshare but refuse unprivileged user
    namespaces, so having the tools is not evidence that isolation works.
    """
    if sys.platform == 'darwin':
        import macos_isolation
        return macos_isolation.unavailable_reason()
    if sys.platform != 'linux':
        return UNSUPPORTED_SYSTEM
    try:
        command = isolated_command([sys.executable, '-c', ''])
    except IsolationUnavailable as exc:
        return str(exc)
    try:
        probe = subprocess.run([*command[:command.index('--')], '--', shutil.which('true') or '/bin/true'],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True,
                               errors='replace', timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 'Linux isolation could not start: ' + type(exc).__name__
    if probe.returncode:
        detail = (probe.stderr.strip().splitlines() or ['no detail'])[-1][:200]
        return 'This Linux system refuses private user namespaces: ' + detail
    return None

def _restrict_sockets():
    # The mount namespace masks host pathname sockets, while the network
    # namespace isolates abstract Unix sockets. AF_UNIX remains available for
    # worker-local JVM attach and test-tool IPC.
    try:
        lib = ctypes.CDLL('libseccomp.so.2', use_errno=True)
    except OSError as exc:
        raise IsolationUnavailable('Linux isolation requires libseccomp.so.2') from exc

    class Compare(ctypes.Structure):
        _fields_ = [('arg', ctypes.c_uint), ('op', ctypes.c_uint),
                    ('datum_a', ctypes.c_uint64), ('datum_b', ctypes.c_uint64)]

    lib.seccomp_init.argtypes = [ctypes.c_uint32]
    lib.seccomp_init.restype = ctypes.c_void_p
    lib.seccomp_release.argtypes = [ctypes.c_void_p]
    lib.seccomp_syscall_resolve_name.argtypes = [ctypes.c_char_p]
    lib.seccomp_syscall_resolve_name.restype = ctypes.c_int
    lib.seccomp_rule_add_array.argtypes = [ctypes.c_void_p, ctypes.c_uint32,
                                          ctypes.c_int, ctypes.c_uint,
                                          ctypes.POINTER(Compare)]
    lib.seccomp_rule_add_array.restype = ctypes.c_int
    lib.seccomp_load.argtypes = [ctypes.c_void_p]
    lib.seccomp_load.restype = ctypes.c_int
    ctx = lib.seccomp_init(0x7fff0000)  # SCMP_ACT_ALLOW
    if not ctx:
        raise IsolationUnavailable('Could not allocate socket filter')
    denied = 0x00050000 | errno.EPERM  # SCMP_ACT_ERRNO

    def rule(name, comparison=None, required=False):
        number = lib.seccomp_syscall_resolve_name(name.encode('ascii'))
        if number == -1:
            if required:
                raise IsolationUnavailable('Required syscall unavailable: ' + name)
            return
        rc = lib.seccomp_rule_add_array(ctx, denied, number,
                                        0 if comparison is None else 1,
                                        None if comparison is None else ctypes.byref(comparison))
        if rc != 0:
            raise IsolationUnavailable('Could not install socket restriction: ' + name)

    try:
        # Permit worker-local AF_UNIX sockets (JVM Attach API and local IPC),
        # IP sockets in the loopback-only namespace, and netlink discovery.
        # Host pathname sockets are masked in the private mount namespace;
        # abstract sockets are scoped by the private network namespace.
        for family in range(46):
            if family not in (socket.AF_UNIX, socket.AF_INET, socket.AF_INET6, socket.AF_NETLINK):
                rule('socket', Compare(0, 4, family, 0), required=True)  # EQ
        rule('socket', Compare(0, 5, 46, 0), required=True)  # GE
        rule('socketpair', Compare(0, 1, socket.AF_UNIX, 0), required=True)  # NE
        # Block alternative async socket creation and namespace joining.
        for name in ('io_uring_setup', 'io_uring_enter', 'io_uring_register', 'setns'):
            rule(name)
        if lib.seccomp_load(ctx) != 0:
            raise IsolationUnavailable('Could not activate socket restrictions')
    finally:
        lib.seccomp_release(ctx)


def _host_socket_paths():
    """Snapshot host pathname sockets before entering the worker namespaces."""
    if sys.platform != 'linux':
        return []
    try:
        rows = Path('/proc/net/unix').read_text(encoding='utf-8').splitlines()[1:]
    except OSError as exc:
        raise IsolationUnavailable('Cannot enumerate host Unix sockets before isolation') from exc
    paths = set()
    for row in rows:
        fields = row.split(None, 7)
        if len(fields) != 8:
            continue
        value = fields[7]
        if not value.startswith('/') or len(value) > 4096 or any(ord(c) < 32 for c in value):
            continue
        try:
            path = os.path.realpath(value)
            if stat.S_ISSOCK(os.lstat(path).st_mode):
                paths.add(path)
        except OSError:
            continue
    if len(paths) > 2048:
        raise IsolationUnavailable('Too many host Unix sockets to mask safely')
    return sorted(paths)


def _host_socket_accessible(path):
    """Return whether this worker can reach a pathname socket under host DAC.

    Linux pathname-socket connect requires search permission on the parent
    directory and write permission on the socket inode. Use this exact
    predicate both when deciding whether to mask a socket and when verifying
    the resulting namespace. In particular, an inaccessible system socket
    (for example, a root-owned Livepatch socket) may remain visible without
    being reachable by the mapped worker identity.
    """
    path = Path(path)
    try:
        if not stat.S_ISSOCK(os.lstat(path).st_mode):
            return False
    except OSError:
        return False
    return os.access(path.parent, os.X_OK) and os.access(path, os.W_OK)


def _workspace_stage(root):
    """Keep a workspace visible if it lives below a directory made private."""
    from contextlib import nullcontext
    root = Path(root).resolve()
    if not any(root.is_relative_to(Path(base)) for base in ('/tmp', '/run')):
        return nullcontext(None)
    if root in (Path('/tmp'), Path('/run')):
        raise IsolationUnavailable('Workspace root cannot be the host temporary or runtime directory')
    parent = Path('/var/tmp')
    if not parent.is_dir() or not os.access(parent, os.W_OK | os.X_OK):
        raise IsolationUnavailable('A private workspace mount is required for projects under /tmp or /run')
    return tempfile.TemporaryDirectory(prefix='gaston-workspace-', dir=parent)


def _sockets_to_mask(root, host_sockets):
    """Yield reachable host sockets that the private /tmp and /run do not hide."""
    for value in host_sockets:
        path = Path(value).resolve()
        hidden = any(path.is_relative_to(Path(base)) for base in ('/tmp', '/run', '/var/run'))
        if (not hidden or path.is_relative_to(root)) and _host_socket_accessible(path):
            yield path


def _mount_private_socket_space(root, stage, host_sockets):
    """Hide host socket namespaces while retaining private worker-local AF_UNIX IPC."""
    mount = shutil.which('mount', path=os.defpath + ':/usr/sbin:/sbin')
    if not mount:
        raise IsolationUnavailable('Linux isolation requires the mount utility')

    def run(args):
        try:
            subprocess.run([mount, *args], check=True, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=15)
        except (OSError, subprocess.SubprocessError) as exc:
            raise IsolationUnavailable('Could not establish private host-socket mounts') from exc

    root = Path(root).resolve()
    if stage:
        stage = Path(stage).resolve()
        if not stage.is_dir() or stage.is_symlink():
            raise IsolationUnavailable('Invalid private workspace mount point')
        run(['--make-rprivate', '/'])
        run(['--bind', str(root), str(stage)])
    else:
        run(['--make-rprivate', '/'])
    run(['-t', 'tmpfs', '-o', 'size=1g,mode=1777,nosuid,nodev', 'tmpfs', '/tmp'])
    run(['-t', 'tmpfs', '-o', 'size=32m,mode=755,nosuid,nodev', 'tmpfs', '/run'])
    var_run = Path('/var/run')
    if var_run.exists() and var_run.resolve() != Path('/run').resolve():
        run(['-t', 'tmpfs', '-o', 'size=16m,mode=755,nosuid,nodev', 'tmpfs', '/var/run'])
    if stage:
        root.parent.mkdir(parents=True, exist_ok=True)
        root.mkdir(parents=True, exist_ok=True)
        run(['--bind', str(stage), str(root)])
        umount = shutil.which('umount', path=os.defpath + ':/usr/sbin:/sbin')
        if not umount:
            raise IsolationUnavailable('Linux isolation requires the umount utility')
        try:
            subprocess.run([umount, str(stage)], check=True, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=15)
        except (OSError, subprocess.SubprocessError) as exc:
            raise IsolationUnavailable('Could not release private workspace staging mount') from exc
        os.chdir(root)
    for path in _sockets_to_mask(root, host_sockets):
        run(['--bind', '/dev/null', str(path)])
        if _host_socket_accessible(path):
            raise IsolationUnavailable('A reachable host pathname Unix socket remained visible')


def _require_no_privileges():
    """bubblewrap must have dropped what setpriv drops on the other path."""
    status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text(encoding='utf-8').splitlines()
                  if ':' in line)
    if int(status['CapPrm'], 16) or int(status['CapBnd'], 16) or status['NoNewPrivs'].strip() != '1':
        raise IsolationUnavailable('bubblewrap left privileges inside the private space')


def _enter(ip, setpriv, argv):
    """Finish the private space and run argv in it. bubblewrap already did the mounts when ip is None."""
    if {name for _, name in socket.if_nameindex()} != {'lo'}:
        raise IsolationUnavailable('Expected a loopback-only network namespace')
    request = _worker_request(argv)
    if ip is None:
        _require_no_privileges()
        drop = []
    else:
        subprocess.run([ip, 'link', 'set', 'lo', 'up'], check=True,
                       stdin=subprocess.DEVNULL, timeout=10)
        drop = [setpriv, '--bounding-set=-all', '--inh-caps=-all',
                '--ambient-caps=-all', '--no-new-privs', '--']
        _mount_private_socket_space(request.get('root', str(Path.cwd())),
                                    request.get('workspace_stage'),
                                    request.get('host_socket_paths', []))
    directory = request.get('docker_directory')
    if directory:
        helper = subprocess.Popen([*drop, sys.executable, '-I',
            str(Path(__file__).with_name('docker_gateway.py')), '--relay', directory],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL)
        deadline = __import__('time').monotonic()+10
        while __import__('time').monotonic()<deadline and helper.poll() is None:
            try:
                with socket.create_connection(('127.0.0.2',2375),timeout=.2):break
            except OSError:__import__('time').sleep(.05)
        else:raise IsolationUnavailable('Scoped Docker relay did not start')
        proxy_path='/var/run/docker.sock'
        proxy=subprocess.Popen([*drop,sys.executable,'-I',
            str(Path(__file__).with_name('docker_gateway.py')),'--unix-proxy',proxy_path],
            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        deadline=__import__('time').monotonic()+10
        while __import__('time').monotonic()<deadline and proxy.poll() is None:
            if Path(proxy_path).is_socket():
                try:
                    with socket.socket(socket.AF_UNIX) as probe:
                        probe.connect(proxy_path)
                    break
                except OSError:pass
            __import__('time').sleep(.05)
        else:raise IsolationUnavailable('Scoped Docker Unix socket proxy did not start')
    _restrict_sockets()
    command = [*drop, *argv]
    os.execvp(command[0], command)

def blocked(reason, *, unknown=False):
    return {'status': 'blocked', 'reason_code': 'NETWORK_ISOLATION_UNAVAILABLE',
            'reason': reason, 'network_allowed': False, 'network_policy': 'offline',
            'network_enforced': None if unknown else False,
            'network_usage': 'unknown' if unknown else 'not_executed',
            'network_attempted': None if unknown else False,
            'network_scope': 'No verified isolated execution'}


def _host_load():
    """Best-effort host load, not proof of the cause of a test failure."""
    try:
        return [round(value, 2) for value in os.getloadavg()]
    except (AttributeError, OSError):
        return None


def run_worker(operation, root, relative_path, *, options, timeout, allow_docker=False):
    if operation != 'web_browser':
        return _run_worker_request(operation, root, relative_path, options=options, timeout=timeout, allow_docker=allow_docker)
    started=time.monotonic()
    before=_host_load()
    result=_run_worker_request(operation, root, relative_path, options=options, timeout=timeout, allow_docker=allow_docker)
    try:
        version=json.loads((Path(__file__).resolve().parent/'manifest.json').read_text(encoding='utf-8')).get('release')
    except (OSError, ValueError, AttributeError):
        version=None
    return {**result,'browser_run_context':{
        'engine_release':version,'logical_cpu_count':os.cpu_count(),
        'host_load_average_before':before,'host_load_average_after':_host_load(),
        'elapsed_seconds':round(time.monotonic()-started,3),
        'visible':options.get('visible',False),'timeout_seconds':options.get('timeout_seconds',600),
        'test_filter':options.get('test_filter'),'browser_project':options.get('browser_project'),
        'note':'Host load samples include unrelated processes and do not establish failure causation.'
    }}


def _run_worker_request(operation, root, relative_path, *, options, timeout, allow_docker=False):
    """Execute a complete engine-owned verification inside one namespace.

    All app/readiness/API processes share its private loopback. An isolated
    worker is required; never retry the operation directly on the host.
    """
    if operation not in ('backend', 'api', 'web_browser', 'native_tests'):
        return blocked('Unsupported isolation operation')
    # Do not inspect fixture state or contact Docker on a platform
    # without a verified native isolation backend.
    if not isolation_implemented():
        return {**blocked(UNSUPPORTED_SYSTEM + '; no unrestricted retry'),
                'instruction': 'A task-linked backend, API or browser check can run here without isolation '
                               'only after the developer agrees: use request_network_approval for this exact check.'}
    if allow_docker and sys.platform != 'linux':
        # The scoped relay connects a private network namespace to an internal
        # bridge. Docker on other systems runs in a virtual machine without either.
        return {**blocked('Scoped Docker checks need Linux; run them on Linux or in WSL 2, '
                          'or use the native PostgreSQL fixture; no unrestricted retry'),
                'reason_code': 'DOCKER_FIXTURE_UNAVAILABLE', 'docker_allowed': True}
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import offline_postgres
    try:
        database = offline_postgres.requested(root, relative_path, operation, options)
    except (OSError, TypeError, ValueError, AttributeError) as exc:
        return {**blocked('Invalid PostgreSQL fixture or project descriptor: '+str(exc)),
                'reason_code': 'POSTGRES_FIXTURE_UNAVAILABLE'}
    root = Path(root).resolve()
    invocation=options.get('docker_fixture_contract')
    if invocation is not None and (operation!='web_browser' or not allow_docker):
        return blocked('Invocation Docker fixture contracts require scoped browser Docker')
    if allow_docker:
        import docker_gateway
        if database:
            return {**blocked('Choose either the native PostgreSQL descriptor or scoped Docker for this check'),
                    'reason_code':'DOCKER_FIXTURE_CONFLICT'}
        if operation=='backend' and options.get('goal')=='test-compile':
            return blocked('Compile-only checks do not require Docker')
        trace=docker_gateway.DiagnosticTrace()
        local=None
        def trace_result():
            from platform_compat import persist_verification_log
            snapshot=trace.snapshot()
            log_path=persist_verification_log(local/'verification-logs' if local else None,
                                               json.dumps(snapshot,indent=2),'')
            evidence={**snapshot,'events':snapshot['events'][-12:]}
            if log_path:
                try:evidence['log_path']=Path(log_path).resolve().relative_to(root).as_posix()
                except (OSError,ValueError):pass
            return evidence
        try:
            local=_local_runtime_directory(root)
            trace.record('contract_preflight')
            declaration={'invocation':invocation} if invocation is not None else {}
            fixtures=docker_gateway.requested_fixtures(root,relative_path,operation,**declaration)
            hosted=docker_gateway.requested_hosted_compatibility(root,relative_path,operation,**declaration)
            trace.record('contract_ready',fixture_count=len(fixtures),hosted=bool(hosted))
            trace_result()  # Retain preflight even if broker startup never returns.
            with docker_gateway.session(directory_parent=local,trace=trace, **({'fixtures':fixtures} if fixtures else {}),
                                        **({'hosted_compatibility':hosted} if hosted else {})) as broker:
                trace.record('worker_started')
                trace_result()
                result = _run_worker(operation, root, relative_path, options, timeout, None, None,
                                     docker_directory=str(broker.directory), docker_backend_host=broker.backend_host)
                trace.record('worker_returned',status=result.get('status') if result.get('status') in ('pass','fail','blocked') else 'unknown')
                trace_result()  # Distinguish worker execution from broker cleanup.
                images=sorted(broker.image_ids)
                if not broker.lock.acquire(timeout=30):
                    raise docker_gateway.GatewayError('Owned Docker result lock deadline exceeded')
                try:
                    issues=[{'code':code,'message':docker_gateway.CONTRACT_ISSUES[code]}
                            for code in sorted(broker.contract_issues)]
                    hosted_used=broker.hosted_container is not None
                    hosted_port=next(iter(broker.hosted_ports.values()),None)
                    hosted_backend_port=broker.hosted_backend_port
                    fixture_staged_count=len(broker.fixture_staged)
                finally:broker.lock.release()
            return {**result,'docker_allowed':True,'docker_scope':'cached owned containers on isolated internal bridge',
                    'docker_images':images,'docker_cleanup':'complete','docker_trace':trace_result(),
                    'docker_fixture_count':len(fixtures),'docker_fixture_staged_count':fixture_staged_count,
                    **({'docker_fixture_contract_source':'invocation'} if invocation is not None else {}),
                    **({'docker_hosted_compatibility_used':True,
                        'docker_hosted_web_port':hosted_port,
                        'docker_hosted_backend_port':hosted_backend_port} if hosted_used and hosted else {}),
                    **({'docker_contract_denials':issues,
                        'docker_contract_note':'Observed rejected container-create or hosted-start requests; not proof of the cause of every test failure.'}
                       if issues else {})}
        except (docker_gateway.GatewayError,OSError,ValueError) as exc:
            trace.record('verification_blocked',failed=trace.snapshot()['last_failure'] is None,error_type=type(exc).__name__)
            return {**blocked('Scoped Docker verification unavailable: '+str(exc)),
                    'reason_code':'DOCKER_FIXTURE_UNAVAILABLE','docker_allowed':True,
                    'docker_cleanup':'unconfirmed','docker_trace':trace_result()}
    try:
        if database:
            local = _local_runtime_directory(root)
            with tempfile.TemporaryDirectory(prefix='gaston-postgres-', dir=local) as directory:
                return _run_worker(operation, root, relative_path, options, timeout, database, directory)
        return _run_worker(operation, root, relative_path, options, timeout, database, None)
    except OSError:
        return {**blocked('Could not prepare or remove owned PostgreSQL fixture directory'),
                'reason_code': 'POSTGRES_FIXTURE_UNAVAILABLE'}


def _local_runtime_directory(root):
    from project_layout import project_state
    state = project_state(Path(root).resolve())
    if state.is_symlink():
        raise OSError('Project runtime state directory must not be a symlink')
    local = state/'local'
    if local.is_symlink():
        raise OSError('Project-local runtime directory must not be a symlink')
    local.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not local.is_dir():
        raise OSError('Project-local runtime directory is unavailable')
    return local


def _no_directory():
    from contextlib import nullcontext
    return nullcontext(None)


def _execute_isolated(argv, *, cwd, env, timeout, pass_fds=()):
    """Use private file-backed output, cancellation and owned process cleanup.

    Waiting on an inherited stdout/stderr pipe can outlive the worker. The
    namespace launcher owns its child (--kill-child); never signal unrelated
    host processes. Keep complete JSON output for the worker response.
    """
    from platform_compat import stop_owned
    cancel=VERIFICATION_CANCEL.get()
    deadline=time.monotonic()+timeout
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        if cancel is not None and cancel.is_set():
            raise InterruptedError('Isolated verification cancelled before launch')
        proc=subprocess.Popen(argv,cwd=cwd,env=env,stdin=subprocess.DEVNULL,
                              stdout=out,stderr=err,start_new_session=True,pass_fds=pass_fds)
        try:
            while True:
                if cancel is not None and cancel.is_set():
                    raise InterruptedError('Isolated verification cancelled')
                remaining=deadline-time.monotonic()
                if remaining<=0:raise subprocess.TimeoutExpired(argv,timeout)
                try:
                    proc.wait(timeout=min(remaining,.25))
                    break
                except subprocess.TimeoutExpired:continue
        except BaseException:
            # A confirmed process-group shutdown is required before returning.
            stop_owned(proc,isolated_group=True,grace_seconds=1)
            raise
        out.seek(0);err.seek(0)
        return subprocess.CompletedProcess(argv,proc.returncode,out.read().decode('utf-8','replace'),
                                           err.read().decode('utf-8','replace'))


def _worker_record(stdout):
    record = json.loads(stdout)
    if not isinstance(record, dict) or record.get('status') not in ('pass', 'fail', 'blocked'):
        raise ValueError('Invalid isolated worker response')
    return record


def _run_macos_worker(operation, root, relative_path, options, timeout, database, directory):
    import macos_isolation
    root = Path(root).resolve()
    if operation == 'web_browser' and options.get('visible') is True:
        return {**blocked('Visible isolated Chromium currently requires Linux'),
                'reason_code': 'VISIBLE_DISPLAY_UNAVAILABLE'}
    launched = False
    try:
        with macos_isolation.session(root) as current:
            payload = json.dumps({'root': str(root), 'project': relative_path, 'options': options,
                                  'database': database, 'database_directory': directory,
                                  'macos_boundary': current.boundary})
            launched = True
            result = current.execute(
                [sys.executable, '-I', str(Path(__file__).resolve()), '--worker', operation, payload],
                cwd=root, env=current.environment(os.environ),
                timeout=timeout + (120 if database else 0), cancel=VERIFICATION_CANCEL.get())
    except macos_isolation.LocalServiceReached as exc:
        return {**blocked(str(exc) + '; no unrestricted retry', unknown=True),
                'reason_code': 'LOCAL_SERVICE_REACHED'}
    except macos_isolation.SeatbeltUnavailable as exc:
        return blocked(str(exc) + '; no unrestricted retry', unknown=launched)
    except subprocess.TimeoutExpired:
        return blocked('Isolated verification timed out; no unrestricted retry', unknown=True)
    except InterruptedError:
        return {**blocked('Isolated verification cancelled; no unrestricted retry', unknown=True),
                'reason_code': 'VERIFICATION_CANCELLED'}
    except OSError as exc:
        return blocked('Could not start isolated verification: ' + type(exc).__name__)
    if result.returncode != 0:
        detail = (result.stderr.strip().splitlines() or ['no detail'])[-1][:300]
        return blocked('The isolated macOS worker failed: ' + detail + '; no unrestricted retry', unknown=True)
    try:
        record = _worker_record(result.stdout)
    except (ValueError, TypeError):
        return blocked('Could not verify isolated worker response', unknown=True)
    return {**record, 'network_allowed': False, 'network_policy': 'offline',
            'network_enforced': True, 'docker_allowed': False,
            'local_ports_opened_by_others': current.foreign_ports,
            'local_ports_with_unidentified_connections': current.unattributed_ports,
            'network_scope': 'macOS Seatbelt sandbox inherited by every process; loopback TCP only; local services '
                             'that were already running denied; a service another program starts during the check '
                             'is not denied: the check is stopped when seen connecting to it, but a very short '
                             'connection can be missed; not a private network or a filesystem sandbox'}


def _run_worker(operation, root, relative_path, options, timeout, database, directory, *, docker_directory=None, docker_backend_host=None):
    if sys.platform == 'darwin':
        return _run_macos_worker(operation, root, relative_path, options, timeout, database, directory)
    root = Path(root).resolve()
    from contextlib import ExitStack
    import isolated_display
    viewer_exit=None
    try:
        with ExitStack() as stack:
            workspace_stage=stack.enter_context(_workspace_stage(root))
            display_spec=viewer=None
            if operation=='web_browser' and options.get('visible') is True:
                display_spec,viewer=stack.enter_context(isolated_display.host_viewer())
            host_sockets = _host_socket_paths()
            if docker_directory:
                broker_root = Path(docker_directory).resolve()
                private_proxy_paths = {Path('/run/docker.sock'), Path('/var/run/docker.sock')}
                host_sockets = [p for p in host_sockets
                                if not Path(p).is_relative_to(broker_root)
                                and Path(p) not in private_proxy_paths]
            payload = json.dumps({'root': str(root), 'project': relative_path, 'options': options,
                                  'database': database, 'database_directory': directory,
                                  'docker_directory': docker_directory, 'docker_backend_host': docker_backend_host, 'workspace_stage': workspace_stage,
                                  'host_socket_paths': host_sockets, 'display_spec':display_spec})
            argv = isolated_command([sys.executable, '-I', str(Path(__file__).resolve()),
                                     '--worker', operation, payload], preserve_uid=database is not None)
            env = os.environ.copy()
            for key in tuple(env):
                if key.startswith(('LD_', 'DYLD_')) or key in {
                    'XDG_RUNTIME_DIR','SSH_AUTH_SOCK','DBUS_SESSION_BUS_ADDRESS','GPG_AGENT_INFO',
                    'PULSE_SERVER','DOCKER_HOST','DOCKER_CONTEXT','CONTAINER_HOST','PODMAN_HOST',
                    'DISPLAY','WAYLAND_DISPLAY','XAUTHORITY'
                }:
                    env.pop(key, None)
            env.update(TMPDIR='/tmp', TMP='/tmp', TEMP='/tmp')
            result = _execute_isolated(argv,cwd=root,env=env,
                                       timeout=timeout + (120 if database else 0),
                                       pass_fds=(display_spec['fd'],) if display_spec else ())
            if viewer is not None:viewer_exit=viewer.poll()
    except isolated_display.DisplayUnavailable as exc:
        return {**blocked(str(exc)), 'reason_code':'VISIBLE_DISPLAY_UNAVAILABLE'}
    except IsolationUnavailable as exc:
        return blocked(str(exc))
    except subprocess.TimeoutExpired:
        return blocked('Isolated verification timed out; no unrestricted retry', unknown=True)
    except InterruptedError:
        return {**blocked('Isolated verification cancelled; no unrestricted retry',unknown=True),
                'reason_code':'VERIFICATION_CANCELLED'}
    except OSError as exc:
        return blocked('Could not start isolated verification: ' + type(exc).__name__)
    if result.returncode != 0:
        import linux_userns
        if linux_userns.restricted():
            reason = unavailable_reason()
            if reason is not None:
                return blocked(f'{reason}. {linux_userns.blocked_hint()}; no unrestricted retry', unknown=True)
        return blocked('Isolation setup or isolated worker failed. Check user namespaces, '
                       'util-linux, iproute2 and libseccomp; no unrestricted retry', unknown=True)
    try:
        record = _worker_record(result.stdout)
    except (ValueError, TypeError):
        return blocked('Could not verify isolated worker response', unknown=True)
    if viewer_exit is not None:
        record.update(status='blocked',reason_code='VISIBLE_DISPLAY_UNAVAILABLE',
                      reason='Host display viewer closed before verification completed')
    scope = ('Linux private network/PID/mount namespaces; worker-local Unix IPC; host pathname sockets masked; '
             'scoped cached Docker fixtures on an internal isolated bridge; no host Docker socket or image pulls; '
             'not a filesystem sandbox') if docker_directory else (
             'Linux private network/PID/mount namespaces; worker-local Unix IPC; host pathname sockets masked; '
             'abstract sockets isolated by network namespace; loopback only; not a filesystem sandbox')
    return {**record, 'network_allowed': False, 'network_policy': 'offline',
            'network_enforced': True, 'docker_allowed':bool(docker_directory),
            'network_scope':scope}


def _prove_linux_boundary(request):
    if {name for _, name in socket.if_nameindex()} != {'lo'}:
        raise IsolationUnavailable('Worker does not have a private network namespace')
    host_sockets = request.get('host_socket_paths', [])
    if not isinstance(host_sockets, list) or any(not isinstance(p, str) for p in host_sockets):
        raise IsolationUnavailable('Invalid host-socket isolation manifest')
    if any(_host_socket_accessible(p) for p in host_sockets):
        raise IsolationUnavailable('A reachable host pathname Unix socket remained visible')
    # Prove worker-local pathname IPC remains available for JVM attach and
    # tools that use private Unix sockets under the isolated /tmp.
    with tempfile.TemporaryDirectory(prefix='gaston-ipc-', dir='/tmp') as temp:
        path = str(Path(temp)/'probe.sock')
        with socket.socket(socket.AF_UNIX) as server:
            server.bind(path); server.listen(1)
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(path)
                peer, _ = server.accept()
                peer.close()


def _worker(operation, payload):
    request = json.loads(payload)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    if sys.platform == 'darwin':
        import macos_isolation
        macos_isolation.prove_boundary(request['macos_boundary'])
    else:
        _prove_linux_boundary(request)
    root = Path(request['root'])
    project = request['project']
    options = request['options']
    import offline_postgres
    import isolated_display
    from contextlib import ExitStack
    try:
        database = offline_postgres.requested(root, project, operation, options)
        if database != request.get('database'):
            raise offline_postgres.FixtureUnavailable('PostgreSQL descriptor changed during verification')
        with ExitStack() as stack:
            display=display_evidence=None
            if request.get('display_spec') is not None:
                display,display_evidence=stack.enter_context(isolated_display.capture(request['display_spec']))
            database_env,evidence=stack.enter_context(offline_postgres.fixture(database, request.get('database_directory')))
            result = _execute_worker(operation, root, project, options, database_env,
                                     allow_docker=bool(request.get('docker_directory')),
                                     docker_directory=request.get('docker_directory'),
                                     docker_backend_host=request.get('docker_backend_host'),
                                     **({'isolated_display_name':display} if display else {}))
        if evidence is not None:
            result['database_fixture'] = evidence
        if display_evidence is not None:
            result['visible_display']=display_evidence
    except isolated_display.DisplayUnavailable as exc:
        result={'status':'blocked','reason_code':'VISIBLE_DISPLAY_UNAVAILABLE','reason':str(exc)}
    except (offline_postgres.FixtureUnavailable, OSError, ValueError, TypeError) as exc:
        result = {'status': 'blocked', 'reason_code': 'POSTGRES_FIXTURE_UNAVAILABLE',
                  'reason': str(exc), 'database_fixture': {'kind': 'isolated_postgresql',
                  'docker_access': False, 'cleanup': 'unconfirmed'}}
    print(json.dumps(result, ensure_ascii=True))


def _execute_worker(operation, root, project, options, database_env, *, allow_docker=False, docker_directory=None, docker_backend_host=None, isolated_display_name=None):
    if operation == 'backend':
        import backend_runner
        result = backend_runner._run(root, project, **options, database_env=database_env, scoped_docker=allow_docker)
    elif operation == 'api':
        import managed_backend
        result = managed_backend._run(root, project, **options, database_env=database_env, scoped_docker=allow_docker)
    elif operation == 'native_tests':
        import native_test_runner
        result = native_test_runner.run(root, project, **options, database_env=database_env, scoped_docker=allow_docker)
    elif operation == 'web_browser':
        import managed_backend
        import web_acceptance
        from project_layout import project_state
        def execute(argv, *, cwd, env, timeout):
            result = web_acceptance.execute_with_diagnostics(argv,cwd=cwd,env=env,timeout=timeout,
                                                  local=_local_runtime_directory(root))
            diagnostics=result.get('browser_diagnostics',{})
            if isinstance(diagnostics.get('artifact_dir'),str):
                try:diagnostics['artifact_dir']=Path(diagnostics['artifact_dir']).resolve().relative_to(root.resolve()).as_posix()
                except (OSError,ValueError):diagnostics.pop('artifact_dir',None)
            if isinstance(result.get('log_path'), str):
                try:
                    result['log_path'] = Path(result['log_path']).resolve().relative_to(root.resolve()).as_posix()
                except (OSError, ValueError):
                    result.pop('log_path', None)
            return result
        def managed_run(*args, **kwargs):
            return managed_backend._run(*args, **kwargs, database_env=database_env, scoped_docker=allow_docker)
        container_backend=None
        if allow_docker and docker_directory and docker_backend_host:
            import docker_gateway
            declaration=options.get('docker_fixture_contract')
            hosted=docker_gateway.requested_hosted_compatibility(root,project,'web_browser',
                **({'invocation':declaration} if declaration is not None else {}))
            automatic=bool(hosted and hosted['backend_port']=='auto')
            container_backend=lambda url: docker_gateway.reverse_backend(
                docker_directory,docker_backend_host,url,hosted_backend_auto=automatic)
        result = web_acceptance.run_browser(root, project, execute=execute,
                                            managed_run=managed_run, allow_docker=allow_docker,
                                            **({'container_backend':container_backend} if container_backend else {}),
                                            **({'isolated_display_name':isolated_display_name} if isolated_display_name else {}), **options)
    else:
        raise IsolationUnavailable('Unsupported worker operation')
    return result


if __name__ == '__main__':
    try:
        if sys.argv[1] == '--worker':
            _worker(sys.argv[2], sys.argv[3])
        elif sys.argv[1] == '--prepared':
            _enter(None, None, sys.argv[2:])
        else:
            _enter(sys.argv[1], sys.argv[2], sys.argv[3:])
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print('Gaston isolation setup failed: ' + str(exc), file=sys.stderr)
        sys.exit(125)
