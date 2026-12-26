"""Disposable, native PostgreSQL for a loopback-only verification worker.

No Docker socket, host database, package installation, or external service is
used. Only an explicit project descriptor enables this fixture. The application
must opt into its test-only JDBC settings instead of starting Testcontainers.
"""
from __future__ import annotations

from contextlib import contextmanager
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
import time

DESCRIPTOR = 'gaston-postgres.json'
ENV_KEYS = ('GASTON_TEST_DB_MODE', 'GASTON_TEST_JDBC_URL', 'GASTON_TEST_DB_HOST',
            'GASTON_TEST_DB_PORT', 'GASTON_TEST_DB_NAME', 'GASTON_TEST_DB_USER',
            'GASTON_TEST_DB_PASSWORD')
SYSTEM_PATH = '/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'


class FixtureUnavailable(RuntimeError):
    pass


def descriptor(project):
    path = Path(project)/DESCRIPTOR
    if path.is_symlink():
        raise ValueError('Linked PostgreSQL fixture descriptor is not supported')
    if not path.exists():
        return None
    if not path.is_file():
        raise ValueError('Expected a regular gaston-postgres.json')
    cfg = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(cfg, dict) or set(cfg) != {'major'} or type(cfg['major']) is not int or not 14 <= cfg['major'] <= 99:
        raise ValueError('gaston-postgres.json must specify exactly one PostgreSQL major version (integer >= 14)')
    return cfg['major']


def requested(root, project, operation, options):
    if operation == 'backend' and options.get('goal') == 'test-compile':
        return None
    root = Path(root).resolve()
    if not isinstance(project, str) or Path(project).is_absolute() or '..' in Path(project).parts:
        return None  # Existing verification runner diagnoses invalid project.
    folder = (root/project).resolve()
    if not folder.is_relative_to(root) or not folder.is_dir():
        return None
    if operation == 'web_browser':
        # Use the same explicit backend association as the browser runner.
        import web_acceptance
        backend = web_acceptance._backend_for(root, folder)
        if backend is None:
            return None
        folder = (root/backend).resolve()
    major = descriptor(folder)
    return {'project': folder.relative_to(root).as_posix(), 'major': major} if major else None


def binaries(major):
    # Do not execute project-controlled PATH entries or download missing tools.
    dirs = [Path('/usr/lib/postgresql')/str(major)/'bin',
            Path('/usr/local/pgsql/bin'), Path('/usr/bin'), Path('/usr/local/bin')]
    if sys.platform == 'darwin':
        dirs = [Path('/opt/homebrew/opt')/f'postgresql@{major}'/'bin', Path('/usr/local/opt')/f'postgresql@{major}'/'bin',
                Path('/Applications/Postgres.app/Contents/Versions')/str(major)/'bin', *dirs]
    for folder in dirs:
        paths = {name: folder/name for name in ('postgres', 'initdb', 'psql')}
        if all(path.is_file() and os.access(path, os.X_OK) for path in paths.values()):
            return {name: str(path.resolve()) for name, path in paths.items()}
    raise FixtureUnavailable(f'PostgreSQL {major} server tools are not installed; install separately with approval')


def clean_environment(env, fixture):
    # Only the engine can supply the fixture values. No inherited fixture or
    # production database/Docker configuration is passed in fixture mode.
    for key in tuple(env):
        if key in ENV_KEYS or (fixture and (key.startswith(('DOCKER_', 'TESTCONTAINERS_', 'SPRING_DATASOURCE_', 'PG', 'DB_')) or key == 'DATABASE_URL')):
            env.pop(key, None)
    if fixture:
        env.update(fixture)
    return env


