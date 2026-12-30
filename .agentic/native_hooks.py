#!/usr/bin/env python3
"""Project-only native CLI hooks; NO unregistered conversations are acted upon.

Hook handlers do no model calls and take no action on application code.
The two registered session IDs in the local registry are the ONLY allowlist.
"""
from __future__ import annotations
from project_layout import project_root, project_state, runtime_script, central_mode
import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
try:
    import tomllib
except ImportError:
    try:
        import tomli as tomllib
    except ImportError:
        # Existing source-overlay updates retain their original bootstrap.
        # Its pip may already include a compatible TOML parser. Never install
        # dependencies or attempt online access merely to inspect hook trust.
        try:
            from pip._vendor import tomli as tomllib
        except ImportError:
            tomllib = None

ROOT = project_root()
LOCAL = project_state(ROOT) / 'local' / 'native-hooks'
REGISTRY = project_state(ROOT) / 'local' / 'sessions.json'
SIGNAL = 'AGENTIC_FEEDBACK_READY'
REVIEW_SIGNAL = 'AGENTIC_REVIEW_READY'


def atomic_json(path: Path, obj: dict):
    """Replace an entire hook/session record so readers never see partially written JSON."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.hook-', dir=path.parent)
    try:
        if os.name != 'nt': os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w', encoding='utf8') as handle:
            json.dump(obj, handle, ensure_ascii=False, indent=2)
            handle.flush(); os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary): os.unlink(temporary)


def in_workspace(cwd: object) -> bool:
    """A conversation belongs to this project wherever its shell has moved inside it.

    Claude Code reports the current shell folder, so an exact comparison turned
    every guard off after one `cd backend`. Provider worktrees are separate
    checkouts used by native subagents and keep their own native rules.
    """
    if not isinstance(cwd, str) or not cwd:
        return False
    try:
        relative = Path(cwd).resolve().relative_to(ROOT.resolve())
    except (OSError, ValueError, RuntimeError):
        return False
    return relative.parts[:2] not in (('.claude', 'worktrees'), ('.codex', 'worktrees'))


def registered_role(provider: str, event: dict) -> str | None:
    """Resolve ONLY explicitly enrolled role+session+workspace combinations."""
    if provider not in ('codex','claude') or not isinstance(event,dict): return None
    if not REGISTRY.is_file(): return None
    try:
        from session_store import Store
        sid=event.get('session_id')
        if not isinstance(sid,str) or not in_workspace(event.get('cwd')): return None
        return Store(ROOT).enrolled_role(provider,sid)
    except (OSError,KeyError,ValueError,TypeError,RuntimeError):
        return None


def allowed(provider: str, event: dict) -> bool:
    return registered_role(provider,event) is not None


def claude_is_reviewer() -> bool:
    """Backward-compatible helper; event handlers use exact registered role."""
    try:
        cfg=json.loads((project_state(ROOT)/'config.json').read_text(encoding='utf8'))
        return cfg.get('preferences',{}).get('reviewer','claude')=='claude'
    except (OSError,ValueError,TypeError): return False


def active_file(provider: str, role: str | None = None) -> Path:
    return LOCAL / 'active' / (f'{provider}-{role}.json' if role else f'{provider}.json')


def session_active(provider: str, role: str | None = None) -> bool:
    """Reconcile dead owners before interpreting a hook marker as activity."""
    from session_store import Store
    store = Store(ROOT)
    from session_store import ROLES
    return any(store.active(provider, r) for r in ((role,) if role else ROLES))


# Direct file-edit tools are the role boundary, not a list of all capabilities.
# This cannot sandbox arbitrary approved shell commands or third-party plugins.
_DOCUMENT_SUFFIXES = frozenset({'.md', '.rst', '.adoc', '.txt'})
_NATIVE_FILE_EDITS = frozenset({'Edit', 'Write', 'MultiEdit', 'NotebookEdit', 'apply_patch', 'ApplyPatch'})
_LOCAL_FILESYSTEM_WRITES = frozenset({'mcp__filesystem__write_file', 'mcp__filesystem__edit_file',
                                      'mcp__filesystem__move_file', 'mcp__filesystem__create_directory'})


def _documentation_target(value: object, root: Path) -> bool:
    """Allow plain documentation below a docs directory, never hidden or linked paths."""
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        return False
    try:
        root = root.resolve()
        supplied = Path(value)
        path = supplied if supplied.is_absolute() else root / supplied
        relative = path.relative_to(root)
        if any(part.startswith('.') for part in relative.parts):
            return False
        if 'docs' not in relative.parts[:-1] or path.suffix.lower() not in _DOCUMENT_SUFFIXES:
            return False
        if path.resolve() != path or any((root / parent).is_symlink() for parent in (*relative.parents, relative)):
            return False
        return not path.exists() or (path.is_file() and path.stat().st_nlink == 1)
    except (OSError, ValueError, RuntimeError):
        return False


def block_native_builder_tool(event):
    """Protect workspace boundaries, not the Builder's advisory task scope.

    Native file operations do not require an active task or a predeclared
    filename. The actual changed paths remain subject to independent review.
    """
    from orchestration import path_for
    tool=str(event.get('tool_name',''))
    if tool not in _NATIVE_FILE_EDITS and tool not in _LOCAL_FILESYSTEM_WRITES:return
    try:
        paths=_event_edit_paths(tool,event)
        if not paths or any(not isinstance(name,str) for name in paths):
            raise ValueError('Unrecognized direct edit input')
        targets=[path_for(ROOT,name,scope=tool in ('mcp__filesystem__create_directory','mcp__filesystem__move_file')) for name in paths]
        from parallel_builders import assert_builder_edit
        assert_builder_edit(ROOT,os.environ.get('GASTON_BUILDER_TASK_ID'),[p.relative_to(ROOT.resolve()).as_posix() for p in targets])
    except (ValueError,OSError,RuntimeError,TypeError) as exc:
        print('Gaston Builder: '+str(exc),file=sys.stderr)
        raise SystemExit(2)


def _claude_memory_target(value, event, provider):
    """Allow the enrolled Claude project's native memory, not arbitrary hidden files."""
    if provider != 'claude' or not isinstance(value,str) or not Path(value).is_absolute():
        return False
    try:
        import token_intelligence as ti
        sid=event.get('session_id')
        transcript=ti._native_file('claude',sid)
        base=Path(os.environ.get('CLAUDE_CONFIG_DIR',str(Path.home()/'.claude'))).resolve()/'projects'
        if transcript is None:return False
        transcript=Path(transcript)
        if (transcript.resolve()!=transcript or transcript.parent.parent!=base
                or transcript.name!=str(sid)+'.jsonl'):
            return False
        if not any(row.get('sessionId')==sid and isinstance(row.get('cwd'),str)
                   and Path(row['cwd']).resolve()==ROOT.resolve() for row in ti._events(transcript)):
            return False
        memory=transcript.parent/'memory'
        path=Path(value)
        return (path.parent==memory and path.suffix.lower()=='.md' and not path.name.startswith('.')
                and memory.is_dir() and memory.resolve()==memory and path.resolve()==path
                and (not path.exists() or (path.is_file() and path.stat().st_nlink==1)))
    except (OSError,ValueError,RuntimeError,TypeError):
        return False


