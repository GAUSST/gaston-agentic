"""Direct developer-only entry of a local single-token credential.

No value is accepted in argv or MCP, printed, or stored in task records.
This is not a secrets manager or a filesystem sandbox.
"""
from __future__ import annotations
import getpass
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import warnings

import orchestration as orch

_NAME=re.compile(r'[A-Za-z_][A-Za-z0-9_]{0,127}\Z')
_VALUE=re.compile(r'[A-Za-z0-9_./:+~=@%\-]{1,4096}\Z')
_MAX_BYTES=1024*1024


def _target(root, relative, name):
    root=Path(root).resolve()
    if not isinstance(name,str) or not _NAME.fullmatch(name):
        raise ValueError('Expected one environment variable name')
    rel=Path(orch.relative_path(root,relative))
    if rel.name != '.env.local' or any(p.casefold().startswith('.env') for p in rel.parts[:-1]):
        raise ValueError('Credential entry supports exactly an application .env.local file')
    # Reuse the normal protected-directory, containment and link checks on a
    # non-secret sibling name. The actual target gets independent link checks.
    parent=root/rel.parent
    probe=parent/'gaston-local-env-path-check'
    orch.path_for(root,probe.relative_to(root).as_posix())
    dest=root/rel
    if not parent.is_dir() or dest.is_symlink() or dest.resolve()!=dest:
        raise ValueError('Expected an existing application directory and a nonlinked local file')
    if dest.exists() and (not dest.is_file() or dest.stat().st_nlink!=1 or dest.stat().st_size>_MAX_BYTES):
        raise ValueError('Expected a bounded regular single-link local file')
    # An ignored, untracked path is mandatory. No Git mutations or auto-ignore.
    env={k:v for k,v in os.environ.items() if not k.upper().startswith('GIT_')}
    env.update(GIT_OPTIONAL_LOCKS='0',GIT_TERMINAL_PROMPT='0')
    def git(*args):
        return subprocess.run(['git',*args],cwd=parent,env=env,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,timeout=15,check=False)
    repo=git('rev-parse','--show-toplevel')
    if repo.returncode!=0 or not Path(os.fsdecode(repo.stdout).strip()).resolve().is_relative_to(root):
        raise ValueError('Local environment file must belong to a Git repository inside this project')
    if git('check-ignore','-q','--',dest.name).returncode!=0:
        raise ValueError('First ensure this exact .env.local file is ignored and not tracked by Git')
    return dest


def _snapshot(dest, name):
    before=dest.read_bytes() if dest.exists() else None
    if before is not None:
        if len(before)>_MAX_BYTES or b'\x00' in before:
            raise ValueError('Local file is not a supported bounded text environment file')
        try:before.decode('utf-8')
        except UnicodeError:raise ValueError('Local file must be UTF-8') from None
        pattern=rb'(?m)^[ \t]*(?:export[ \t]+)?'+name.encode('ascii')+rb'[ \t]*='
        if re.search(pattern,before):
            raise ValueError('Variable already exists; use your local editor to replace it')
    return before


def _write(root, relative, name, value, before):
    if not isinstance(value,str) or not _VALUE.fullmatch(value):
        raise ValueError('Expected a nonempty single-token API key; complex values need a local editor')
    with orch.mutation_guard(root):
        dest=_target(root,relative,name)
        from verification_coordination import assert_write_allowed
        path=dest.relative_to(Path(root).resolve()).as_posix()
        assert_write_allowed(root,[path])
        for worker in orch.active_builders(root):
            if not worker.get('scope') or orch.overlaps([path],worker['scope']):
                raise ValueError('Local configuration overlaps an active Builder')
        if _snapshot(dest,name)!=before:
            raise ValueError('Local file changed during credential entry; retry after reviewing it locally')
        data=before or b''
        # Preserve existing bytes and newline style; never rewrite other values.
        newline=b'\r\n' if b'\r\n' in data else b'\n'
        if data and not data.endswith(b'\n'):data+=newline
        data+=name.encode('ascii')+b'='+value.encode('ascii')+newline
        fd,temp=tempfile.mkstemp(prefix='.env.local.gaston-',dir=dest.parent)
        try:
            # Restrict the empty staging file before any credential bytes are
            # written; on Windows this removes inherited broad ACLs.
            os.close(fd)
            from platform_compat import protect_private_path
            protect_private_path(Path(temp))
            with open(temp,'wb') as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            if _target(root,relative,name)!=dest or _snapshot(dest,name)!=before:
                raise ValueError('Local file changed before publication; no write performed')
            os.replace(temp,dest)
        finally:
            if os.path.exists(temp):os.unlink(temp)


def main(root, relative, name):
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise ValueError('Credential entry requires a direct interactive developer terminal; never pipe a value')
    dest=_target(root,relative,name)
    before=_snapshot(dest,name)
    print('Add one local variable to '+str(dest.relative_to(Path(root).resolve()))+
          '. The value is not echoed or passed to Gaston agents.',file=sys.stderr)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter('error',getpass.GetPassWarning)
            value=getpass.getpass(name+': ')
    except (EOFError,KeyboardInterrupt,getpass.GetPassWarning):
        raise ValueError('Local credential entry cancelled or hidden input unavailable') from None
    _write(root,relative,name,value,before)
    print('Local variable configured; value not displayed. Restart the application if required.')
    return 0
