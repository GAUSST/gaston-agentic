"""Linux direct-IP network isolation primitive for managed verification.

This is a subprocess boundary, not a filesystem or IPC sandbox. Host Unix
sockets and other host-mediated services require separate isolation. Never
fall back to an unrestricted command when namespace setup fails.
"""
from __future__ import annotations
import os
from pathlib import Path
import shutil
import subprocess
import sys
import socket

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

def _enter(ip, setpriv, argv):
    # The trusted helper runs only inside the freshly created namespace.
    # Refuse to run project code if the namespace has any external interface.
    if {name for _, name in socket.if_nameindex()} != {'lo'}:
        raise IsolationUnavailable('Expected a loopback-only network namespace')
    subprocess.run([ip, 'link', 'set', 'lo', 'up'], check=True,
                   stdin=subprocess.DEVNULL, timeout=10)
    os.execv(setpriv, [setpriv, '--bounding-set=-all', '--inh-caps=-all',
                         '--ambient-caps=-all', '--no-new-privs', '--', *argv])

if __name__ == '__main__':
    try:
        _enter(sys.argv[1], sys.argv[2], sys.argv[3:])
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print('Gaston isolation setup failed: ' + str(exc), file=sys.stderr)
        sys.exit(125)