def _event_edit_paths(tool, event):
    """Read a relative edit path from the folder the provider reported it in."""
    paths = _native_edit_paths(tool, event.get('tool_input'))
    cwd = event.get('cwd')
    if not in_workspace(cwd) or Path(cwd).resolve() == ROOT.resolve():
        return paths
    return [os.path.normpath(Path(cwd).resolve() / name)
            if isinstance(name, str) and name and not Path(name).is_absolute() else name for name in paths]


def _native_edit_paths(tool, info):
    """Extract paths from known provider editing tools, not arbitrary shell."""
    if tool in ('apply_patch','ApplyPatch'):
        patch=info if isinstance(info,str) else None
        if isinstance(info,dict):
            values=[info[k] for k in ('command','patch','input') if k in info]
            if values and all(isinstance(v,str) and v==values[0] for v in values):
                patch=values[0]
        return re.findall(r'^\*\*\* (?:Add File:|Update File:|Delete File:|Move to:) (.+)$',
                          patch.strip().replace('\r\n','\n'),re.M) if isinstance(patch,str) else []
    if not isinstance(info,dict):return []
    if tool=='mcp__filesystem__move_file':return [info.get('source'),info.get('destination')]
    return [info.get('file_path') or info.get('path') or info.get('notebook_path')]


