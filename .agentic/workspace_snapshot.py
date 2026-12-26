"""Private hash-only change tracking for explicitly initialized non-Git workspaces.

No hidden repository, source backup, staging or automatic rollback. Git-backed
portions continue to use Git. A bounded failed scan never becomes clean evidence.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import stat
import time

from project_layout import project_state

MAX_ENTRIES=100_000
MAX_BYTES=4*1024**3
MAX_SECONDS=60
_EXTRA_DIRS={'.gaston-dev-db','.fvm','.next','.nuxt','.cache','.pytest_cache',
             '.mypy_cache','__pycache__','.hg','.svn','coverage','playwright-report',
             'test-results','Pods','.pub-cache'}
_SECRET_NAMES={'id_rsa','id_ed25519','.npmrc','.pypirc','credentials.json',
               'secrets.json','service-account.json','lead-verification-token'}
_SECRET_SUFFIXES={'.pem','.key','.p12','.pfx','.keystore','.jks','.sqlite','.db'}


def excluded(name):
    from workspace_git import is_excluded_path
    p=PurePosixPath(name)
    return (is_excluded_path(name) or bool(set(p.parts)&_EXTRA_DIRS)
            or p.name.casefold() in _SECRET_NAMES or p.suffix.casefold() in _SECRET_SUFFIXES)


def path_for(root):
    root=Path(root).resolve()
    path=project_state(root)/'local'/'filesystem-baseline.json'
    if any(p.is_symlink() for p in (path,path.parent,path.parent.parent)):
        raise ValueError('Unsafe linked filesystem baseline path')
    return path


def enrolled(root):
    return path_for(root).exists()


def _read_bytes(path, *, retain=False):
    """Read only an unchanged regular file; do not follow or copy linked content."""
    initial=path.lstat()
    if not stat.S_ISREG(initial.st_mode) or initial.st_nlink!=1:
        raise ValueError('Non-regular or multiply linked filesystem input: '+path.name)
    flags=os.O_RDONLY|getattr(os,'O_BINARY',0)|getattr(os,'O_NOFOLLOW',0)
    digest=hashlib.sha256();chunks=[];count=0
    def identity(s):
        return (s.st_dev,s.st_ino,s.st_mode,s.st_nlink,s.st_size,s.st_mtime_ns)
    with os.fdopen(os.open(path,flags),'rb') as handle:
        if identity(os.fstat(handle.fileno()))!=identity(initial):
            raise ValueError('Filesystem input changed while opening: '+path.name)
        for chunk in iter(lambda:handle.read(1024*1024),b''):
            digest.update(chunk);count+=len(chunk)
            if retain and count<=128*1024:chunks.append(chunk)
        if identity(os.fstat(handle.fileno()))!=identity(initial) or identity(path.lstat())!=identity(initial):
            raise ValueError('Filesystem input changed during scan: '+path.name)
    return {'value':digest.hexdigest(),'mode':stat.S_IMODE(initial.st_mode)},count,(b''.join(chunks) if retain and count<=128*1024 else None)


def scan(root, git_roots, unborn):
    from workspace_git import OUTPUT_FOLDERS
    from stack_inventory import is_dependency_copy
    root=Path(root).resolve();git_roots=set(git_roots);unborn=set(unborn)
    files={};visited=0;size=0;started=time.monotonic()
    def budget():
        if visited>MAX_ENTRIES or size>MAX_BYTES or time.monotonic()-started>MAX_SECONDS:
            raise ValueError('Filesystem evidence scan exceeded its file/byte/time budget; narrow the workspace or move generated data outside it')
    def fail_walk(exc):raise exc
    def record(path):
        nonlocal visited,size
        name=path.relative_to(root).as_posix()
        visited+=1;budget()
        if excluded(name):return
        if path.is_symlink():
            # Track the link itself, never the target or its contents.
            files[name]={'value':'symlink:'+os.readlink(path),'mode':0}
            return
        if path.resolve()!=path:
            raise ValueError('Unresolved linked filesystem input: '+name)
        # Bound the read before opening potentially huge data files.
        if path.stat().st_size>MAX_BYTES-size:
            raise ValueError('Filesystem evidence byte budget exceeded at '+name)
        entry,n,_=_read_bytes(path)
        files[name]=entry;size+=n;budget()
    for current,dirs,names in os.walk(root,topdown=True,followlinks=False,onerror=fail_walk):
        here=Path(current)
        visited+=1;budget()
        if any(here.is_relative_to(repo) for repo in git_roots):
            dirs[:]=[];continue
        if ('.git' in dirs or '.git' in names) and here not in unborn:
            if here!=root and is_dependency_copy(here,dirs,names):
                # A cloned SDK is not project source, so it is not in repositories().
                dirs[:]=[];continue
            raise ValueError('Existing Git metadata could not be inspected: '+here.relative_to(root).as_posix()+'; preserve it and repair Git access')
        kept=[]
        for name in sorted(dirs):
            child=here/name
            if child in git_roots:continue
            if excluded(child.relative_to(root).as_posix()):
                # Build output is skipped file by file: source may live beside it.
                if name in OUTPUT_FOLDERS and not child.is_symlink():kept.append(name)
                continue
            if child.is_symlink():record(child)
            elif child.resolve()!=child:raise ValueError('Unresolved linked directory: '+child.relative_to(root).as_posix())
            else:kept.append(name)
        dirs[:]=kept
        in_output=bool(OUTPUT_FOLDERS.intersection(here.relative_to(root).parts))
        for name in sorted(names):
            if in_output and excluded((here/name).relative_to(root).as_posix()):continue
            record(here/name)
    return files


def load(root):
    path=path_for(root)
    try:row=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError) as exc:
        raise ValueError('Filesystem review baseline missing or unreadable; run dev init before further edits') from exc
    if not isinstance(row,dict) or row.get('version')!=1 or row.get('workspace')!=str(Path(root).resolve()) or not isinstance(row.get('files'),dict):
        raise ValueError('Invalid filesystem review baseline; preserve it for diagnosis')
    for name,entry in row['files'].items():
        p=PurePosixPath(name)
        if p.is_absolute() or '..' in p.parts or not p.parts or '\\' in name or not isinstance(entry,dict) or not isinstance(entry.get('value'),str) or not isinstance(entry.get('mode'),int):
            raise ValueError('Invalid filesystem review baseline entry')
    return row['files']


def initialize(root,git_roots,unborn):
    root=Path(root).resolve();path=path_for(root)
    from orchestration import mutation_guard,put
    with mutation_guard(root):
        if path.exists():
            load(root)
            return False
        files=scan(root,git_roots,unborn)
        put(path,{'version':1,'workspace':str(root),'files':files})
        return True


def delta(root,before,after,git_roots):
    return {name:after[name]['value'] if name in after else 'deleted'
            for name in sorted(set(before)|set(after))
            if not any((root/name).is_relative_to(repo) for repo in git_roots)
            and before.get(name)!=after.get(name)}


def fingerprint(files,*,review_documents=(),indices=None,scope=(),root=None):
    from acceptance_audit import review_only_document
    def included(name):
        return ((not scope or any((root/name).is_relative_to(p) for p in scope))
                and not (name in review_documents and review_only_document(name)
                         and not files[name]['value'].startswith('symlink:')))
    payload={'files':{name:entry for name,entry in files.items() if included(name)},
             'unborn_indices':indices or {}}
    return hashlib.sha256(json.dumps(payload,sort_keys=True,ensure_ascii=True,separators=(',',':')).encode()).hexdigest()


def review(root,before,after,changes):
    """Show actual hash transitions; never pretend historical bytes were saved."""
    lines=['### FILESYSTEM BASELINE (hash-only; original source bytes not retained)']
    details=[]
    for name in changes:
        old=before.get(name);new=after.get(name)
        label='added' if old is None else 'deleted' if new is None else 'modified'
        lines.append(label+' '+name+' '+str(old or '-')+' -> '+str(new or '-'))
        if new is None or new['value'].startswith('symlink:') or PurePosixPath(name).name.casefold()=='config.json':
            continue
        path=root/name
        if path.resolve()!=path or path.stat().st_size>128*1024:continue
        entry,_,raw=_read_bytes(path,retain=True)
        if entry!=new:raise ValueError('Filesystem evidence changed during review: '+name)
        if raw is None or b'\0' in raw:continue
        try:source=raw.decode('utf-8')
        except UnicodeError:continue
        details.append('### CURRENT SOURCE: '+name+'\n'+source)
    return '\n'.join(details),'\n'.join(lines)
