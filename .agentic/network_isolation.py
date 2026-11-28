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

class IsolationUnavailable(RuntimeError):
    pass

def isolated_command(argv):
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
    return [unshare, '--user', '--map-root-user', '--net', '--pid',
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
    _restrict_sockets()
    os.execv(setpriv, [setpriv, '--bounding-set=-all', '--inh-caps=-all',
                         '--ambient-caps=-all', '--no-new-privs', '--', *argv])

if __name__ == '__main__':
    try:
        _enter(sys.argv[1], sys.argv[2], sys.argv[3:])
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print('Gaston isolation setup failed: ' + str(exc), file=sys.stderr)
        sys.exit(125)