def block_native_reviewer_tool(event: dict, provider=None):
    """Coordinate known native writes; leave ordinary permissions to the provider.

    Native editors no longer require a Gaston text replacement API. Record the
    pre-edit hash for a matching Lead task so actual resulting changes can be
    captured at review. No grant of external, secret or production access.
    """
    tool=str(event.get('tool_name',''))
    if tool not in _NATIVE_FILE_EDITS and tool not in _LOCAL_FILESYSTEM_WRITES:return
    import orchestration as orch
    try:
        paths=_event_edit_paths(tool,event)
        if not paths or any(not isinstance(p,str) for p in paths):
            raise ValueError('Unrecognized direct edit input')
        names=[]
        for value in paths:
            if tool in ('Edit','Write','MultiEdit') and _claude_memory_target(value,event,provider):
                continue
            root=ROOT.resolve()
            raw=Path(value)
            lexical=raw if raw.is_absolute() else root/raw
            rel=lexical.relative_to(root)
            if '..' in rel.parts or any(part.casefold() in ('.aws','.azure','.gnupg','.kube','.docker','.npmrc','.netrc','.pypirc','.git-credentials') for part in rel.parts):
                raise ValueError('Protected or unsafe path: '+value)
            if any((root.joinpath(*rel.parts[:i])).is_symlink() for i in range(1,len(rel.parts)+1)):
                raise ValueError('Linked path: '+value)
            for setting,default in (('CLAUDE_CONFIG_DIR','.claude'),('CODEX_HOME','.codex')):
                profile=Path(os.environ.get(setting,str(Path.home()/default))).expanduser().resolve()
                if lexical.resolve().is_relative_to(profile):
                    raise ValueError('Protected provider state: '+value)
            target=orch.path_for(root,value,scope=tool in ('mcp__filesystem__create_directory','mcp__filesystem__move_file'))
            names.append(target.relative_to(ROOT.resolve()).as_posix())
        if names:
            with orch.mutation_guard(ROOT):
                orch.guard_native_lead_edits(ROOT,names)
    except (OSError,ValueError,RuntimeError,TypeError) as exc:
        print('Gaston Lead: '+str(exc),file=sys.stderr)
        raise SystemExit(2)


def claude_write_guard_configured(root: Path) -> bool:
    """Check whether the exact project's Claude PreToolUse hook is configured.

    This is configuration evidence, not a guarantee that provider hooks run.
    Native provider permissions remain authoritative when hooks are unavailable.
    """
    root = Path(root).resolve()
    try:
        data = json.loads((root / '.claude/settings.local.json').read_text(encoding='utf8'))
        if data.get('disableAllHooks') is True:
            return False
        for group in data.get('hooks', {}).get('PreToolUse', []):
            if group.get('matcher') not in (None, '', '*', '.*'):
                continue
            for hook in group.get('hooks', []):
                from platform_compat import parse_command
                args = _hook_command_args(hook.get('command', ''), 'claude')
                expected = hook_script(root)
                if hook.get('type') == 'command' and len(args) == 3 and Path(args[1]).resolve() == expected.resolve() and args[2] == 'claude':
                    return True
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return False


# Releases before the fixed entry only recognize hook paths shaped like
# versions/vX.Y.Z/gaston_engine/native_hooks.py. Keeping that shape lets them
# retarget the hooks after a rollback, and lets uninstall find them. No release
# can have this number, so the folder never collides with an installed one.
STABLE_HOOK_ENTRY = Path('versions/v0.0.0/gaston_engine/native_hooks.py')


def _base_hook_script() -> Path:
    """The hook file of the engine that the installer itself provided."""
    from importlib import metadata
    return Path(metadata.distribution('gaston-agentic-cli').locate_file('gaston_engine/native_hooks.py')).resolve()


