"""Linux direct-IP network isolation primitive for managed verification.

This boundary isolates direct IP traffic and prevents access to host Unix
sockets. It is not a filesystem sandbox. Never fall back to an unrestricted
command when namespace or socket-filter setup fails.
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

class IsolationUnavailable(RuntimeError):
    pass

def isolated_command(argv, *, preserve_uid=False):
    """Return an argv that creates a private network and PID namespace."""
    if sys.platform != 'linux':
        raise IsolationUnavailable('Native network isolation is not implemented on this OS')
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
    return [unshare, '--user', *mapping, '--net', '--pid',
            '--fork', '--kill-child', '--',
            sys.executable, '-I', str(Path(__file__).resolve()), ip, setpriv, *map(str, argv)]

def _restrict_sockets():
    # A network namespace alone does not prevent connections to host Unix
    # sockets (including Docker and system resolver services). Filter creation
    # of those sockets before any project command is invoked.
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
        # Permit IP sockets in this loopback-only namespace, and netlink for
        # ordinary interface discovery (for example Java getifaddrs).
        for family in range(46):
            if family not in (socket.AF_INET, socket.AF_INET6, socket.AF_NETLINK):
                rule('socket', Compare(0, 4, family, 0), required=True)  # EQ
        rule('socket', Compare(0, 5, 46, 0), required=True)  # GE
        # AF_UNIX socketpair creates a private pair, not a host connection.
        rule('socketpair', Compare(0, 1, socket.AF_UNIX, 0), required=True)  # NE
        # Block alternative async socket creation and namespace joining.
        for name in ('io_uring_setup', 'io_uring_enter', 'io_uring_register', 'setns'):
            rule(name)
        if lib.seccomp_load(ctx) != 0:
            raise IsolationUnavailable('Could not activate socket restrictions')
    finally:
        lib.seccomp_release(ctx)


def _enter(ip, setpriv, argv):
    # The trusted helper runs only inside the freshly created namespace.
    # Refuse to run project code if the namespace has any external interface.
    if {name for _, name in socket.if_nameindex()} != {'lo'}:
        raise IsolationUnavailable('Expected a loopback-only network namespace')
    subprocess.run([ip, 'link', 'set', 'lo', 'up'], check=True,
                   stdin=subprocess.DEVNULL, timeout=10)
    drop = [setpriv, '--bounding-set=-all', '--inh-caps=-all',
            '--ambient-caps=-all', '--no-new-privs', '--']
    if '--worker' in argv:
        request = json.loads(argv[argv.index('--worker')+2])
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
    _restrict_sockets()
    os.execv(setpriv, [*drop, *argv])

def blocked(reason, *, unknown=False):
    return {'status': 'blocked', 'reason_code': 'NETWORK_ISOLATION_UNAVAILABLE',
            'reason': reason, 'network_allowed': False, 'network_policy': 'offline',
            'network_enforced': None if unknown else False,
            'network_usage': 'unknown' if unknown else 'not_executed',
            'network_attempted': None if unknown else False,
            'network_scope': 'No verified isolated execution'}


def run_worker(operation, root, relative_path, *, options, timeout, allow_docker=False):
    """Execute a complete engine-owned verification inside one namespace.

    All app/readiness/API processes share its private loopback. An isolated
    worker is required; never retry the operation directly on the host.
    """
    if operation not in ('backend', 'api', 'web_browser', 'native_tests'):
        return blocked('Unsupported isolation operation')
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import offline_postgres
    try:
        database = offline_postgres.requested(root, relative_path, operation, options)
    except (OSError, TypeError, ValueError, AttributeError) as exc:
        return {**blocked('Invalid PostgreSQL fixture or project descriptor: '+str(exc)),
                'reason_code': 'POSTGRES_FIXTURE_UNAVAILABLE'}
    if allow_docker:
        import docker_gateway
        if database:
            return {**blocked('Choose either the native PostgreSQL descriptor or scoped Docker for this check'),
                    'reason_code':'DOCKER_FIXTURE_CONFLICT'}
        if operation=='backend' and options.get('goal')=='test-compile':
            return blocked('Compile-only checks do not require Docker')
        try:
            with docker_gateway.session() as broker:
                result = _run_worker(operation, root, relative_path, options, timeout, None, None,
                                     docker_directory=str(broker.directory))
                images=sorted(broker.image_ids)
            return {**result,'docker_allowed':True,'docker_scope':'cached owned containers on isolated internal bridge',
                    'docker_images':images,'docker_cleanup':'complete'}
        except (docker_gateway.GatewayError,OSError,ValueError) as exc:
            return {**blocked('Scoped Docker verification unavailable: '+str(exc)),
                    'reason_code':'DOCKER_FIXTURE_UNAVAILABLE','docker_allowed':True,
                    'docker_cleanup':'unconfirmed'}
    # Parent owns the data directory, so it can remove it even after a worker
    # timeout kills the private PID namespace. No existing DB is touched.
    try:
        with tempfile.TemporaryDirectory(prefix='gaston-postgres-') if database else _no_directory() as directory:
            return _run_worker(operation, root, relative_path, options, timeout, database, directory)
    except OSError:
        return {**blocked('Could not prepare or remove owned PostgreSQL fixture directory'),
                'reason_code': 'POSTGRES_FIXTURE_UNAVAILABLE'}


def _no_directory():
    from contextlib import nullcontext
    return nullcontext(None)


def _run_worker(operation, root, relative_path, options, timeout, database, directory, *, docker_directory=None):
    try:
        payload = json.dumps({'root': str(Path(root).resolve()),
                              'project': relative_path, 'options': options,
                              'database': database, 'database_directory': directory,
                              'docker_directory': docker_directory})
        argv = isolated_command([sys.executable, '-I', str(Path(__file__).resolve()),
                                 '--worker', operation, payload], preserve_uid=database is not None)
    except (IsolationUnavailable, OSError, TypeError, ValueError) as exc:
        return blocked(str(exc))
    env = os.environ.copy()
    # The trusted setup executable must not load caller-selected libraries.
    for key in tuple(env):
        if key.startswith(('LD_', 'DYLD_')):
            env.pop(key, None)
    try:
        result = subprocess.run(argv, cwd=Path(root).resolve(), env=env,
                                stdin=subprocess.DEVNULL, capture_output=True,
                                encoding='utf-8', errors='replace', timeout=timeout + (120 if database else 0))
    except subprocess.TimeoutExpired:
        return blocked('Isolated verification timed out; no unrestricted retry', unknown=True)
    except OSError as exc:
        return blocked('Could not start isolated verification: ' + type(exc).__name__)
    if result.returncode != 0:
        return blocked('Isolation setup or isolated worker failed. Check user namespaces, '
                       'util-linux, iproute2 and libseccomp; no unrestricted retry', unknown=True)
    try:
        record = json.loads(result.stdout)
        if not isinstance(record, dict) or record.get('status') not in ('pass', 'fail', 'blocked'):
            raise ValueError('Invalid isolated worker response')
    except (ValueError, TypeError):
        return blocked('Could not verify isolated worker response', unknown=True)
    scope = ('Linux private network/PID namespace; scoped cached Docker fixtures on an internal isolated bridge; '
             'no host socket or image pulls; trusted local images, not a filesystem sandbox') if docker_directory else (
             'Linux private network/PID namespace and socket restrictions; loopback only; not a filesystem sandbox')
    return {**record, 'network_allowed': False, 'network_policy': 'offline',
            'network_enforced': True, 'docker_allowed':bool(docker_directory),
            'network_scope':scope}


def _worker(operation, payload):
    # Verify the child is inside the expected boundary before importing any
    # verification code. The parent never accepts an unstructured response.
    if {name for _, name in socket.if_nameindex()} != {'lo'}:
        raise IsolationUnavailable('Worker does not have a private network namespace')
    try:
        probe = socket.socket(socket.AF_UNIX)
    except PermissionError:
        pass
    else:
        probe.close()
        raise IsolationUnavailable('Worker socket restriction is not active')
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    request = json.loads(payload)
    root = Path(request['root'])
    project = request['project']
    options = request['options']
    import offline_postgres
    try:
        database = offline_postgres.requested(root, project, operation, options)
        if database != request.get('database'):
            raise offline_postgres.FixtureUnavailable('PostgreSQL descriptor changed during verification')
        with offline_postgres.fixture(database, request.get('database_directory')) as (database_env, evidence):
            result = _execute_worker(operation, root, project, options, database_env,
                                     allow_docker=bool(request.get('docker_directory')))
        if evidence is not None:
            result['database_fixture'] = evidence
    except (offline_postgres.FixtureUnavailable, OSError, ValueError, TypeError) as exc:
        result = {'status': 'blocked', 'reason_code': 'POSTGRES_FIXTURE_UNAVAILABLE',
                  'reason': str(exc), 'database_fixture': {'kind': 'isolated_postgresql',
                  'docker_access': False, 'cleanup': 'unconfirmed'}}
    print(json.dumps(result, ensure_ascii=True))


def _execute_worker(operation, root, project, options, database_env, *, allow_docker=False):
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
            result = web_acceptance.execute_owned(argv, cwd=cwd, env=env, timeout=timeout,
                                                  log_dir=project_state(root)/'local/verification-logs')
            if isinstance(result.get('log_path'), str):
                try:
                    result['log_path'] = Path(result['log_path']).resolve().relative_to(root.resolve()).as_posix()
                except (OSError, ValueError):
                    result.pop('log_path', None)
            return result
        def managed_run(*args, **kwargs):
            return managed_backend._run(*args, **kwargs, database_env=database_env, scoped_docker=allow_docker)
        result = web_acceptance.run_browser(root, project, execute=execute,
                                            managed_run=managed_run, **options)
    else:
        raise IsolationUnavailable('Unsupported worker operation')
    return result


if __name__ == '__main__':
    try:
        if sys.argv[1] == '--worker':
            _worker(sys.argv[2], sys.argv[3])
        else:
            _enter(sys.argv[1], sys.argv[2], sys.argv[3:])
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print('Gaston isolation setup failed: ' + str(exc), file=sys.stderr)
        sys.exit(125)
