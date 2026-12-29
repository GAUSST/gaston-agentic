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
    from workspace_git import UNTRACKED_CACHES, is_excluded_path
    p=PurePosixPath(name)
    return (is_excluded_path(name) or bool(set(p.parts)&(_EXTRA_DIRS|UNTRACKED_CACHES))
            or p.name.casefold() in _SECRET_NAMES or p.suffix.casefold() in _SECRET_SUFFIXES)


def path_for(root):
    root=Path(root).resolve()
    path=project_state(root)/'local'/'filesystem-baseline.json'
    if any(p.is_symlink() for p in (path,path.parent,path.parent.parent)):
        raise ValueError('Unsafe linked filesystem baseline path')
    return path


def enrolled(root):
    return path_for(root).exists()


class _Changing(ValueError):
    """Another program wrote to the file while it was read."""


def _read_bytes(path, *, retain=False):
    """Read only an unchanged regular file; do not follow symbolic links.

    A hard link is an ordinary file with two names. Android builds, pnpm and uv
    create many, so their number says nothing about whether the content is safe.
    """
    initial=path.lstat()
    if not stat.S_ISREG(initial.st_mode):
        raise ValueError('Not a regular file: '+str(path))
    flags=os.O_RDONLY|getattr(os,'O_BINARY',0)|getattr(os,'O_NOFOLLOW',0)
    digest=hashlib.sha256();chunks=[];count=0
    def identity(s):
        return (s.st_dev,s.st_ino,s.st_mode,s.st_nlink,s.st_size,s.st_mtime_ns)
    with os.fdopen(os.open(path,flags),'rb') as handle:
        if identity(os.fstat(handle.fileno()))!=identity(initial):
            raise _Changing('File kept changing while it was read: '+str(path))
        for chunk in iter(lambda:handle.read(1024*1024),b''):
            digest.update(chunk);count+=len(chunk)
            if retain and count<=128*1024:chunks.append(chunk)
        if identity(os.fstat(handle.fileno()))!=identity(initial) or identity(path.lstat())!=identity(initial):
            raise _Changing('File kept changing while it was read: '+str(path))
    return {'value':digest.hexdigest(),'mode':stat.S_IMODE(initial.st_mode)},count,(b''.join(chunks) if retain and count<=128*1024 else None)


def scan(root, git_roots, unborn, *, known=(), ignored_too=False, stated=()):
    """Hash the project's own files, by the same rules as in a Git repository.

    Installed packages and what the project's .gitignore files cover are left
    out. known names files of the first snapshot: like committed files, they
    stay visible when a rule covers them later. stated names source files in
    output folders that somebody said they wrote.
    """
    from workspace_git import OUTPUT_FOLDERS, ignored_entries
    from stack_inventory import in_dependency_copy, is_dependency_copy
    root=Path(root).resolve();git_roots=set(git_roots);unborn=set(unborn)
    ignored=set() if ignored_too else ignored_entries(root,unborn)
    files={};visited=0;size=0;started=time.monotonic()
    def budget():
        if visited>MAX_ENTRIES or size>MAX_BYTES or time.monotonic()-started>MAX_SECONDS:
            raise ValueError('Filesystem evidence scan exceeded its file/byte/time budget; narrow the workspace or move generated data outside it')
    def fail_walk(exc):raise exc
    def record(path, *, chosen=False):
        nonlocal visited,size
        name=path.relative_to(root).as_posix()
        visited+=1;budget()
        if excluded(name) and not chosen:return
        if path.is_symlink():
            # Track the link itself, never the target or its contents.
            files[name]={'value':'symlink:'+os.readlink(path),'mode':0}
            return
        if path.resolve()!=path:
            raise ValueError('Unresolved linked filesystem input: '+name)
        for attempt in range(3):
            try:
                info=path.lstat()
                if not stat.S_ISREG(info.st_mode):
                    # A socket or pipe of a running program has no content to review.
                    files[name]={'value':'non-regular','mode':0}
                    return
                # Bound the read before opening potentially huge data files.
                if info.st_size>MAX_BYTES-size:
                    raise ValueError('Filesystem evidence byte budget exceeded at '+name)
                entry,n,_=_read_bytes(path)
                break
            except FileNotFoundError:
                return  # A temporary file of a running program.
            except _Changing:
                if attempt==2:raise
                time.sleep(0.05)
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
        if here!=root and is_dependency_copy(here,dirs,names):
            dirs[:]=[];continue
        kept=[]
        for name in sorted(dirs):
            child=here/name
            if child in git_roots or child in ignored:continue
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
            if here/name in ignored:continue
            if in_output and excluded((here/name).relative_to(root).as_posix()):continue
            record(here/name)
    seen={}
    for name in set(known)-set(files):
        path=root/name
        # A link is recorded itself, but nothing is read through a linked folder.
        if (ignored and (path.is_symlink() or path.is_file()) and path.parent.resolve()==path.parent and not ignored.isdisjoint((path,*path.parents))
                and not in_dependency_copy(root,PurePosixPath(name).parent,seen)):
            record(path)
    for name in set(stated)-set(files):
        path=root/name
        if (os.path.lexists(path) and path.parent.resolve()==path.parent
                and not any(path.is_relative_to(repo) for repo in git_roots)):
            record(path,chosen=True)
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
            files=load(root)
            row=json.loads(path.read_text(encoding='utf-8'))
            if row.get('project_ignores') is not True:
                # Older releases also recorded packages and ignored files. Drop
                # them once, so that they are not reported as changed for good.
                from workspace_git import ignored_entries, installed_packages
                ignored=ignored_entries(root,unborn)
                packages=installed_packages(root,files)
                kept={name:entry for name,entry in files.items() if not excluded(name) and name not in packages
                      and ignored.isdisjoint((root/name,*(root/name).parents))}
                put(path,{**row,'files':kept,'project_ignores':True})
            return False
        files=scan(root,git_roots,unborn)
        put(path,{'version':1,'workspace':str(root),'files':files,'project_ignores':True})
        return True


def adopt(root,names):
    """Add files that come into view now, and nobody edited yet, to the first snapshot."""
    if not enrolled(root):return
    root=Path(root).resolve();path=path_for(root);files=load(root)
    for name in set(names)-set(files):
        target=root/name
        if target.is_file() and not target.is_symlink() and target.parent.resolve()==target.parent:
            files[name]=_read_bytes(target)[0]
    put_row={**json.loads(path.read_text(encoding='utf-8')),'files':files}
    from orchestration import put
    put(path,put_row)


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
        if new is None or new['value'].startswith('symlink:') or new['value']=='non-regular' or PurePosixPath(name).name.casefold()=='config.json':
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