def stable_hook_script(script: Path) -> Path:
    """Return the fixed hook path that runs this installed release, creating it if needed.

    Codex approves the exact hook command, so a fixed path keeps that approval
    across updates. A release without the entry, after a rollback, or an engine
    outside the version store keeps its own path.
    """
    from central_update import home
    from importlib import metadata
    script = Path(script).resolve()
    source = script.with_name('hook_entry.py')
    if source.is_symlink() or not source.is_file():
        return script
    base = home()
    if not (script.parent.parent.parent == base/'versions' and script.parent.name == 'gaston_engine'):
        try:
            if script != _base_hook_script():
                return script
        except metadata.PackageNotFoundError:
            return script
    entry = base/STABLE_HOOK_ENTRY
    if any(path.is_symlink() for path in (entry, entry.parent, entry.parent.parent, entry.parent.parent.parent)):
        raise OSError('Refusing linked Gaston hook entry: ' + str(entry))
    content = source.read_bytes()
    if not entry.is_file() or entry.read_bytes() != content:
        entry.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, temporary = tempfile.mkstemp(prefix='.hook-', dir=entry.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                stream.write(content)
                stream.flush(); os.fsync(stream.fileno())
            os.replace(temporary, entry)
        finally:
            if os.path.exists(temporary): os.unlink(temporary)
    return entry


def hook_script(root: Path) -> Path:
    """The file that this project's provider hooks must run."""
    if not central_mode():
        return Path(root).resolve()/'.agentic/native_hooks.py'
    return stable_hook_script(runtime_script('native_hooks.py'))


def refresh_central_provider_hooks(root: Path) -> dict:
    """Retarget only recognized Gaston hook paths for both native providers.

    Unrelated hooks and provider trust records are preserved. This function
    never creates or modifies Codex trust state.
    """
    if not central_mode():
        return {'claude':False,'codex':False}
    from central_update import home
    from importlib import metadata
    from platform_compat import parse_command
    root=Path(root).resolve()
    current=hook_script(root)
    try:
        base=_base_hook_script()
    except metadata.PackageNotFoundError:
        return {'claude':False,'codex':False}
    versions=home()/'versions'
    results={}
    for provider,relative in (('claude','.claude/settings.local.json'),('codex','.codex/hooks.json')):
        path=root/relative
        if not path.is_file() or path.is_symlink() or path.parent.is_symlink():
            results[provider]=False
            continue
        try:
            data=json.loads(path.read_text(encoding='utf-8'))
            if provider=='claude' and data.get('disableAllHooks'):
                results[provider]=False
                continue
            changed=False
            for event in ('SessionStart','SessionEnd','PreToolUse','Stop'):
                for group in data.get('hooks',{}).get(event,[]):
                    for hook in group.get('hooks',[]):
                        if hook.get('type')!='command':continue
                        args=_hook_command_args(hook.get('command',''),provider)
                        if len(args)!=3 or args[-1]!=provider:continue
                        old=Path(args[1])
                        if not old.is_absolute() or old.resolve()!=old or old==current:continue
                        known_base=old==base
                        known_version=False
                        if old.is_relative_to(versions):
                            parts=old.relative_to(versions).parts
                            known_version=(len(parts)==3 and bool(re.fullmatch(r'v\d+\.\d+\.\d+',parts[0]))
                                           and parts[1:]==('gaston_engine','native_hooks.py'))
                        # A previous immutable version may have been removed by
                        # cleanup or an interrupted repair. Its exact managed
                        # path is still recognizable and safe to retarget.
                        if not (known_base or known_version):continue
                        if known_base and not old.is_file():continue
                        hook['command']=hook_def(provider,event,str(current))['command']
                        changed=True
            if changed:atomic_json(path,data)
            results[provider]=changed
        except (OSError,ValueError,TypeError,AttributeError):
            results[provider]=False
    return results


def refresh_central_claude_hooks(root: Path) -> bool:
    """Backward-compatible Claude hook refresh entry point."""
    return refresh_central_provider_hooks(root).get('claude',False)


def receive(provider: str, event: dict) -> str:
    """Return a brief status for tests; hook CLI prints nothing to models."""
    role=registered_role(provider,event)
    if (event.get('hook_event_name')=='PreToolUse'
            and (role=='builder' or (role is None and os.environ.get('GASTON_BUILDER_TASK_ID')))
            and in_workspace(event.get('cwd'))):
        block_native_builder_tool(event)
    if role is None:
        if event.get('hook_event_name')=='PreToolUse' and in_workspace(event.get('cwd')):
            from session_store import Store
            store=Store(ROOT)
            for candidate in ('claude','codex'):
                with store.guard(candidate,'reviewer'):
                    _,_,owner,_=store._records(candidate,'reviewer')
                    if owner and os.environ.get('GASTON_SESSION_LEASE') and owner.get('lease')==os.environ.get('GASTON_SESSION_LEASE'):
                        print('Unregistered fork of the managed Lead: close this conversation; no tool execution.',file=sys.stderr)
                        raise SystemExit(2)
        return 'ignored'
    kind = event.get('hook_event_name')
    sid = event.get('session_id')
    if role == 'reviewer' and kind in ('SessionStart','PreToolUse','Stop'):
        from session_store import Store
        store = Store(ROOT)
        with store.lead_gate():
            # Managed roles must not overwrite an active Lead's marker. Native
            # sessions that were opened manually have no matching lease.
            for candidate in ('claude','codex'):
                with store.guard(candidate,'reviewer'):
                    _, _, owner, activity = store._records(candidate,'reviewer')
                    lease = os.environ.get('GASTON_SESSION_LEASE')
                    if owner and (candidate != provider or not lease or owner.get('lease') != lease):
                        if kind == 'PreToolUse':
                            print('Gaston Lead ownership conflict. Close the stale native chat; no task state was changed.',file=sys.stderr)
                            raise SystemExit(2)
                        return 'conflicting-lead-lease'
                    if activity and (candidate != provider or activity.get('session_id') != sid or activity.get('lease') != lease):
                        if kind == 'PreToolUse':
                            print('Gaston Lead activity conflict. Close the stale native chat.',file=sys.stderr)
                            raise SystemExit(2)
                        return 'conflicting-lead-lease'
    if kind == 'SessionStart':
        # Ignore compaction/replay start events to avoid accidental duplicate leases.
        source = event.get('source', 'startup')
        if source in ('startup', 'resume'):
            from session_store import Store
            store = Store(ROOT)
            slot = store.enrolled_slot(provider, sid) or role
            with store.guard(provider, slot):
                atomic_json(active_file(provider,slot), {
                    'root': str(ROOT.resolve()), 'session_id': sid,
                    'lease': os.environ.get('GASTON_SESSION_LEASE'),
                    'started_at': dt.datetime.now(dt.timezone.utc).isoformat()})
        return 'registered'
    if kind == 'PreToolUse' and role == 'reviewer':
        if event.get('tool_name') in ('CronCreate','mcp__gaston_verify__record_quota_recovery_job'):
            print('Use Gaston quota_recovery_decision for consented Builder-only recovery; no native Lead fork.',file=sys.stderr)
            raise SystemExit(2)
        import wait_guard
        reason = wait_guard.shell_reason(ROOT, os.environ.get('GASTON_SESSION_LEASE'), event)
        if reason:
            print(reason, file=sys.stderr)
            raise SystemExit(2)
        block_native_reviewer_tool(event,provider)
        return 'allowed-tool'
    if kind == 'Stop' and role in ('builder', 'reviewer'):
        message = event.get('last_assistant_message')
        signal = REVIEW_SIGNAL if role == 'builder' else SIGNAL
        if not isinstance(message, str) or not re.search(r'(?m)^\s*' + signal + r'\s*$', message):
            return 'ordinary-chat'
        if event.get('stop_hook_active'):
            return 'ignored-recursive'
        clean = re.sub(r'(?m)^\s*' + signal + r'\s*$', '', message).strip()[:12000]
        if not clean:
            return 'empty-feedback'
        # Store only the actionable summary, never an entire conversation.
        digest = hashlib.sha256((sid + '\0' + role + '\0' + clean).encode()).hexdigest()
        item = LOCAL / 'queue' / (digest + '.json')
        if item.exists() or (LOCAL / 'processed' / (digest + '.json')).exists():
            return 'duplicate'
        atomic_json(item, {
            'id': digest, 'session_id': sid, 'provider': provider, 'role': role,
            'source': provider+'-native', 'feedback': clean,
            'created_at': dt.datetime.now(dt.timezone.utc).isoformat(),
            'project': str(ROOT.resolve())})
        return 'queued'
    if kind == 'SessionEnd':
        from session_store import Store
        store = Store(ROOT)
        slot = store.enrolled_slot(provider, sid) or role
        lease = active_file(provider,slot)
        try:
            with store.guard(provider, slot):
                if lease.exists():
                    data = json.loads(lease.read_text(encoding='utf-8'))
                    if data.get('session_id') == sid and data.get('lease') == os.environ.get('GASTON_SESSION_LEASE'):
                        lease.unlink()
        except (OSError, ValueError):
            # Fail closed: do not automatically clear unknown lease state.
            return 'lease-error'
        if list((LOCAL / 'queue').glob('*.json')):
            schedule_worker()
        return 'closed'
    return 'ignored-event'


def schedule_worker():
    """Never run a long model call in a provider's lifecycle hook."""
    LOCAL.mkdir(parents=True, exist_ok=True)
    logfile = LOCAL / 'worker.log'
    # No shell, no network or credential handling by this helper itself.
    with logfile.open('a', encoding='utf-8') as log:
        subprocess.Popen([sys.executable, str(runtime_script('hook_worker.py') if central_mode() else ROOT / '.agentic' / 'hook_worker.py')], cwd=ROOT, stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log, **__import__('platform_compat').popen_kwargs())


# Claude Code replaces hook output over 10,000 characters with a 2 KB preview.
CLAUDE_CONTEXT_LIMIT = 9500


def claude_session_context(role: str, session_id: str) -> str:
    """Give a Claude session the state that exists nowhere else in its context.

    The full role guidance is already in the system prompt Gaston starts it
    with. Repeating it here pushed the checkpoint and plan past the CLI limit.
    """
    from context_brief import PROJECT_INSTRUCTION_GUIDANCE
    guidance = PROJECT_INSTRUCTION_GUIDANCE + ' Follow the Gaston role guidance in your system prompt.'
    if role != 'reviewer':
        return guidance
    import efficiency_runtime, project_continuity, token_intelligence
    plan = efficiency_runtime.bound_plan_context(ROOT, 'claude', session_id)[:4000]
    checkpoint = token_intelligence.checkpoint_context(
        ROOT, 'claude', session_id, limit=min(6000, CLAUDE_CONTEXT_LIMIT - 1000 - len(guidance) - len(plan)))
    state = '\n'.join(part for part in (guidance, plan, checkpoint) if part)
    remaining = CLAUDE_CONTEXT_LIMIT - len(state) - 1
    # Documents that do not fit are named, so the Lead reads them on disk.
    project = project_continuity.startup_context(ROOT, budget=max(0, remaining - 1200))
    if len(project) > remaining:
        project = project[:max(0, remaining - 60)] + ' [Shortened. Call project_roadmap_status.]'
    return state + '\n' + project


def command_line():
    parser = argparse.ArgumentParser()
    parser.add_argument('provider', choices=['codex','claude'])
    args = parser.parse_args()
    try:
        raw = sys.stdin.read(512*1024 + 1)
        if len(raw) > 512*1024:
            return
        event = json.loads(raw)
        if isinstance(event, dict):
            result=receive(args.provider, event)
            # Refresh registered sessions on both providers. Claude also
            # retains its existing bounded approved continuity facts. Never
            # inject these instructions into unregistered or review-only hooks.
            if (event.get('hook_event_name')=='SessionStart' and result=='registered'
                    and event.get('source','startup') in ('startup','resume','compact')):
                role=registered_role(args.provider,event)
                if role in ('reviewer','builder') and (central_mode() or
                        (args.provider=='claude' and role=='reviewer')):
                    from context_brief import (PROJECT_INSTRUCTION_GUIDANCE, LEAD_TOOL_GUIDANCE,
                                               LEAD_ENGINEERING_GUIDANCE, BUILDER_ENGINEERING_GUIDANCE)
                    if args.provider=='claude':
                        guidance=claude_session_context(role,event['session_id'])
                    elif role=='reviewer':
                        guidance=' '.join((PROJECT_INSTRUCTION_GUIDANCE,LEAD_ENGINEERING_GUIDANCE,LEAD_TOOL_GUIDANCE))
                    elif event.get('source')=='compact':
                        guidance=PROJECT_INSTRUCTION_GUIDANCE + ' ' + BUILDER_ENGINEERING_GUIDANCE
                    else:
                        # Every Builder prompt already starts with the full role
                        # brief; only compaction can remove it from the history.
                        guidance=PROJECT_INSTRUCTION_GUIDANCE + ' Follow the Gaston Builder role instructions in this conversation.'
                    print(json.dumps({'hookSpecificOutput':{
                        'hookEventName':'SessionStart','additionalContext':guidance}}))
            if (args.provider=='claude' and event.get('hook_event_name')=='Stop' and result=='ordinary-chat'
                    and registered_role(args.provider,event)=='reviewer'
                    and os.environ.get('GASTON_SESSION_LEASE')):
                from session_store import Store
                if not Store(ROOT).lead_caller(os.environ.get('GASTON_SESSION_LEASE'),args.provider,os.getpid()):return
                from wait_guard import stop_reason
                from efficiency_runtime import stop_advisory, continuation_reason, native_report_reason
                # Only the progress-deduplicated plan guard may re-enter a
                # recursive Stop. One-shot wait/context nudges remain bounded.
                recursive=event.get('stop_hook_active')
                reason=(None if recursive else stop_reason(ROOT,os.environ.get('GASTON_SESSION_LEASE'))) or continuation_reason(ROOT,args.provider,event['session_id'])
                if not reason and not recursive:reason=native_report_reason(ROOT,args.provider,event['session_id'],event.get('last_assistant_message'))
                if not reason and not recursive:reason=stop_advisory(ROOT,args.provider,event['session_id'])
                if reason:print(json.dumps({'decision':'block','reason':reason}))
    except (OSError, ValueError, TypeError):
        return


def _hook_command_args(command: str, provider: str) -> list[str]:
    """Parse current Git-Bash hooks and legacy native-Windows Claude hook commands.

    Claude Code executes command hooks through Git Bash on Windows. Releases
    before the MSYS-path fix wrote native Windows paths; POSIX shlex consumes
    their backslashes and makes old hooks impossible to identify during repair.
    Preserve Windows separators while parsing old commands, while still
    accepting the quoted /c/... form used by current releases.
    """
    from platform_compat import parse_command, msys_to_windows_path
    if os.name == 'nt' and provider == 'claude':
        args = shlex.split(command, posix=False)
        args = [
            value[1:-1] if len(value) >= 2 and value[0] == value[-1]
            and value[0] in ("'", '"') else value
            for value in args
        ]
    else:
        args = parse_command(command)
    if os.name == 'nt' and provider == 'claude' and len(args) == 3:
        args = [
            msys_to_windows_path(value) if re.match(r'^/[A-Za-z]/', value) or value.startswith('//') else value
            for value in args
        ]
    return args


def _managed_hook_command(command: str, provider: str, script: Path) -> bool:
    try:
        args = _hook_command_args(command, provider)
        return len(args) == 3 and Path(args[1]).resolve() == Path(script).resolve() and args[2] == provider
    except (OSError, ValueError, TypeError):
        return False


def hook_def(provider: str, event: str, script: str):
    if os.name == 'nt' and provider == 'claude':
        from platform_compat import windows_to_msys_path
        python = windows_to_msys_path(sys.executable)
        target = windows_to_msys_path(script)
        cmd = shlex.quote(python) + ' ' + shlex.quote(target) + ' ' + provider
    elif os.name == 'nt':
        cmd = subprocess.list2cmdline([sys.executable,script,provider])
    else:
        cmd = shlex.quote(sys.executable) + ' ' + shlex.quote(script) + ' ' + provider
    return {'type':'command','command':cmd,'timeout': 2 if event == 'SessionEnd' else 10}


def _hook_path_conflict(root: Path, target: Path) -> str | None:
    """Recognize obstructing filesystem entries; never rename user-owned paths."""
    parent = target.parent
    if (parent.exists() or parent.is_symlink()) and not parent.is_dir():
        return (f'{parent.relative_to(root)} exists but is not a directory; '
                'preserve or relocate the conflicting entry before running dev init')
    if (target.exists() or target.is_symlink()) and not target.is_file():
        return (f'{target.relative_to(root)} exists but is not a regular file; '
                'preserve or relocate the conflicting entry before running dev init')
    return None


def install_native_hooks(root: Path, *, approve: bool = False) -> bool:
    """Merge *local* per-project files without clobbering existing user hooks.

    Unregistered sessions invoke the hook handler but receive immediate no-op.
    """
    root = Path(root).resolve()
    if root != ROOT.resolve():
        raise ValueError('Hook installer must run from the kit project root')
    if not approve:
        return False
    managed_script = hook_script(root)
    script = str(managed_script)
    selected = selected_providers(root)
    targets = [(provider, root / relative) for provider, relative in
               (('codex', '.codex/hooks.json'), ('claude', '.claude/settings.local.json'))
               if provider in selected]
    # Check both selected providers before writing either configuration.
    for provider, target in targets:
        conflict = _hook_path_conflict(root, target)
        if conflict:
            raise ValueError(f'{provider}: {conflict}')
    for provider, target in targets:
        if target.exists():
            obj = json.loads(target.read_text(encoding='utf-8'))
            if not isinstance(obj, dict) or not isinstance(obj.get('hooks', {}), dict):
                raise ValueError(f'Cannot merge hooks into {target}: unexpected JSON shape')
        else: obj = {}
        hooks = obj.setdefault('hooks', {})
        events = ['SessionStart', 'SessionEnd', 'Stop']
        events.append('PreToolUse')
        for evt in events:
            entries = hooks.setdefault(evt, [])
            if not isinstance(entries, list):
                raise ValueError(f'Cannot merge {evt} into {target}')
            descriptor = hook_def(provider, evt, script)
            # Replace only our own hook command; preserve unrelated handlers.
            for entry in entries:
                if not isinstance(entry, dict): continue
                sub = entry.get('hooks', [])
                if not isinstance(sub, list): continue
                sub[:] = [h for h in sub if not (isinstance(h, dict) and
                    _managed_hook_command(str(h.get('command','')), provider, managed_script))]
            # Remove empty groups created from older kit hook entries.
            entries[:] = [e for e in entries if isinstance(e, dict) and e.get('hooks')]
            entries.append({'hooks':[descriptor]})
        atomic_json(target, obj)
    return True



def codex_review_fingerprint(root: Path) -> str | None:
    """Identify the local hook declarations presented for review.

    This is a Gaston UI bookkeeping digest, NOT a Codex trust hash. It never
    establishes trust or modifies provider records. A changed hook command,
    profile change or edited declaration requires a new review.
    """
    root = Path(root).resolve()
    path = root/'.codex/hooks.json'
    try:
        if path.is_symlink() or path.parent.is_symlink() or not path.is_file():
            return None
        if path.stat().st_size > 1024*1024:
            return None
        override=os.environ.get('CODEX_HOME')
        profile=Path(override).expanduser() if override else Path.home()/'.codex'
        if not profile.is_absolute():profile=root/profile
        scope=json.dumps([str(root),str(profile.resolve())],ensure_ascii=False).encode('utf-8')
        return hashlib.sha256(scope+b'\0'+path.read_bytes()).hexdigest()
    except (OSError,ValueError,RuntimeError):
        return None


def codex_trust_status(root: Path = ROOT, *, home: Path | None = None, include_evidence=False) -> dict:
    """Read only Codex's persisted decisions for the exact Gaston handlers.

    Positional records are evidence of prior decisions, not proof that their
    hashes still match the current hook declarations. Only Codex can establish
    current trust and runtime activation. Never write its configuration.
    """
    root = Path(root).resolve()
    path = root/'.codex/hooks.json'
    def result(status, recorded=0, evidence=None):
        value={'status':status,'trusted_recorded':recorded,'expected':4}
        if include_evidence:
            value['record_digest']=evidence
        return value
    if not path.is_file():
        return result('not_installed')
    if tomllib is None:
        return result('unknown')
    override=os.environ.get('CODEX_HOME')
    profile=Path(home)/'.codex' if home is not None else (
        Path(override).expanduser() if override else Path.home()/'.codex')
    # The provider is launched in the workspace, including when CODEX_HOME
    # is relative. An explicit home argument remains a test/profile override.
    if not profile.is_absolute():profile=root/profile
    cfg=profile/'config.toml'
    if not cfg.is_file():
        return result('needs_provider_review')
    try:
        states=tomllib.loads(cfg.read_text(encoding='utf8')).get('hooks',{}).get('state',{})
        hooks=json.loads(path.read_text(encoding='utf8')).get('hooks',{})
        if not isinstance(states,dict) or not isinstance(hooks,dict):
            return result('unknown')
        script=hook_script(root)
        # Parse from the right: Windows drive letters and POSIX workspace
        # names may contain colons. Match the entire source, not a substring.
        source=os.path.normcase(os.path.normpath(str(path)))
        relevant={}
        for key,value in states.items():
            if not isinstance(key,str) or not isinstance(value,dict):continue
            parts=key.rsplit(':',3)
            if len(parts)!=4:continue
            name,event,group,index=parts
            if os.path.normcase(os.path.normpath(name))!=source:continue
            if not group.isascii() or not group.isdecimal() or not index.isascii() or not index.isdecimal():continue
            position=(event,group,index)
            relevant.setdefault(position,[]).append(value)
        recorded=0
        evidence_rows=[]
        for event,label in (('PreToolUse','pre_tool_use'),('SessionStart','session_start'),
                            ('SessionEnd','session_end'),('Stop','stop')):
            positions=[]
            for group_index,group in enumerate(hooks.get(event,[])):
                for handler_index,handler in enumerate(group.get('hooks',[])):
                    if handler.get('type')=='command' and _managed_hook_command(
                            handler.get('command',''),'codex',script):
                        positions.append((label,str(group_index),str(handler_index)))
            def approved(position):
                rows=relevant.get(position,[])
                if len(rows)!=1:return False
                value=rows[0]
                digest=value.get('trusted_hash')
                return (isinstance(digest,str) and re.fullmatch(r'sha256:[a-fA-F0-9]{64}',digest) is not None
                        and value.get('enabled',True) is True)
            if positions and all(approved(position) for position in positions):
                recorded+=1
                for position in positions:
                    evidence_rows.append((position,relevant[position][0]['trusted_hash']))
        # This fingerprint detects a change in exact provider records only.
        # It is NOT a Codex current-trust hash or a permission grant.
        evidence=hashlib.sha256(json.dumps(sorted(evidence_rows),separators=(',',':')).encode()).hexdigest() if evidence_rows else None
        return result('trust_recorded' if recorded==4 else 'needs_provider_review',recorded,evidence)
    except (OSError,ValueError,TypeError,AttributeError):
        return result('unknown')

def selected_providers(root: Path) -> set[str]:
    try:
        cfg = json.loads((project_state(root) / 'config.json').read_text(encoding='utf-8'))
        prefs = cfg.get('preferences', {})
        return {p for p in (prefs.get('builder','codex'), prefs.get('reviewer','claude'))
                if p in ('codex', 'claude')}
    except (OSError, ValueError, TypeError):
        return {'codex', 'claude'}


def hook_configuration_issues(root: Path) -> list[str]:
    """Report missing declarations without exposing unrelated hook commands or settings."""
    script = hook_script(root)
    selected = selected_providers(root)
    issues = []
    for provider, name in (('codex', '.codex/hooks.json'), ('claude', '.claude/settings.local.json')):
        if provider not in selected:
            continue
        p = Path(root) / name
        conflict = _hook_path_conflict(Path(root), p)
        if conflict:
            issues.append(f'{provider}: {conflict}')
            continue
        if not p.is_file():
            issues.append(f'{provider}: missing {name}')
            continue
        try:
            hooks = json.loads(p.read_text(encoding='utf-8')).get('hooks', {})
            missing = []
            for event in ('SessionStart', 'SessionEnd', 'PreToolUse', 'Stop'):
                if not any(
                    x.get('type') == 'command' and _managed_hook_command(
                        str(x.get('command','')), provider, Path(script))
                    for group in hooks.get(event, [])
                    for x in group.get('hooks', [])
                ):
                    missing.append(event)
            if missing:
                issues.append(f'{provider}: missing or mismatched Gaston declarations in {name}: ' + ', '.join(missing))
        except (OSError, ValueError, TypeError, AttributeError):
            issues.append(f'{provider}: unreadable or invalid hook configuration in {name}')
    return issues


def installed(root: Path) -> bool:
    return not hook_configuration_issues(root)


if __name__ == '__main__':
    command_line()