def _checked(argv, env, *, timeout=60):
    try:
        completed = subprocess.run(argv, env=env, stdin=subprocess.DEVNULL,
                                   capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise FixtureUnavailable('PostgreSQL fixture command did not complete: '+type(exc).__name__) from exc
    if completed.returncode:
        raise FixtureUnavailable('PostgreSQL fixture command failed: '+Path(argv[0]).name)
    return completed.stdout.strip()


@contextmanager
def fixture(spec, directory):
    """Run inside the existing restricted worker, as a non-root mapped UID."""
    if spec is None:
        yield None, None
        return
    if os.geteuid() == 0:
        raise FixtureUnavailable('Native PostgreSQL requires a non-root developer account')
    tools = binaries(spec['major'])
    directory = Path(directory)
    if not directory.is_dir() or directory.is_symlink():
        raise FixtureUnavailable('Missing owned PostgreSQL fixture directory')
    env = {'PATH': SYSTEM_PATH, 'HOME': str(directory), 'LC_ALL': 'C', 'TZ': 'UTC'}
    version = _checked([tools['postgres'], '--version'], env, timeout=10)
    if not re.search(r'\b'+str(spec['major'])+r'(?:\.|\b)', version):
        raise FixtureUnavailable('Installed PostgreSQL server does not match the pinned major')
    password = secrets.token_hex(24)
    pwfile = directory/'password'
    fd = os.open(pwfile, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as stream:
        stream.write(password+'\n')
    data = directory/'data'
    try:
        _checked([tools['initdb'], '-D', str(data), '--username=gaston',
                  '--auth-local=trust', '--auth-host=scram-sha-256',
                  '--pwfile='+str(pwfile), '--no-locale', '--encoding=UTF8'], env)
    finally:
        pwfile.unlink(missing_ok=True)
    # A private namespace has no other verification worker. Only its loopback
    # is reachable; PostgreSQL must not create a filesystem Unix socket.
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    db_env = {**env, 'PGHOST': '127.0.0.1', 'PGPORT': str(port),
              'PGUSER': 'gaston', 'PGPASSWORD': password, 'PGCONNECT_TIMEOUT': '2'}
    client = [tools['psql'], '-X', '--no-password', '--dbname=postgres',
              '-v', 'ON_ERROR_STOP=1', '-At']
    process = None
    evidence = {'kind': 'isolated_postgresql', 'major': spec['major'],
                'version': version, 'project': spec['project'],
                'fresh': True, 'docker_access': False, 'cleanup': 'pending'}
    try:
        with (directory/'postgres.log').open('wb') as log:
            process = subprocess.Popen([tools['postgres'], '-D', str(data), '-h', '127.0.0.1',
                                        '-p', str(port), '-k', '', '-c', 'ssl=off'],
                                       env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            deadline = time.monotonic()+30
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    if _checked(client+['-c', 'SELECT 1'], db_env, timeout=3) == '1':
                        break
                except FixtureUnavailable:
                    pass
                time.sleep(.25)
            else:
                raise FixtureUnavailable('Disposable PostgreSQL did not become ready')
            _checked(client+['-c', 'CREATE DATABASE gaston_test'], db_env, timeout=10)
            values = dict(zip(ENV_KEYS, ('isolated_postgres',
                f'jdbc:postgresql://127.0.0.1:{port}/gaston_test', '127.0.0.1', str(port),
                'gaston_test', 'gaston', password)))
            yield values, evidence
    except OSError as exc:
        raise FixtureUnavailable('Could not start disposable PostgreSQL: '+type(exc).__name__) from exc
    finally:
        if process is not None:
            if process.poll() is None:
                process.send_signal(signal.SIGINT)  # Fast, orderly owned shutdown.
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                    raise FixtureUnavailable('Could not confirm orderly PostgreSQL shutdown')
            if process.returncode != 0:
                raise FixtureUnavailable('PostgreSQL exited unexpectedly; fixture evidence is not valid')
            evidence['cleanup'] = 'complete'


def docker_blocked(output):
    """Only classify a specific Docker/socket failure, not generic test errors."""
    return bool(re.search(r'docker|testcontainers', output, re.I) and
                re.search(r'Operation not permitted|Could not find a valid Docker environment|'
                          r'Docker environment discovery failed|Docker host.*not listening', output, re.I))


DOCKER_REMEDY = ('Offline isolation forbids access to the host Docker daemon. '
                 'For existing Testcontainers tests, request allow_docker=true with fresh scoped Docker approval. '
                 'The local gateway uses only cached disposable images and isolated test ports. '
                 'Alternatively use the reviewed native PostgreSQL fixture. Do not approve Internet access as a workaround.')
