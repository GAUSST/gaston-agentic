#!/usr/bin/env python3
"""Small, portable, stdlib-only Codex/Claude engineering pipeline.

Trust boundary: this script runs locally in a trusted repository. It deliberately
never enables unrestricted CLI permissions, deploys, merges or contacts production.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import queue
import re
import threading
import datetime as dt
import json
import os
from pathlib import Path
import shutil
import platform
import tempfile
import subprocess
import sys
import time
import uuid
import secrets
sys.path.insert(0, str(Path(__file__).resolve().parent))
from session_store import Store, PROGRAMS, describe_conflicts
import playwright_tools
import verification_planner
import codex_launch
from context_brief import (PROJECT_INSTRUCTION_GUIDANCE, LEAD_TOOL_GUIDANCE,
                           LEAD_ENGINEERING_GUIDANCE, BUILDER_ENGINEERING_GUIDANCE,
                           INDEPENDENT_ENGINEERING_GUIDANCE, ENGINEERING_DESIGN_GUIDANCE)
import workspace_checks
from model_menu import (recommended_model, newer_model,
                        configured_effort, verify_codex_model_effort, claude_model_id,
                        normalize_models, valid_model_id,
                        pick_effort, pick_role_model, ModelCatalogUnavailable)
import workspace_git
import token_intelligence as ti
import serena_tools
from native_hooks import install_native_hooks, installed as native_hooks_installed, LOCAL as HOOK_LOCAL, session_active

from project_layout import project_root, project_state, project_state_name, runtime_script, central_mode
from terminal_ui import slow_step
ROOT = project_root()
STATE = project_state(ROOT)
CFG_FILE = STATE / 'config.json'
RUNS = STATE / 'runs'
TASKS = STATE / 'tasks'
ACTIVE_RUN = None
SESSIONS = Store(ROOT)
LOCAL = STATE / 'local'
HANDOFFS = LOCAL / 'handoffs'
FEEDBACK_SCHEMA = {
  'type':'object', 'additionalProperties':False,
  'required':['status','kind','title','description','severity','reproduction','expected','observed','evidence','recommendation','questions'],
  'properties': {
    'status': {'type':'string','enum':['actionable','needs_input','none']},
    'kind': {'type':'string','enum':['feature','bug','policy','verification']},
    'title': {'type':'string'}, 'description': {'type':'string'},
    'severity': {'type':'string','enum':['critical','high','medium','low','unknown']},
    'reproduction': {'type':'array','items':{'type':'string'}},
    'expected': {'type':'string'}, 'observed': {'type':'string'},
    'evidence': {'type':'array','items':{'type':'string'}},
    'recommendation': {'type':'string'},
    'questions': {'type':'array','items':{'type':'string'}}
  }
}
ACK_SCHEMA = {
  'type':'object','additionalProperties':False,
  'required':['status','summary','questions','next_steps'],
  'properties': {
    'status': {'type':'string','enum':['received','needs_input','not_reproducible']},
    'summary': {'type':'string'},
    'questions': {'type':'array','items':{'type':'string'}},
    'next_steps': {'type':'array','items':{'type':'string'}}
  }
}
DEFAULT_POLICIES = []  # Domain-specific policies are opt-in for fresh projects.

PLAN_SCHEMA = {
  'type': 'object', 'additionalProperties': False,
  'required': ['status', 'questions', 'steps', 'risk_flags', 'verification_areas', 'verification_rationale', 'verification_checks'],
  'properties': {
    'status': {'type': 'string', 'enum': ['ready', 'needs_input']},
    'questions': {'type': 'array', 'items': {'type': 'string'}},
    'steps': {'type': 'array', 'items': {'type': 'string'}},
    'risk_flags': {'type': 'array', 'items': {'type': 'string'}},
    'verification_areas': {'type': 'array', 'items': {'type': 'string', 'enum': list(verification_planner.VALID_AREAS)}},
    'verification_rationale': {'type': 'array', 'items': {'type': 'string'}},
    'verification_checks': {'type': 'array', 'items': {'type': 'string'}}
  }
}
REMAINING_RISKS = ('Only what you could not do yourself, each with what stopped you. Anything you can still finish, test or rerun '
                   'belongs in the work, not here. Empty when nothing is open.')
BUILD_SCHEMA = {
  'type': 'object', 'additionalProperties': False,
  'required': ['status', 'questions', 'summary', 'changed_files', 'remaining_risks'],
  'properties': {
    'status': {'type': 'string', 'enum': ['done', 'blocked']},
    'questions': {'type': 'array', 'items': {'type': 'string'}},
    'summary': {'type': 'string'},
    'changed_files': {'type': 'array', 'items': {'type': 'string'}},
    'remaining_risks': {'type': 'array', 'items': {'type': 'string'}, 'description': REMAINING_RISKS}
  }
}
REVIEW_SCHEMA = {
  'type': 'object', 'additionalProperties': False,
  'required': ['verdict', 'findings', 'coverage_gaps', 'compliance_notes'],
  'properties': {
    'verdict': {'type': 'string', 'enum': ['pass', 'changes_requested', 'blocked']},
    'findings': {'type': 'array', 'items': {
      'type': 'object', 'additionalProperties': False,
      'required': ['severity', 'location', 'issue', 'fix'],
      'properties': {
        'severity': {'type': 'string', 'enum': ['critical', 'high', 'medium', 'low']},
        'location': {'type': 'string'}, 'issue': {'type': 'string'}, 'fix': {'type': 'string'}
      }}},
    'coverage_gaps': {'type': 'array', 'items': {'type': 'string'}},
    'compliance_notes': {'type': 'array', 'items': {'type': 'string'}}
  }
}


def fail(message: str, exit_code: int = 2):
    raise SystemExit(f'ERROR: {message}')


def load_json(path: Path) -> dict:
    try:
        from task_runtime import critical_kind, read_record
        if critical_kind(path):
            obj = read_record(path)
            if not obj:
                fail(f'Missing critical record: {path}')
            return obj
        obj = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(obj, dict):
            fail(f'{path} must contain a JSON object')
        return obj
    except (OSError, ValueError) as ex:
        fail(f'Cannot read {path}: {ex}')


def write_json(path: Path, data: dict):
    # Atomically publish task and evidence records; a killed worker must not
    # leave partially written JSON that looks like a missing state transition.
    from orchestration import put
    put(path, data)


def stamp():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')


def require_setup_complete(*, require_models=True):
    """Block daily commands until this workspace completed initialization."""
    status = LOCAL / 'setup-status.json'
    if not CFG_FILE.is_file():
        fail('Setup is incomplete: project configuration is missing. Run dev init first.')
    if not status.is_file():
        fail('Setup is incomplete: setup status is missing. Run dev init first.')
    try:
        data = json.loads(status.read_text(encoding='utf-8'))
        cfg = json.loads(CFG_FILE.read_text(encoding='utf-8'))
        if not isinstance(data, dict) or not isinstance(cfg, dict):
            raise ValueError('Invalid setup record')
        prefs = cfg.get('preferences', {})
        if not isinstance(prefs, dict):
            raise ValueError('Invalid role configuration')
        saved_project = data.get('project')
        if not isinstance(saved_project, str) or not saved_project or Path(saved_project).resolve() != ROOT.resolve():
            fail(f'Setup is incomplete: this project was set up in {saved_project or "an unknown folder"}. '
                 'If you moved, renamed or copied it, run dev init here to continue.')
        if data.get('ready') is False:
            from setup_wizard import settle_open_points
            settled = settle_open_points(ROOT, LOCAL, CFG_FILE)
            if settled:
                print(settled, flush=True)
                data = json.loads(status.read_text(encoding='utf-8'))
        if data.get('ready') is not True:
            if data.get('state') == 'in_progress':
                fail('Setup is incomplete: the previous wizard did not finish. Run dev init to resume saved choices.')
            blockers = data.get('blockers')
            fail('Setup is incomplete: readiness checks did not pass. '
                 + (f'Still open: {"; ".join(map(str, blockers))}. ' if isinstance(blockers, list) and blockers else '')
                 + 'See setup-status.json for recorded blockers and run dev init.')
        for role in ('builder', 'reviewer'):
            provider = prefs.get(role)
            if provider not in ('codex', 'claude'):
                fail(f'Setup is incomplete: the {role} provider is missing or invalid. Run dev init first.')
            if require_models:
                models = cfg.get('models', {})
                if not isinstance(models, dict):
                    raise ValueError('Invalid model configuration')
                if not models.get(provider + '_' + role):
                    fail(f'Setup is incomplete: the {provider}/{role} model is missing. Run dev init first.')
    except (OSError, ValueError, TypeError):
        fail('Setup is incomplete: the saved configuration or setup status is unreadable or invalid. Run dev init first.')


def reasoning_for(provider: str, role: str) -> str:
    """Always use a configured or role-recommended effort; never silent account default."""
    return configured_effort(load_config(),provider,role)


def codex_effort_args(provider: str, role: str) -> list[str]:
    cfg=load_config()
    key=provider+'_'+role
    model=cfg.get('models',{}).get(key,'')
    effort=configured_effort(cfg,provider,role)
    ok,reason=verify_codex_model_effort(model,effort,verified=cfg.get('codex_verified_pairs'))
    if not ok:
        fail('Cannot start Codex with an unverified model/effort: '+reason)
    return ['-c',f'model_reasoning_effort={json.dumps(effort)}']


def claude_effort_args(provider: str, role: str) -> list[str]:
    effort=reasoning_for(provider,role)
    return ['--effort', effort] if effort else []


def claude_user_settings_env() -> dict:
    """The "env" block of the developer's own Claude Code settings."""
    base = Path(os.environ.get('CLAUDE_CONFIG_DIR') or Path.home()/'.claude')
    try:
        values = json.loads((base/'settings.json').read_text(encoding='utf-8')).get('env')
    except (OSError, ValueError, AttributeError):
        return {}
    return values if isinstance(values, dict) else {}


def advisor_kept_by_developer(env: dict) -> bool:
    """Whether the developer set Claude Code's own opt-in for its deprecated Advisor.

    Claude Code tells people to put it in their settings file, so look there too.
    """
    name = 'CLAUDE_CODE_ENABLE_DEPRECATED_ADVISOR'
    value = env.get(name) or claude_user_settings_env().get(name, '')
    return str(value).strip().lower() in ('1', 'true', 'yes', 'on')


def claude_role_env(role: str) -> dict:
    """Scope effort, cache and Advisor settings to THIS enrolled Claude process only.

    The global CLAUDE_CODE_EFFORT_LEVEL environment variable outranks --effort;
    remove it from child process so the explicitly selected role effort wins.
    """
    env = dict(os.environ)
    env.pop('CLAUDE_CODE_EFFORT_LEVEL', None)
    if role == 'reviewer':
        # Git read-only Bash probes must not update the index opportunistically.
        env['GIT_OPTIONAL_LOCKS'] = '0'
        from task_runtime import MCP_TOOL_TIMEOUT_SECONDS
        try: previous_timeout=int(env.get('MCP_TOOL_TIMEOUT','0'))
        except ValueError: previous_timeout=0
        env['MCP_TOOL_TIMEOUT']=str(max(previous_timeout,MCP_TOOL_TIMEOUT_SECONDS*1000))
        # The Lead often waits longer than the default 5-minute prompt cache for
        # its Builder, then pays to store its whole conversation again. An
        # explicit developer cache choice always wins.
        if not any(name=='ENABLE_PROMPT_CACHING_1H' or name.startswith(('FORCE_PROMPT_CACHING','DISABLE_PROMPT_CACHING'))
                   for name in env):
            env.update(ENABLE_PROMPT_CACHING_1H='1',GASTON_LEAD_CACHE_DEFAULT='1')
    if role == 'builder':
        # The worker inherits the Lead's environment. A Builder works without long
        # pauses, so Gaston's own Lead default would only make its cache dearer.
        if env.pop('GASTON_LEAD_CACHE_DEFAULT',None):env.pop('ENABLE_PROMPT_CACHING_1H',None)
        env.pop('GASTON_LEAD_TOKEN', None)
        env.pop('GASTON_READONLY_DATABASE_URL', None)
        env.pop('GASTON_DATABASE_ALLOW_FIXTURE_DATA', None)
    # Leaving out --advisor is not enough: a resumed conversation keeps consulting
    # the Advisor it started with, and Gaston resumes the same Lead every time.
    if role == 'builder' or not advisor_kept_by_developer(env):
        env['CLAUDE_CODE_DISABLE_ADVISOR_TOOL'] = '1'
    return env


def announce_advisor_retirement(cfg: dict) -> None:
    """Tell a developer once that the Advisor saved by an earlier Gaston is gone.

    The saved value becomes 'off' only after someone at a terminal confirmed the
    message. Earlier releases also read 'off' correctly after a rollback.
    """
    saved = cfg.get('advisor', {}).get('claude_reviewer') or 'off'
    if saved == 'off' or not sys.stdin.isatty():
        return
    model = claude_model_id(cfg.get('models', {}).get('claude_reviewer', ''))
    print(f'''
The Claude Advisor is no longer part of Gaston.
  Your Lead could consult {saved} during its work. Anthropic turns this
  feature off, on January 5, 2027 for most accounts.
  Your Lead keeps its model and reasoning: {model}, {configured_effort(cfg, 'claude', 'reviewer')}.
  For a stronger Lead, run dev models.
  To keep the Advisor while Anthropic still allows it, set
  CLAUDE_CODE_ENABLE_DEPRECATED_ADVISOR=1, restart dev and use /advisor.
''', flush=True)
    input('Press Enter to open your Lead. ')
    cfg['advisor']['claude_reviewer'] = 'off'
    write_json(CFG_FILE, cfg)


def load_config():
    cfg = load_json(CFG_FILE)
    cfg.setdefault('policy_files', DEFAULT_POLICIES.copy())
    cfg.setdefault('preferences', {'builder':'codex','reviewer':'claude','mobile_e2e':'maestro'})
    # Earlier configurations used 'auto' for the default two-provider setup.
    if cfg['preferences'].get('builder')=='auto': cfg['preferences']['builder']='codex'
    if cfg['preferences'].get('reviewer')=='auto': cfg['preferences']['reviewer']='claude'
    return normalize_models(cfg)


def refresh_workspace_checks(cfg: dict, *, persist: bool = False) -> dict:
    """Re-detect code roots and test gates during normal agent work.

    This is local read-only discovery, apart from saving the updated config.
    No installation, human prompt, network call or extra developer CLI.
    """
    updated, changed = workspace_checks.refresh(ROOT, cfg)
    if persist and changed:
        write_json(CFG_FILE, updated)
    return updated


def refresh_at_start(cfg: dict) -> dict:
    """Look at the project again, save what changed and mention removed checks."""
    with slow_step('looking for the applications in this project'):
        updated = refresh_workspace_checks(cfg, persist=True)
        removed = workspace_checks.removed_copy_checks(ROOT, cfg, updated)
    if removed: print(workspace_checks.removal_notice(removed), flush=True)
    return updated


def task_path(task_id: str):
    if not task_id or not all(c.isalnum() or c in '-_' for c in task_id):
        fail('Task IDs may contain only letters, digits, hyphens, and underscores')
    return TASKS / f'{task_id}.json'


def load_task(task_id: str):
    path = task_path(task_id)
    if not path.exists():
        path = run_dir(task_id) / 'task.json'
    task = load_json(path)
    if task.get('id') != task_id:
        fail('Task id must match the filename')
    for field in ['goal', 'acceptance_criteria']:
        if not task.get(field):
            fail(f'Missing required task field: {field}')
    if not isinstance(task['acceptance_criteria'], list) or not task['acceptance_criteria']:
        fail('acceptance_criteria must be a nonempty list')
    risk = task.get('risk', 'normal')
    if risk not in ['normal', 'high', 'critical']:
        fail('risk must be normal, high or critical')
    return task


def run_dir(task_id: str) -> Path:
    return RUNS / task_id


def codex_usage_limit_details(event):
    """Extract only actionable, display-safe facts from provider errors."""
    if not isinstance(event, dict) or event.get('type') not in ('error', 'turn.failed'):
        return None
    error = event.get('error')
    messages = (event.get('message'), error.get('message') if isinstance(error, dict) else None)
    quota_messages = [value for value in messages if isinstance(value, str) and re.search(
        r'usage limit|usage_limit_reached|insufficient_quota|quota exceeded|out of credits',
        value, re.I)]
    if not quota_messages:
        return None
    from recovery_consent import retry_hint
    retry = next((hint for value in quota_messages if (hint := retry_hint(value))), None)
    return {'retry_hint': retry}


def codex_usage_limit_in_output(stdout: str):
    details = None
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        quota = codex_usage_limit_details(event)
        if quota is not None and (details is None or quota['retry_hint']):
            details = quota
    return details


def codex_usage_limit_failure(details, *, session_role, session_preserved, path, log):
    role_label = 'Engineering Lead' if session_role == 'reviewer' else 'Builder'
    message = [f'Codex ({role_label}): provider usage limit reached.']
    if details['retry_hint']:
        message.append(f"Provider-reported retry time: {details['retry_hint']} (as reported; no timezone inferred).")
    else:
        message.append('Provider did not report a recognizable retry time.')
    message.append('Existing session preserved.' if session_preserved else
                   'No registered session created by this failed attempt.')
    message.append('Check Codex usage: https://chatgpt.com/settings/usage')
    if path.stem in ('bootstrap-codex-reviewer', 'bootstrap-codex-builder'):
        message.append('Run dev again after access is restored; no need to rerun setup.')
    else:
        message.append('Retry the interrupted operation after access is restored.')
    message.append(f'Full provider log: {log}')
    return '\n'.join(message)


def format_stream_line(line: str, *, ai: bool):
    """Emit useful progress rather than full prompts, chain-of-thought or log noise."""
    if not ai:
        line = line.strip()
        return (line[:240] + ('…' if len(line) > 240 else '')) if line else None
    try:
        event = json.loads(line)
        kind = event.get('type', '')
        item = event.get('item') or {}
        if kind == 'item.started':
            if item.get('type') == 'command_execution': return 'agent running a command'
            if item.get('type') in ('mcp_tool_call', 'web_search'): return 'agent using a tool'
        if kind == 'item.completed':
            if item.get('type') == 'file_change': return 'agent updated files'
            if item.get('type') == 'command_execution': return 'agent command finished'
        if kind == 'turn.completed':
            usage = event.get('usage') or {}
            return 'agent turn complete' + (f" (output tokens: {usage.get('output_tokens')})" if usage.get('output_tokens') is not None else '')
        if kind == 'assistant':
            tools = [b.get('name') for b in event['message']['content'] if b.get('type') == 'tool_use']
            if any(name in ('Edit', 'Write', 'MultiEdit', 'NotebookEdit') for name in tools): return 'agent updated files'
            if any(name in ('Bash', 'PowerShell') for name in tools): return 'agent running a command'
            return 'agent using a tool' if tools else None
        quota = codex_usage_limit_details(event)
        if quota is not None:
            return 'provider usage limit reached' + (f"; provider-reported retry time: {quota['retry_hint']}" if quota['retry_hint'] else '')
        if kind in ('turn.failed', 'error'): return 'agent reported an error; inspect the log'
    except (ValueError, TypeError, AttributeError):
        pass
    return None


def _central_prompt_paths(text: str) -> str:
    if project_state_name() != '.gaston':
        return text
    return (text.replace('python .agentic/builder_compile.py',
                         sys.executable + ' ' + str(runtime_script('builder_compile.py')))
                .replace('.agentic/local/', '.gaston/local/')
                .replace('.agentic/config.json', '.gaston/config.json')
                .replace('.agentic/policies/custom/', '.gaston/policies/custom/'))


def run_process(argv: list[str], output: Path, *, stdin: str | None = None,
                timeout: int = 1800, cwd: Path = ROOT, ai: bool = False, env: dict | None = None):
    """Stream progress, preserve separate stdout/stderr for structured CLI JSON."""
    if project_state_name() == '.gaston':
        argv = [_central_prompt_paths(x) if isinstance(x, str) else x for x in argv]
        if isinstance(stdin, str):
            stdin = _central_prompt_paths(stdin)
    output.parent.mkdir(parents=True, exist_ok=True)
    print('  Executing:', argv[0], argv[1] if len(argv) > 1 else '', flush=True)
    started = time.monotonic()
    from platform_compat import popen_kwargs, prepare_subprocess
    isolated_group = True
    try:
        argv, env, _ = prepare_subprocess(argv, env)
        p = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, encoding='utf-8' if ai else None, errors='replace',
                             bufsize=1, env=env, **popen_kwargs())
    except (FileNotFoundError, OSError) as exc:
        output.write_text(f'EXECUTION ERROR: {exc}\n', encoding='utf-8')
        return subprocess.CompletedProcess(argv, 127, stdout='', stderr=str(exc))
    import task_runtime
    completed = False
    stopped = False
    readers = {}
    try:
        if ai:
            SESSIONS.record_child(p.pid, isolated_group=isolated_group)
        if stdin is not None:
            def send_input():
                try:
                    p.stdin.write(stdin)
                    p.stdin.close()
                except (BrokenPipeError, OSError, ValueError):
                    pass
            threading.Thread(target=send_input, daemon=True).start()
        events = queue.Queue()
        def reader(stream, kind):
            try:
                for line in stream:
                    events.put((kind, line, None))
            except Exception as exc:
                events.put((kind, None, exc))
            finally:
                events.put((kind, None, None))
        readers = {stream: threading.Thread(target=reader, args=(stream,kind), daemon=True)
                   for stream, kind in ((p.stdout,'out'),(p.stderr,'err'))}
        for thread in readers.values(): thread.start()
        stdout_lines, stderr_lines = [], []
        reader_errors = []
        quota_summaries = set()
        last_progress = started
        ended = set()
        exited_at = None
        tty = bool(getattr(sys.stdout, 'isatty', lambda: False)())
        spinner_frames = '|/-\\'
        spinner_index = 0
        spinner_visible = False
        def clear_spinner():
            nonlocal spinner_visible
            if spinner_visible:
                sys.stdout.write('\r' + ' ' * 110 + '\r')
                sys.stdout.flush()
                spinner_visible = False

        with output.open('w', encoding='utf-8') as log:
            while len(ended) < 2:
                now = time.monotonic()
                if exited_at is None and p.poll() is not None: exited_at = now
                if now - started > timeout:
                    task_runtime.stop_owned_process(p, isolated_group=isolated_group)
                    stopped = True
                    log.write(f'\nTIMEOUT after {timeout}s\n')
                    clear_spinner()
                    print(f'  Timed out after {timeout}s', flush=True)
                    return subprocess.CompletedProcess(argv, 124, stdout=''.join(stdout_lines), stderr='Timed out')
                try:
                    kind, line, error = events.get(timeout=0.25 if tty else 1)
                except queue.Empty:
                    kind, line, error = None, '', None
                # The command is finished when its process is. A server it left
                # behind holds the pipes open: allow a quiet moment for late
                # output, or 30 seconds of it, then stop that owned group.
                if exited_at is not None and now - exited_at >= (2 if kind is None else 30):
                    log.write('\nStopped background processes left by the finished command\n')
                    if not stopped: task_runtime.stop_owned_process(p, isolated_group=isolated_group)
                    stopped = True
                    break
                if error is not None:
                    reader_errors.append((kind, error))
                    diagnostic = f'STREAM READ ERROR ({kind}): {type(error).__name__}: {error}'
                    log.write('\n' + diagnostic + '\n')
                    log.flush()
                    if not stopped:
                        task_runtime.stop_owned_process(p, isolated_group=isolated_group)
                        stopped = True
                elif line is None and kind:
                    ended.add(kind)
                elif line:
                    if kind == 'out': stdout_lines.append(line)
                    else: stderr_lines.append(line)
                    log.write(('[stderr] ' if kind=='err' else '') + line)
                    log.flush()
                    summary = format_stream_line(line, ai=ai)
                    if ai and summary and summary.startswith('provider usage limit reached'):
                        if summary in quota_summaries:
                            summary = None
                        else:
                            quota_summaries.add(summary)
                    if summary:
                        clear_spinner()
                        print('    '+summary, flush=True)
                        last_progress = now
                if tty:
                    sys.stdout.write('\r    Working ' + spinner_frames[spinner_index % len(spinner_frames)] +
                                     f' ({int(time.monotonic()-started)}s)' + ' ' * 45)
                    sys.stdout.flush()
                    spinner_index += 1
                    spinner_visible = True
                elif time.monotonic() - last_progress >= 12:
                    print(f'    Still working ({int(time.monotonic()-started)}s); see {output.relative_to(ROOT) if output.is_relative_to(ROOT) else output}', flush=True)
                    last_progress = time.monotonic()
        clear_spinner()
        p.wait(timeout=max(.01, timeout-(time.monotonic()-started)))
        completed = True
        if reader_errors:
            details = '; '.join(
                f'{kind}: {type(error).__name__}: {error}' for kind, error in reader_errors
            )
            stderr_text = ''.join(stderr_lines)
            stderr_text = (stderr_text + ('\n' if stderr_text else '') + 'STREAM READ ERROR: ' + details)
            returncode = p.returncode if p.returncode not in (None, 0) else 1
            print(f'  Stream reader failed; child stopped; exit {returncode}', flush=True)
            return subprocess.CompletedProcess(argv, returncode,
                                                stdout=''.join(stdout_lines), stderr=stderr_text)
        print(f'  Finished in {time.monotonic()-started:.1f}s; exit {p.returncode}', flush=True)
        return subprocess.CompletedProcess(argv, p.returncode, stdout=''.join(stdout_lines), stderr=''.join(stderr_lines))
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, stdout='', stderr='Timed out')
    finally:
        if not completed and not stopped:
            task_runtime.stop_owned_process(p, isolated_group=isolated_group)
        for stream in (p.stdin, p.stdout, p.stderr):
            thread = readers.get(stream)
            if thread is not None: thread.join(timeout=1)
            # Closing would wait forever while a detached process keeps the
            # pipe open and the reader blocked; the daemon thread ends with us.
            if stream and not (thread is not None and thread.is_alive()):
                stream.close()


def command_exists(name: str):
    return shutil.which(name) is not None


def git_clean():
    try:
        return workspace_git.clean(ROOT, load_config().get('project'))
    except ValueError as exc:
        fail(str(exc))



def choose(preferred: str, fallback: str | None = None):
    if command_exists(preferred):
        return preferred
    if fallback and command_exists(fallback):
        return fallback
    return None


def extract_codex_thread(stdout: str) -> str | None:
    for line in stdout.splitlines():
        try: event = json.loads(line)
        except ValueError: continue
        if event.get('type') in ('thread.started', 'thread.resumed'):
            session_id = event.get('thread_id') or event.get('session_id')
            if session_id and valid_session_id(session_id): return session_id
    return None


def valid_session_id(value):
    try: return str(uuid.UUID(str(value))) == str(value).lower()
    except (ValueError, TypeError): return False


def lead_verification_mcp_config(*, include_maestro=False, include_browsers=True) -> Path:
    """Private, role-scoped verification tools for the Engineering Lead.

    Never installs MCP tools globally or grants an unrestricted shell.
    """
    LOCAL.mkdir(parents=True,exist_ok=True)
    token_file = LOCAL / 'lead-verification-token'
    lease=os.environ.get('GASTON_SESSION_LEASE','')
    lease_file=LOCAL/'lead-token-lease'
    if not token_file.is_file() or (lease and (not lease_file.is_file() or lease_file.read_text()!=lease)):
        # Only the project-local MCP may delegate; this is not exposed as a CLI.
        token_file.write_text(secrets.token_hex(32), encoding='ascii')
        if os.name != 'nt': token_file.chmod(0o600)
        if lease:
            lease_file.write_text(lease)
            if os.name != 'nt':lease_file.chmod(0o600)
    token = token_file.read_text(encoding='ascii').strip()
    from task_runtime import MCP_TOOL_TIMEOUT_SECONDS
    servers={'gaston_verify':{'type':'stdio','command':sys.executable,
              'timeout':MCP_TOOL_TIMEOUT_SECONDS * 1000,
              'args':[str(runtime_script('verification_mcp.py'))],
              'env':{'GASTON_LEAD_TOKEN':token,'GASTON_SESSION_LEASE':lease,'GASTON_LEAD_PROVIDER':next((p for p in ('claude','codex') if SESSIONS._held_leases.get(lease)==(p,'reviewer')), 'claude')}}}
    # Use only the explicitly installed private MCP package. Never download
    # executable packages merely because a Lead is opening.
    try:
        command=playwright_tools.local_mcp_command(ROOT) if include_browsers else None
        if command and playwright_tools.chromium_installed(ROOT):
            folder=playwright_tools.test_workspace(ROOT)
            found=subprocess.run(['node','-e',
                 "console.log(require('@playwright/test').chromium.executablePath())"],
                 cwd=folder,capture_output=True,text=True,timeout=12,check=False)
            executable=found.stdout.strip()
            if found.returncode == 0 and executable and Path(executable).is_file():
                base=[*command[1:],'--isolated','--executable-path',executable]
                servers['gaston_browser']={
                    'type':'stdio','command':command[0],
                    'args':[*base,'--headless'],
                    'env':{'GSETTINGS_BACKEND':'memory'}}
                if playwright_tools.desktop_display_available():
                    servers['gaston_browser_visible']={
                        'type':'stdio','command':command[0],'args':base,
                        'env':{'GSETTINGS_BACKEND':'memory',**playwright_tools.desktop_display_environment()}}
    except (OSError,subprocess.TimeoutExpired):
        pass
    if include_maestro:
        maestro=detected_maestro()
        if maestro:
            servers['maestro']={'type':'stdio','command':maestro,'args':['mcp']}
    semantic=serena_tools.config(ROOT,'claude')
    if semantic:servers['gaston_serena']=semantic
    if project_state_name() == '.gaston':
        servers['gaston_verify']['env'].update({
            'GASTON_ENGINE_MODE':'central', 'GASTON_ENGINE_PROJECT':str(ROOT)})
    target=LOCAL/'lead-verification.mcp.json'
    write_json(target,{'mcpServers':servers})
    return target



# These are the existing Claude Lead exclusions. Both providers use the
# same selector; Codex's versioned opt-in additionally freezes known names.
LEAD_NATIVE_APPROVAL_EXCLUSIONS=frozenset({
    'git_commit','workspace_preview','workspace_housekeeping','workspace_document',
    'validate_evolution','export_toolkit','recover_verification_reservation','run_native_project_tests',
    'record_ui_design',  # New tool retains native approval; existing grants are unchanged.
    'run_performance_benchmark','performance_environment','estimate_capacity_workload','compare_performance_benchmarks','prepare_performance_tools',
})


def lead_safe_verification_names():
    from verification_mcp import TOOLS, CENTRAL_DISABLED_TOOLS
    excluded=set(LEAD_NATIVE_APPROVAL_EXCLUSIONS)
    if central_mode():excluded.update(CENTRAL_DISABLED_TOOLS)
    return {tool['name'] for tool in TOOLS if tool['name'] not in excluded}


CODEX_LEAD_PARITY_V1=frozenset({
    'abandon_empty_lead_task',
    'accept_without_check',
    'acceptance_evidence_detail',
    'browser_diagnose',
    'checkpoint_lead_context',
    'code_health',
    'complete_lead_implementation',
    'declare_review_only_documents',
    'defer_work_item',
    'delegate_to_builder',
    'delegation_status',
    'environment_status',
    'explain_test_changes',
    'explore_web_application',
    'extend_task_scope',
    'extend_work_plan',
    'finalize_delegated_task',
    'finish_mobile_verification',
    'git_inspect',
    'inspect_web_application',
    'inspect_workspace_files',
    'lead_context_budget',
    'lead_edit_files',
    'learning_report',
    'plan_work',
    'prepare_builder_dependencies',
    'prepare_builder_dependencies_offline',
    'prepare_checkpoint_acceptance',
    'project_roadmap_status',
    'quota_recovery_decision',
    'reconcile_builder_scope',
    'record_code_review',
    'record_engineering_lesson',
    'record_lead_inspection',
    'record_project_roadmap',
    'record_quota_recovery_job',
    'register_project_context_sources',
    'request_builder_revision',
    'request_docker_approval',
    'request_network_approval',
    'resolve_builder_questions',
    'resume_builder',
    'review_work_slice',
    'run_backend_tests',
    'run_backend_tests_offline',
    'run_http_smoke',
    'run_local_api_checks',
    'run_maestro_tests',
    'run_project_web_tests',
    'run_task_acceptance_check',
    'run_task_acceptance_check_offline',
    'run_web_smoke',
    'runtime_recovery_status',
    'start_existing_emulator',
    'start_lead_implementation',
    'supersede_work_item',
    'take_over_builder_task',
    'task_acceptance_report',
    'task_code_review',
    'task_metrics',
    'task_verification_plan',
    'verification_reservation_status',
    'verify_delegated_backend_task',
    'wait_for_builder',
    'work_plan_status',
    'work_plan_usage',
    'workspace_database',
    'workspace_diagnostics',
    'workspace_logs',
    'workspace_note',
    'workspace_overview',
    'workspace_processes',
})


def lead_safe_mcp_permission_rules() -> list[str]:
    """Individual Claude CLI permission rules, never a single CSV-like rule.

    Claude Code's --allowedTools consumes space-separated rules, while --tools
    uses comma-separated built-in names. Treating both flags the same can leave
    intended MCP permissions ineffective even though the server is configured.
    """
    approved = ['mcp__gaston_verify__' + name for name in sorted(lead_safe_verification_names())]
    # Unknown native tools and MCPs keep Claude's own permissions; do not
    # preapprove broad shell patterns when the old syntactic guard is removed.
    approved += ['Bash(pwd)']
    if serena_tools.executable(ROOT):approved += ['mcp__gaston_serena__'+name for name in sorted(serena_tools.SEMANTIC_TOOLS)]
    return approved


def claude_development_permission_mode() -> str:
    """Prefer provider-native auto mode on current CLIs, auto-edits on older ones."""
    try:
        result=subprocess.run(['claude','--version'],capture_output=True,text=True,timeout=5,check=False)
        match=re.search(r'(?<!\d)(\d+)\.(\d+)\.(\d+)',result.stdout or '')
        if result.returncode==0 and match and tuple(map(int,match.groups()))>=(2,1,283):
            return 'auto'
    except (OSError,subprocess.TimeoutExpired):
        pass
    return 'acceptEdits'


def claude_commit_convention_args() -> list[str]:
    """Session-local provider attribution policy; never modify user/project settings."""
    return ['--settings', json.dumps({'includeGitInstructions':False,
            'attribution':{'commit':'','pr':'','sessionUrl':False}},separators=(',',':'))]


def claude_lead_permission_args(*, interactive=False) -> list[str]:
    """Normal Lead work can edit automatically; structured review stays distinct."""
    mode=claude_development_permission_mode() if interactive else 'default'
    return ['--permission-mode', mode, '--allowedTools', *lead_safe_mcp_permission_rules(),
            *claude_commit_convention_args()]


def claude_prompt_refresh_args() -> list[str]:
    """Rebuild resumed session prompts when supported by installed Claude CLI.

    Claude Code snapshots the first system prompt even across --resume; merely
    passing --append-system-prompt on resume is NOT enough (CLI docs). This
    flag was introduced in Claude Code 2.1.257. Avoid breaking older CLIs.
    """
    try:
        result = subprocess.run(['claude', '--version'], capture_output=True,
                                text=True, timeout=5, check=False)
        match = re.search(r'(?<!\d)(\d+)\.(\d+)\.(\d+)', result.stdout or '')
        if result.returncode == 0 and match and tuple(int(x) for x in match.groups()) >= (2,1,257):
            return ['--system-prompt-snapshot', 'off']
    except (OSError, subprocess.TimeoutExpired):
        pass
    return []


LEAD_FINISH_GUIDANCE = (
    'The developer must be able to trust the result without checking it. Every open point the Builder reports or Gaston finds is work to '
    'finish, not text to pass on: send back what can be done, and leave open only what truly needs the developer. Turn each correction into '
    'a lasting check: a design or type that rules the mistake out, a lint rule, or a test. When a pattern keeps going wrong, forbid it outside the one place that handles it, have the message of the rule name the right way, and correct every old occurrence, because agents copy what they find. For a new application set up strict type and lint '
    'rules that fail its checks, before the features, with the boundaries between its parts as import rules. For state, money and concurrency ask for property-based tests with generated inputs. '
    'When screens of a web application changed, use explore_web_application on the finished work: it clicks and types like a person, keeps the steps to each problem '
    'and a map of its pages and controls in local/app-maps, which later work builds on. '
    'Prove each requirement with a passing test; observe it in the running product when no test can show it. '
    'Give results in the conversation, first what works, then the few points left open. Do not create Markdown reports, status files, plans '
    'or handoff documents in the project unless the developer asks for one; Gaston keeps plans and evidence itself. '
)


def lead_runtime_brief() -> str:
    """Provider-independent role contract and fresh workspace facts."""
    try:
        found = workspace_git.repositories(ROOT)
        names = [p.relative_to(ROOT.resolve()).as_posix() for p in found]
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        names = []
        state = 'Git detection unavailable (' + str(exc)[:120] + ')'
    else:
        state = ('Detected Git repositories: ' + ', '.join(names[:20])) if names else (
            'No Git roots detected by the startup scan; run git_inspect before concluding no repository exists')
    if central_mode():
        repair_guidance='Preserve incidents and report engine defects for correction through a verified signed release; do not stage project-local toolkit changes. '
        evolution_guidance='Central engine is immutable; use signed releases and `dev update`, not project-local evolution. '
    else:
        repair_guidance='Use stage_evolution with incident_id and verify the candidate. '
        evolution_guidance='Stage, review, validate and queue reproducible toolkit fixes for idle startup. '
    return ('Gaston Lead runtime capabilities: use native Codex/Claude tools (including Bash, editors, planning, plugins and subagents) under native permissions. Gaston adds coordination, evidence and continuity, not a replacement for native tools. '
            'Lead owns architecture, investigations, independent testing and acceptance; delegate substantial project implementation to Builder by default, even without Serena; use native edits for small Lead-owned changes, test setup and justified takeover after actual delegation failure or review findings. Use git_inspect and workspace_overview when useful. Preserve unrelated work; coordinate actual overlapping work and active verification; do not bypass provider permissions. '
            'Use plan_work when helpful, or delegate one coherent scoped task directly with goals, criteria and relevant preflight. Use actual findings to decide correction, continuation or takeover, not a fixed retry count. While a Builder runs, start every other item listed in builders_can_start_together that you are ready to brief, do independent work, then register one wait_for_builder subscription (task_ids for several Builders); if it is already active, use its original notification. Do not repeatedly wait or poll. Use native diagnostics for actual tool failures. '
            'For scoped Lead implementation, start_lead_implementation before editing; complete_lead_implementation captures real native changes. lead_edit_files is optional. Review actual diffs and tests, record evidence and material findings; reuse unchanged evidence. Task-linked checks and final acceptance still require real current results. Never infer a test pass, compliance or deployment readiness. '
            'Run relevant real project tests, including service/API/DB and client effects where justified; run_native_project_tests can link fresh results from existing local test commands. When acceptance is held back, follow its next_steps: restore or explain tests that stopped running, and let only the developer accept work without a check. Use scoped Docker via allow_docker=true for cached local fixtures without additional approval; no Internet access implied. Normal development may retrieve public documentation and project dependencies over the Internet without separate Gaston approval. Isolated acceptance checks remain offline unless explicitly authorized online. Obtain explicit developer approval before production operations, destructive changes, commits, publication, privileged system installs or transmitting private project data. '
            'Reason deeply about system architecture, boundaries, domain/data contracts, reliability, concurrency, security, maintainability and consequential tradeoffs. Avoid unjustified abstractions and arbitrary complexity. '
            'Consult approved project context when relevant; preserve outstanding task IDs and decisions across native compaction and recovery. Keep logs private, tool output focused, and do not repeat unchanged work. Resume interrupted tasks without erasing history. If a Lead task was explicitly cancelled and its scoped modifications reverted, use abandon_empty_lead_task with developer confirmation; it verifies rollback, preserves history and reopens the plan item. Never fake completion or bypass workspace_not_idle. If blocked, diagnose and pursue safe alternatives. ' + repair_guidance + evolution_guidance + state + '. ' + PROJECT_INSTRUCTION_GUIDANCE + ' ' + LEAD_TOOL_GUIDANCE + ' ' + LEAD_ENGINEERING_GUIDANCE + ' ' + LEAD_FINISH_GUIDANCE + __import__('ui_quality').LEAD_GUIDANCE)

def lead_safe_mcp_permissions() -> str:
    """Backward-compatible representation for documentation/legacy checks."""
    return ','.join(x for x in lead_safe_mcp_permission_rules() if x.startswith('mcp__'))


def builder_runtime_brief() -> str:
    """Both providers retain native implementation capabilities, not Lead authority."""
    return ('You are the Gaston Builder. Implement the authorized task using native tools, skills, research, connected MCP servers, local commands and scoped tests under provider-native permissions. Serena is a standard fresh-setup tool; if it becomes unavailable, use native source navigation, report the outage and continue. '
            'Use the declared write scope as a coordination plan, not a file-edit permission list. Make necessary project changes, preserve unrelated work and self-review the diff, integration contracts and architecture boundaries. Optimize for production-quality correctness and maintainability, not minimum code. Explain non-obvious invariants. '
            'Run focused self-tests and correct discovered implementation defects for the authorized task before handoff. For Java, the optional offline-only builder_compile helper records compile evidence; use it when useful. Report real results and missing dependencies; ordinary native project dependency downloads and public research are permitted. The Lead can use prepare_builder_dependencies for the managed cache when needed. Keep explicitly offline verification offline. Do not bypass native permissions, expose secrets, touch production, or use the private Lead verifier. '
            'The Lead independently reviews and verifies the outcome. Your own self-test is not acceptance. Never stage, commit, publish or perform destructive operations without explicit authorization. ' + PROJECT_INSTRUCTION_GUIDANCE + ' ' + BUILDER_ENGINEERING_GUIDANCE + ' ' + __import__('ui_quality').BUILDER_GUIDANCE)

def claude_builder_mcp_args():
    semantic=serena_tools.config(ROOT,'claude')
    if not semantic:return []
    target=LOCAL/'builder-semantic.mcp.json'
    write_json(target,{'mcpServers':{'gaston_serena':semantic}})
    return ['--mcp-config',str(target)]


def claude_builder_permission_args(*, planning: bool = False) -> list[str]:
    """Retain native tools and connector permissions. Planning stays read-only."""
    args=['--permission-mode', 'plan' if planning else claude_development_permission_mode(), '--disallowedTools', 'mcp__gaston_verify__*',
          *claude_commit_convention_args()]
    if serena_tools.executable(ROOT):args += ['--allowedTools', *('mcp__gaston_serena__'+name for name in sorted(serena_tools.SEMANTIC_TOOLS))]
    return args


def codex_builder_permission_args(sandbox: str, *, interactive: bool) -> list[str]:
    """Keep the native workspace sandbox and noninteractive approval boundary."""
    args = ['--sandbox', sandbox]
    if sandbox=='workspace-write':
        args += ['-c','sandbox_workspace_write.network_access=true']
    if not interactive:
        args += ['-c', 'approval_policy="never"']
    return args


def codex_builder_env() -> dict:
    env = dict(os.environ)
    env.pop('GASTON_LEAD_TOKEN', None)
    env.pop('GASTON_READONLY_DATABASE_URL', None)
    env.pop('GASTON_DATABASE_ALLOW_FIXTURE_DATA', None)
    return env


def codex_lead_permission_args(*, interactive: bool, approval_mode='inherit') -> list[str]:
    """Explicit session-local prompt policy; never auto-approve a native tool.

    Only an interactive Lead with developer-selected on-request may request
    native approval prompts. Structured reviews keep read-only/never even
    when they reuse the same enrolled session. Managed native requirements
    remain authoritative; never fall back to unrestricted execution.
    """
    if approval_mode not in ('inherit','on-request'):
        raise ValueError('Unknown Codex interactive approval preference')
    args = ['--sandbox', 'workspace-write' if interactive else 'read-only']
    if interactive:
        args += ['-c','sandbox_workspace_write.network_access=true']
    if not interactive:
        args += ['-c', 'approval_policy="never"']
    elif approval_mode=='on-request':
        args += ['-c', 'approval_policy="on-request"']
    return args


def codex_interactive_approval_mode(cfg):
    """Existing projects can choose a session-local mode without reinstalling."""
    from setup_wizard import select_codex_lead_approval
    pref=cfg.get('preferences',{})
    return select_codex_lead_approval(pref, interactive=sys.stdin.isatty() and sys.stdout.isatty(),
                                     lang=pref.get('setup_language','en'))


def codex_interactive_routine_mode(cfg, approval_mode):
    """Migrate an existing Lead once, without changing provider config or session."""
    from setup_wizard import select_codex_routine_tools
    prefs=cfg.get('preferences',{})
    interactive=sys.stdin.isatty() and sys.stdout.isatty()
    mode=select_codex_routine_tools(prefs,approval_mode=approval_mode,interactive=interactive,
                                    lang=prefs.get('setup_language','en'))
    if interactive and approval_mode=='on-request' and prefs.get('codex_routine_tools')!=mode:
        # Persist the actual developer choice only; reload within the normal
        # workspace mutation guard to avoid losing other saved preferences.
        import orchestration
        with orchestration.mutation_guard(ROOT):
            saved=load_json(CFG_FILE)
            saved_pref=saved.setdefault('preferences',{})
            saved_pref.update(codex_lead_approval=approval_mode,codex_routine_tools=mode)
            write_json(CFG_FILE,saved)
        prefs.update(codex_lead_approval=approval_mode,codex_routine_tools=mode)
    return mode


def codex_interactive_lead_tool_profile(cfg):
    """One workspace choice, retained on resume; never broaden older consent silently."""
    from setup_wizard import select_codex_lead_tool_profile
    prefs=cfg.get('preferences',{})
    interactive=sys.stdin.isatty() and sys.stdout.isatty()
    if not interactive:return 'native'
    profile=select_codex_lead_tool_profile(prefs,interactive=True,lang=prefs.get('setup_language','en'))
    if prefs.get('codex_lead_tool_profile')!=profile:
        import orchestration
        with orchestration.mutation_guard(ROOT):
            saved=load_json(CFG_FILE)
            saved.setdefault('preferences',{})['codex_lead_tool_profile']=profile
            write_json(CFG_FILE,saved)
        prefs['codex_lead_tool_profile']=profile
    return profile


def codex_interactive_lead_tool_modes(cfg):
    """No nested approval questionnaires on every interactive Lead resume."""
    prefs=cfg.get('preferences',{})
    profile=prefs.get('codex_lead_tool_profile','native')
    if profile not in ('native','claude-v1'):profile='native'
    policy=prefs.get('codex_lead_approval','inherit')
    if policy not in ('inherit','on-request'):policy='inherit'
    if profile=='claude-v1':
        return policy,'native','native',profile
    # Ordinary coordination is automatic unless explicitly disabled. Browser
    # permissions and exceptional provider operations remain separate.
    interactive=sys.stdin.isatty() and sys.stdout.isatty()
    routine='routine-v1' if interactive and prefs.get('codex_routine_tools','routine-v1')=='routine-v1' else 'native'
    browser='browser-v1' if interactive and prefs.get('codex_browser_tools')=='browser-v1' else 'native'
    return policy,routine,browser,profile


def codex_interactive_browser_mode(cfg):
    """Remember separate consent for ordinary browser tools in this workspace."""
    from setup_wizard import select_codex_browser_tools
    prefs=cfg.get('preferences',{})
    interactive=sys.stdin.isatty() and sys.stdout.isatty()
    if not interactive or not playwright_tools.local_mcp_command(ROOT):
        return 'native'
    mode=select_codex_browser_tools(prefs,interactive=True,lang=prefs.get('setup_language','en'))
    if prefs.get('codex_browser_tools')!=mode:
        import orchestration
        with orchestration.mutation_guard(ROOT):
            saved=load_json(CFG_FILE)
            saved.setdefault('preferences',{})['codex_browser_tools']=mode
            write_json(CFG_FILE,saved)
        prefs['codex_browser_tools']=mode
    return mode


# Fixed names only: do not silently approve newly installed MCP capabilities.
# Browser interaction can submit forms and navigate outside localhost; this
# separately consented interactive browser is NOT the offline test worker.
CODEX_BROWSER_TOOLS_V1=frozenset({
    'browser_navigate','browser_navigate_back','browser_snapshot',
    'browser_click','browser_type','browser_fill_form','browser_select_option',
    'browser_press_key','browser_hover','browser_drag','browser_resize',
    'browser_wait_for','browser_take_screenshot','browser_tabs','browser_close',
})


# Additional ordinary browser inspection tools in the explicitly selected
# Claude-style profile. No arbitrary Node/Playwright code or file upload.
CODEX_BROWSER_PARITY_V1=CODEX_BROWSER_TOOLS_V1 | frozenset({
    'browser_console_messages','browser_network_requests','browser_network_request',
    'browser_handle_dialog','browser_emulate_media','browser_find','browser_drop',
})


def codex_lead_serena_args(*, profile='native'):
    args=serena_tools.codex_args(ROOT)
    if args and profile=='claude-v1':
        for tool in sorted(serena_tools.SEMANTIC_TOOLS):
            args+=['-c','mcp_servers.gaston_serena.tools.'+tool+'.approval_mode="approve"']
    return args


def codex_last_turn_policy(root, sid):
    """Bounded native transcript facts, not proof of current approval policy."""
    path=ti._native_file('codex',sid)
    if path is None:return 'unknown'
    try:
        with path.open('rb') as stream:
            first=stream.readline(256*1024)
            meta=json.loads(first)
            payload=meta.get('payload',{})
            if (meta.get('type')!='session_meta' or not isinstance(payload,dict)
                    or str(payload.get('id',payload.get('session_id',''))).lower()!=str(sid).lower()
                    or not isinstance(payload.get('cwd'),str)
                    or Path(payload['cwd']).resolve()!=Path(root).resolve()):
                return 'unknown'
            stream.seek(0,os.SEEK_END)
            length=stream.tell()
            offset=max(0,length-1024*1024)
            stream.seek(offset)
            if offset:stream.readline()
            latest='unknown'
            for raw in stream:
                try:record=json.loads(raw)
                except (ValueError,UnicodeError):continue
                if not isinstance(record,dict) or record.get('type')!='turn_context':continue
                context=record.get('payload')
                if not isinstance(context,dict):continue
                cwd=context.get('cwd')
                if isinstance(cwd,str) and Path(cwd).resolve()!=Path(root).resolve():continue
                policy=context.get('approval_policy')
                latest=policy if policy in ('never','on-request','on-failure','untrusted') else 'unknown'
            return latest
    except (OSError,ValueError,TypeError,AttributeError,RuntimeError):
        return 'unknown'


def codex_lead_mcp_args(*, interactive=False, include_maestro=False, routine_mode='native', browser_mode='native', profile='native') -> list[str]:
    """Forward role-local servers and only explicitly selected routine approvals."""
    if routine_mode not in ('native','routine-v1'):
        raise ValueError('Unknown Codex routine-tool permission preference')
    if browser_mode not in ('native','browser-v1'):
        raise ValueError('Unknown Codex browser-tool permission preference')
    if profile not in ('native','claude-v1'):
        raise ValueError('Unknown Codex Lead tool profile')
    servers=load_json(lead_verification_mcp_config(
        include_browsers=interactive, include_maestro=interactive and include_maestro))['mcpServers']
    names=['gaston_verify']
    if interactive:
        names+=['gaston_browser','gaston_browser_visible']
        if include_maestro:names.append('maestro')
    result=[]
    for name in names:
        if name not in servers:continue
        conf=servers[name];prefix='mcp_servers.'+name+'.'
        for key in ('command','args'):
            result+=['-c',prefix+key+'='+json.dumps(conf[key])]
        if 'timeout' in conf:
            result+=['-c',prefix+'tool_timeout_sec='+str(conf['timeout']//1000)]
        for key,value in sorted(conf.get('env',{}).items()):
            result+=['-c',prefix+'env.'+key+'='+json.dumps(value)]
        if name=='gaston_verify':
            result+=['-c',prefix+'env_vars='+json.dumps(
                ['GASTON_READONLY_DATABASE_URL','GASTON_DATABASE_ALLOW_FIXTURE_DATA'])]
            approved=set()
            if interactive and profile=='claude-v1':
                approved=CODEX_LEAD_PARITY_V1 & lead_safe_verification_names()
            elif interactive and routine_mode=='routine-v1':
                from verification_mcp import CODEX_ROUTINE_TOOLS_V1, TOOLS, CENTRAL_DISABLED_TOOLS
                registered={tool['name'] for tool in TOOLS}
                if central_mode():registered.difference_update(CENTRAL_DISABLED_TOOLS)
                approved=CODEX_ROUTINE_TOOLS_V1 & registered
            for tool in sorted(approved):
                result+=['-c',prefix+'tools.'+tool+'.approval_mode="approve"']
        elif interactive and name in ('gaston_browser','gaston_browser_visible'):
            approved=(CODEX_BROWSER_PARITY_V1 if profile=='claude-v1' else
                      CODEX_BROWSER_TOOLS_V1 if browser_mode=='browser-v1' else ())
            for tool in sorted(approved):
                result+=['-c',prefix+'tools.'+tool+'.approval_mode="approve"']
    return result


def codex_approval_notice(root: Path) -> str:
    """Read declared simple settings, never infer the effective policy."""
    home=Path(os.environ.get('CODEX_HOME') or Path.home()/'.codex')
    for config in (home/'config.toml',Path(root)/'.codex/config.toml'):
        try:
            if config.is_symlink() or config.stat().st_size>1024*1024:continue
            for line in config.read_text(encoding='utf8').splitlines():
                if line.lstrip().startswith('['):break
                if re.fullmatch(r"""\s*approval_policy\s*=\s*["']never["']\s*(?:#.*)?""",line):
                    return ('Codex config declares approval_policy=never. Effective policy can differ; '
                            'check /status. Gaston tools requiring approval may be blocked. '
                            'Use a native approval-enabled session if your policy permits; Gaston will not override it.')
        except (OSError,UnicodeError):
            continue
    return ('Codex native approval policy is inherited; check /status if a Gaston tool needs approval. '
            'Registration alone does not establish tool execution or browser access.')


def recover_claude_session(role: str):
    """Called only under the role lock. Never delete provider transcripts.

    A failed startup can leave an enrolled UUID without a native conversation.
    Archive only a missing local binding; preserve any existing transcript and
    fail closed if the provider store cannot be inspected.
    """
    from session_store import claude_transcript_missing
    existing = SESSIONS.get('claude',role)
    if existing and existing.get('status') in ('initializing', 'attention', 'ready'):
        missing = claude_transcript_missing(existing['id'],
                    allow_absent_store=existing['status'] in ('initializing','attention'))
        if missing:
            SESSIONS.rotate('claude',role)
            print('Previous Claude conversation is missing locally; starting a new session.',flush=True)
            return None
    return existing


def claude_result(stdout: str) -> dict:
    """Find the final result, in a stream of events or as the only object."""
    for line in reversed(stdout.splitlines()):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get('type', 'result') == 'result':
            return event
    raise ValueError('no final result in the output')


def claude_structured(prompt: str, schema: dict, path: Path, model: str, *, role: str):
    if not command_exists('claude'):
        fail('Claude Code CLI unavailable')
    with SESSIONS.locked('claude','reviewer'):
        existing = recover_claude_session('reviewer')
        if existing:
            session_args = ['--resume', existing['id']]
        else:
            session_id = str(uuid.uuid4())
            SESSIONS.bind('claude', session_id, status='initializing',role='reviewer')
            session_args = ['--session-id', session_id]
        # The Lead can execute independent, allowlisted verification via its
        # private MCP; native tools use Claude permissions and the Lead role contract.
        cmd = ['claude', '-p', *session_args, *(['--model', claude_model_id(model)] if model else []),
               *claude_effort_args('claude','reviewer'),
               '--mcp-config', str(lead_verification_mcp_config()),
               *claude_prompt_refresh_args(),
               *claude_lead_permission_args(),
               '--append-system-prompt', lead_runtime_brief(),
               '--json-schema', json.dumps(schema, separators=(',', ':')),
               '--output-format', 'json']
        result = run_process(cmd, path.with_suffix('.log'), stdin=prompt, ai=True, env=claude_role_env('reviewer'))
        if result.returncode:
            SESSIONS.mark('claude', 'attention', role='reviewer')
            fail(f'Claude {role} failed; existing session kept. Inspect {path.with_suffix(".log")}')
        try:
            envelope = json.loads(result.stdout)
            structured = envelope.get('structured_output')
            if structured is None: structured = json.loads(envelope['result'])
            if isinstance(structured, str): structured = json.loads(structured)
            if not isinstance(structured, dict): raise ValueError('Not a JSON object')
        except (KeyError, ValueError, json.JSONDecodeError) as exc:
            SESSIONS.mark('claude', 'attention', role='reviewer')
            fail(f'Claude returned no usable structured result: {exc}. Session preserved.')
        write_json(path, structured)
        SESSIONS.mark('claude', 'ready',role='reviewer')
        return structured


def builder_report(text: str, schema: dict) -> dict | None:
    """Read the report a Builder wrote at the end of its last message, if it is complete."""
    decoder = json.JSONDecoder()
    report = None
    for start in (m.start() for m in re.finditer(r'^[ \t]*\{', text, re.M)):
        try:
            data, _ = decoder.raw_decode(text[start:].lstrip())
        except ValueError:
            continue
        if isinstance(data, dict) and _matches_report_schema(data, schema):
            report = data
    return report


def _matches_report_schema(data: dict, schema: dict) -> bool:
    """Check the flat report fields; the report schemas use only strings and string lists."""
    properties = schema.get('properties', {})
    if any(name not in data for name in schema.get('required', [])):
        return False
    if schema.get('additionalProperties') is False and set(data) - set(properties):
        return False
    for name, rule in properties.items():
        if name not in data:
            continue
        value = data[name]
        if rule.get('type') == 'string' and not isinstance(value, str):
            return False
        if rule.get('type') == 'array' and not (isinstance(value, list) and all(isinstance(x, str) for x in value)):
            return False
        if 'enum' in rule and value not in rule['enum']:
            return False
    return True


def codex_work_report_request(schema: dict) -> str:
    """Describe the report in words, so that it does not constrain the work itself."""
    return ('\n\nHOW TO REPORT: Work normally first. Progress messages are plain text. Only when the work is finished, '
            'or a real blocker stops it, end with one JSON object that follows this schema: '
            + json.dumps(schema, separators=(',', ':')))


CODEX_REPORT_PROMPT = (
    'Your turn has ended. Do not run commands or edit files now. Report what you actually did in this task, '
    'in the required format. If you made no changes, say so and state the concrete reason.')
CODEX_REPORT_TIMEOUT_SECONDS = 600


def codex_structured(prompt: str, schema: dict, path: Path, model: str,
                     sandbox: str, *, role: str):
    if not command_exists('codex'):
        fail('Codex CLI unavailable')
    schema_file = path.with_suffix('.schema.json')
    write_json(schema_file, schema)
    session_role = 'build' if role in ('build','plan') else 'reviewer'
    session_role = 'builder' if session_role == 'build' else session_role
    slot = builder_slot() if session_role == 'builder' else session_role
    with SESSIONS.locked('codex',slot):
        existing = SESSIONS.get('codex',slot)
        existing,before,rotation=ti.begin_builder(SESSIONS,ROOT,'codex',existing,path,role=session_role,slot=slot)
        permissions = (codex_lead_permission_args(interactive=False) if session_role == 'reviewer'
                       else codex_builder_permission_args(sandbox, interactive=False))
        effort_args=codex_effort_args('codex',session_role)
        cmd = ['codex', 'exec', '--json', *permissions,
               *effort_args,
               *(codex_lead_mcp_args() if session_role=='reviewer' else []), *serena_tools.codex_args(ROOT)]
        # Codex exec requires an explicit opt-out when the workspace itself is not a Git repo.
        git_root = subprocess.run(['git', '-C', str(ROOT), 'rev-parse', '--is-inside-work-tree'],
                                  capture_output=True, text=True, check=False)
        if git_root.returncode != 0 or git_root.stdout.strip() != 'true':
            cmd.append('--skip-git-repo-check')
        if model: cmd += ['--model', model]
        output_target=path.with_name(path.stem+'-pending-'+uuid.uuid4().hex+'.json')
        # Codex applies --output-schema to every message of the turn, including
        # the progress messages it writes before it starts working. A Builder
        # works without it and is asked for the strict report only if needed.
        working = role == 'build'
        base_cmd = list(cmd)
        if not working: cmd += ['--output-schema', str(schema_file)]
        cmd += ['--output-last-message', str(output_target)]
        if existing: cmd += ['resume', existing['id']]
        cmd += ['-']
        if session_role == 'reviewer':
            prompt = lead_runtime_brief() + '\n\n' + prompt
        else:
            prompt = builder_runtime_brief() + '\n\n' + prompt
            if working: prompt += codex_work_report_request(schema)
        log=ti.attempt_log(path) if rotation is not None else path.with_suffix('.log')
        # Keep the previous durable implementation result on disk while the
        # provider writes a distinct pending output. An interrupted run cannot
        # lose prior paths or be mistaken for a successful structured result.
        if rotation is not None and path.is_file():
            shutil.copy2(path,path.with_name(path.stem+'-previous-'+uuid.uuid4().hex+'.json'))
        requested_options={'model':model or None,'sandbox':sandbox,'approval_policy':'never',
                           'reasoning_effort':next((json.loads(arg.split('=',1)[1]) for arg in effort_args
                               if arg.startswith('model_reasoning_effort=')),None)}
        result=None; observed=None
        try:
            from task_runtime import BUILDER_PROVIDER_TIMEOUT_SECONDS
            result = run_process(cmd, log, stdin=prompt, ai=True,
                                 **({'timeout':BUILDER_PROVIDER_TIMEOUT_SECONDS} if role=='build' else {}),
                                 env=codex_builder_env() if session_role == 'builder' else None)
            observed = extract_codex_thread(result.stdout)
            thread = observed or (existing or {}).get('id')
            if (working and result.returncode == 0 and thread
                    and not (existing and observed and observed != existing['id'])):
                final = output_target.read_text(encoding='utf8', errors='replace') if output_target.is_file() else ''
                report = builder_report(final, schema)
                if report is not None:
                    write_json(output_target, report)
                else:
                    output_target.unlink(missing_ok=True)
                    log = path.with_name('report-' + path.stem + '.log')
                    result = run_process([*base_cmd, '--output-schema', str(schema_file), '--output-last-message',
                                          str(output_target), 'resume', thread, '-'], log, stdin=CODEX_REPORT_PROMPT,
                                         ai=True, timeout=CODEX_REPORT_TIMEOUT_SECONDS, env=codex_builder_env())
        finally:
            if not observed and rotation is not None and log.is_file():
                try:
                    with log.open(encoding='utf8',errors='replace') as stream:
                        for line in stream:
                            observed=extract_codex_thread(line)
                            if observed:break
                except OSError:pass
            mismatch=bool(existing and observed and observed!=existing['id'])
            if not existing and observed:
                SESSIONS.bind('codex', observed, status='initializing',role=slot)
            if rotation is not None and not mismatch:
                try:ti.finish_builder(ROOT,'codex',observed or (existing or {}).get('id'),path,before,rotation,returncode=result.returncode if result is not None else None,requested_options=requested_options,slot=slot)
                except (OSError,ValueError,TypeError,KeyError) as exc:print('Token telemetry unavailable: '+type(exc).__name__,flush=True)
        if mismatch:
            fail('Codex resumed a DIFFERENT session. Refusing to rebind; inspect CLI version and logs.')
        if result.returncode:
            if SESSIONS.get('codex',slot): SESSIONS.mark('codex', 'attention',role=slot)
            if role=='build' and result.returncode==124 and result.stderr=='Timed out':
                if log.name.startswith('report-'):
                    fail(f'The Builder finished its turn but did not report in {CODEX_REPORT_TIMEOUT_SECONDS}s; its edits and session are preserved. Resume the same task. Inspect {log}')
                fail(f'Builder execution deadline reached ({BUILDER_PROVIDER_TIMEOUT_SECONDS}s); partial work and session preserved. Resume the same task if needed. Inspect {log}')
            quota = codex_usage_limit_in_output(result.stdout)
            if quota is not None:
                fail(codex_usage_limit_failure(quota, session_role=session_role,
                     session_preserved=bool(SESSIONS.get('codex',slot)), path=path, log=log))
            fail(f'Codex {role} failed. Session was not silently replaced; inspect {log}')
        if not SESSIONS.get('codex',slot):
            fail('Codex produced no thread.started ID; cannot guarantee persistent reuse. Inspect CLI JSON log, then bind explicitly.')
        if not output_target.exists():
            SESSIONS.mark('codex', 'attention',role=slot)
            fail(f'Codex {role} returned no structured output; session preserved')
        try:
            data = load_json(output_target)
        except SystemExit:
            SESSIONS.mark('codex','attention',role=slot)
            raise
        os.replace(output_target,path)
        SESSIONS.mark('codex', 'ready',role=slot)
        return data


def builder_slot() -> str:
    """The conversation that Gaston chose for this Builder; the only one unless several work."""
    from session_store import BUILDER_SLOTS
    value = os.environ.get('GASTON_BUILDER_SLOT')
    return value if value in BUILDER_SLOTS else BUILDER_SLOTS[0]


def provider_structured(provider: str, prompt: str, schema: dict, path: Path,
                        config: dict, role: str):
    if provider == 'codex':
        return codex_structured(prompt, schema, path, config.get('models',{}).get('codex_reviewer' if role in ('review','feedback','lead_plan') else 'codex_builder',''),
                                'read-only' if role in ('review','feedback','plan','lead_plan') else 'workspace-write', role=role)
    if provider == 'claude':
        if role in ('review','feedback','lead_plan'):
            return claude_structured(prompt, schema, path, config.get('models',{}).get('claude_reviewer',''), role=role)
        # Dedicated Claude builder session, used only when Claude is explicitly
        # selected as builder (not the registered read-only reviewer).
        slot = builder_slot()
        with SESSIONS.locked('claude',slot):
            existing = recover_claude_session(slot)
            existing,before,rotation=ti.begin_builder(SESSIONS,ROOT,'claude',existing,path,role='builder',slot=slot)
            if existing:
                session_args = ['--resume', existing['id']]
            else:
                session_id = str(uuid.uuid4())
                SESSIONS.bind('claude', session_id, status='initializing',role=slot)
                session_args = ['--session-id', session_id]
            model = config.get('models', {}).get('claude_builder', '')
            cmd = ['claude', '-p', *session_args,
                   *(['--model', claude_model_id(model)] if model else []),
                   *claude_builder_permission_args(planning=role=='plan'), *claude_builder_mcp_args(),
                   *claude_prompt_refresh_args(),
                   '--append-system-prompt', builder_runtime_brief(),
                   '--json-schema', json.dumps(schema, separators=(',', ':')),
                   # Events as they happen show the developer what the Builder does.
                   '--output-format', 'stream-json', '--verbose']
            cmd += claude_effort_args('claude','builder')
            log=ti.attempt_log(path) if rotation is not None else path.with_suffix('.log')
            if rotation is not None and path.is_file():shutil.copy2(path,path.with_name(path.stem+'-previous-'+uuid.uuid4().hex+'.json'))
            result=None
            try:
                from task_runtime import BUILDER_PROVIDER_TIMEOUT_SECONDS
                result = run_process(cmd, log, stdin=prompt, ai=True, env=claude_role_env('builder'),
                                     **({'timeout':BUILDER_PROVIDER_TIMEOUT_SECONDS} if role=='build' else {}))
            finally:
                if rotation is not None:
                    try:ti.finish_builder(ROOT,'claude',SESSIONS.get('claude',slot)['id'],path,before,rotation,returncode=result.returncode if result is not None else None,slot=slot)
                    except (OSError,ValueError,TypeError,KeyError) as exc:print('Token telemetry unavailable: '+type(exc).__name__,flush=True)
            if result.returncode:
                SESSIONS.mark('claude', 'attention',role=slot)
                if role=='build' and result.returncode==124 and result.stderr=='Timed out':
                    fail(f'Builder execution deadline reached ({BUILDER_PROVIDER_TIMEOUT_SECONDS}s); partial work and session preserved. Resume the same task if needed. Inspect {log}')
                fail(f'Claude build failed; session preserved. Inspect {path.with_suffix(".log")}')
            try:
                envelope = claude_result(result.stdout)
                data = envelope.get('structured_output')
                if data is None: data = json.loads(envelope['result'])
                if isinstance(data, str): data = json.loads(data)
                if not isinstance(data, dict): raise ValueError('Not a JSON object')
            except (KeyError, ValueError, json.JSONDecodeError) as exc:
                SESSIONS.mark('claude', 'attention',role=slot)
                fail(f'Claude build did not produce structured output: {exc}')
            write_json(path, data)
            SESSIONS.mark('claude', 'ready',role=slot)
            return data
    fail(f'Unsupported provider {provider}')


def find_builder(requested: str):
    if requested == 'auto':
        return choose('codex', 'claude')
    return requested if command_exists(requested) else None


def find_reviewer(requested: str, builder: str):
    if requested == 'none': return None
    if requested == 'auto':
        other = 'claude' if builder == 'codex' else 'codex'
        return other if command_exists(other) else builder if command_exists(builder) else None
    # Two separately registered sessions make same-provider review possible.
    return requested if command_exists(requested) else None


MODEL_ROLES = ('codex_builder', 'codex_reviewer', 'claude_builder', 'claude_reviewer')


def models_command(operation='show', role=None, name=None):
    """Show or update role-specific models and efforts."""
    cfg=load_config()
    models=cfg.setdefault('models',{})
    prefs=cfg.get('preferences',{})
    assigned=[(r,prefs.get(r,'codex' if r=='builder' else 'claude')) for r in ('builder','reviewer')]
    if role=='lead': role='reviewer'
    if operation in ('set','reset'):
        if role in ('builder','reviewer'):
            role=prefs.get(role,'codex' if role=='builder' else 'claude')+'_'+role
        if role not in MODEL_ROLES:
            fail('Choose builder or reviewer (or a provider_role combination)')
        if operation=='set':
            if not name or not name.strip() or len(name)>128:
                fail('Supply a valid model ID')
            models[role]=name.strip()
        else:
            provider, assigned_role=role.split('_',1)
            model=recommended_model(provider,assigned_role)
            if not model:
                fail('Cannot determine a recommended Codex model. Run dev init to update the local Codex model catalog')
            models[role]=model
        provider,assigned_role=role.split('_',1)
        if provider=='codex':
            proposed=configured_effort(cfg,provider,assigned_role)
            ok,reason=verify_codex_model_effort(models[role],proposed,verified=cfg.get('codex_verified_pairs'))
            if not ok:
                fail('Model/effort combination rejected: '+reason)
            cfg.setdefault('reasoning',{})[role]=proposed
        write_json(CFG_FILE,cfg)
    print('Models')
    for assigned_role,provider in assigned:
        if provider not in ('codex','claude'):continue
        key=f'{provider}_{assigned_role}'
        print(f'  {("Lead" if assigned_role=="reviewer" else "Builder"):<9} {provider.capitalize():<7} {models.get(key) or "NOT CONFIGURED"} | reasoning: {configured_effort(cfg,provider,assigned_role)}')
        newer=newer_model(provider,models.get(key))
        if newer:
            print(f'            Newer model available: {newer}. Yours stays until you change it.')
    if operation!='show' or not sys.stdin.isatty():
        if operation=='show':
            print('Change models by running dev models interactively.')
        return
    import terminal_menu
    choice=None
    if terminal_menu.available():
        print('\nChange a model?')
        choice=terminal_menu.select([('1','Change the Builder'),('2','Change the Lead'),('','Keep them as they are')],
                                    default='',letters={'b':'1','l':'2','k':''},escape='')
    while choice is None:
        choice=input('Choose role (1 = Builder, 2 = Engineering Lead) [default: Keep current]: ').strip()
        if choice not in ('','1','2'):
            print('Invalid role; please choose again.')
            choice=None
    if not choice: return
    assigned_role, provider=assigned[int(choice)-1]
    key=f'{provider}_{assigned_role}'
    print(f'\n{provider.capitalize()} {assigned_role} model:')
    from model_menu import codex_catalog_details
    catalog=codex_catalog_details() if provider=='codex' else None
    try:
        selected,direct_effort=pick_role_model(provider,assigned_role,models.get(key,''),catalog=catalog,config=cfg)
        effort=direct_effort if direct_effort is not None else pick_effort(provider,assigned_role,selected,cfg.get('reasoning',{}).get(key,''),catalog=catalog)
    except ModelCatalogUnavailable as exc:
        print('Settings not saved: '+str(exc))
        return
    models[key]=selected
    cfg.setdefault('reasoning',{})[key]=effort
    if provider=='codex':
        ok,reason=verify_codex_model_effort(selected,effort,catalog=catalog,verified=cfg.get('codex_verified_pairs'))
        if not ok:
            print('Settings NOT saved: '+reason)
            return
    write_json(CFG_FILE,cfg)
    print('Settings saved. Codex choices have catalog metadata or direct-check evidence; account access can change.')


def _count(number: int, noun: str) -> str:
    return f'{number} {noun}' + ('' if number == 1 else 's')


def _names(values, total, limit=5):
    return ', '.join(values[:limit]) + (f' and {total-limit} more' if total > limit else '')


def acceptance_lines(rundir: Path, plan: dict) -> list[str]:
    """Describe the recorded checks of a task, or nothing when it has none."""
    import acceptance_audit
    import developer_exceptions
    if not plan:
        return []
    try:
        rows, summary = acceptance_audit.assess(rundir, plan)
    except (OSError, ValueError, TypeError, KeyError):
        return []
    waiting = developer_exceptions.outstanding(summary)
    accepted = summary.get('accepted_without', {})
    observed = summary.get('observed_gates', {})
    passed = [name for name, result in observed.items() if result == 'pass']
    if not (rows or waiting or accepted):
        return []
    lines = [f"**Checks:** {len(passed)} passed" + (f", {len(waiting)} open" if waiting else '')]
    totals = {}
    for row in rows:
        evidence = row.get('evidence') or {}
        counts = evidence.get('tests')
        if isinstance(counts, dict):
            counts = (counts.get('total', 0), counts.get('skipped', 0))
        elif type(counts) is int:
            counts = (counts, evidence.get('skipped', 0))
        project = (row.get('parameters') or {}).get('project') or evidence.get('project')
        totals[(row.get('gate'), project)] = counts
    for name in sorted(passed):
        base, _, project = developer_exceptions.identify(plan, name).partition(':')
        counts = totals.get((base, project))
        detail = ''
        if counts:
            detail = ', ' + _count(counts[0], 'test') + (f' ({counts[1]} skipped)' if counts[1] else '')
        lines.append(f'- {developer_exceptions.describe(plan, name)}: passed{detail}')
        comparison = summary.get('test_comparison', {}).get(name, {})
        known = comparison.get('already_failing', [])
        if known:
            lines.append('  - Already failing before this work: ' + _names(known, comparison['counts']['already_failing']))
        gone = comparison.get('stopped_running', [])
        if gone:
            lines.append('  - No longer run, with a recorded reason: ' + _names(gone, comparison['counts']['stopped_running']))
    for name, state in sorted(waiting.items()):
        lines.append(f'- {developer_exceptions.describe(plan, name)}: {state}')
        comparison = summary.get('test_comparison', {}).get(name, {})
        for key, label in (('new_failures', 'Failing since this work'), ('failing_tests', 'Failing'),
                           ('unexplained_tests', 'Passed before this work and no longer run')):
            if comparison.get(key):
                lines.append(f'  - {label}: ' + _names(comparison[key], comparison.get('counts', {}).get(key, len(comparison[key]))
                                                       if key != 'unexplained_tests' else comparison['unexplained_count']))
    for entry in accepted.values():
        lines.append(f"- {entry['label']}: {entry['state']}. You accepted the work without it")
    return lines


def review_lines(rundir: Path, stage: str) -> list[str]:
    import code_quality
    try:
        review = code_quality.report(rundir)
    except (OSError, ValueError, TypeError, KeyError):
        return []
    if review.get('open_findings'):
        return ["**Code review:** " + _count(len(review['open_findings']), 'open finding')]
    if review.get('status') == 'pass' and review.get('required_files'):
        return ["**Code review:** the Lead read " + _count(len(review['required_files']), 'changed file')]
    return ['**Code review:** not completed'] if stage in ('ready for human release review', 'awaiting acceptance') else []


def make_summary(rundir: Path) -> str:
    """Deterministic concise summary from AI structured results and actual gate evidence.

    No extra paid model invocation; do not present the AI's claims as test evidence.
    """
    def read(name: str) -> dict:
        path = rundir / name
        if not path.exists(): return {}
        try: return load_json(path)
        except SystemExit: return {}
    task, state = read('task.json'), read('state.json')
    build, verify_report, review_report = read('build.json'), read('verify.json'), read('review.json')
    stage = state.get('stage', 'unknown').replace('_', ' ')
    title = task.get('goal', rundir.name).strip()
    lines = [f'# {title}', f'**Status:** {stage}', '']
    if build.get('summary'):
        lines.append('**Implemented (agent-reported):** ' + ' '.join(build['summary'].split())[:320])
    selection = verify_report.get('selection', {})
    if selection.get('areas'):
        lines.append('**Verification coverage:** ' + ', '.join(selection['areas']))
    if selection.get('cross_component_checks'):
        lines.append('**Related sections:** ' + ', '.join(selection['cross_component_checks']))
    checks = verify_report.get('checks', [])
    evidence = acceptance_lines(rundir, read('verification-plan-lead.json'))
    if evidence:
        lines += evidence
    elif checks:
        passed = sum(c.get('result') == 'pass' for c in checks)
        lines.append(f'**Checks:** {passed}/{len(checks)} passed')
        failed = [c.get('name','unnamed') for c in checks if c.get('result') != 'pass']
        if failed: lines.append('**Failed/blocked:** ' + ', '.join(failed[:5]))
    elif stage == 'slice reviewed':
        lines.append('**Checks:** run once for the combined work, at the end of the plan')
    elif stage not in ('planning', 'implementing', 'queued for builder', 'lead implementing'):
        lines.append('**Checks:** none run yet')
    if review_report:
        lines.append('**Independent review:** ' + str(review_report.get('verdict','unknown')))
        problems = review_report.get('findings', [])
        if problems:
            lines.append('**Top findings:** ' + '; '.join(f"{f.get('severity','?')}: {f.get('issue','')}"[:160] for f in problems[:3]))
        gaps = review_report.get('coverage_gaps', [])
        if gaps: lines.append('**Coverage gaps:** ' + '; '.join(str(x)[:120] for x in gaps[:3]))
    else:
        lines += review_lines(rundir, stage)
    lines += __import__('design_review').summary_lines(ROOT, rundir, stage)
    settled = __import__('completion').summary_lines(ROOT, rundir)
    lines += settled
    risks = [] if settled else build.get('remaining_risks', [])
    if risks: lines.append('**Known risks:** ' + '; '.join(str(x)[:120] for x in risks[:3]))
    questions = state.get('questions', [])
    if questions: lines.append('**Needs your decision:** ' + '; '.join(str(q)[:120] for q in questions[:3]))
    if state.get('reason'): lines.append('**Blocker:** ' + str(state['reason'])[:250])
    lines.append('**Signoff:** human approval is still required for deployment or real money movement')
    return '\n'.join(lines) + '\n'


def print_summary(task_id: str | None = None):
    task_id = task_id or latest_task_id()
    if not task_id: fail('No completed run found')
    folder = run_dir(task_id)
    if not folder.exists(): fail('No such task')
    print(make_summary(folder))


def save_state(rundir: Path, stage: str, **attrs):
    data = {'stage': stage, 'updated_at': stamp(), **attrs}
    write_json(rundir / 'state.json', data)
    friendly = stage.replace('_', ' ').upper()
    print(f'\n  [{friendly}]  {rundir.name}', flush=True)
    if stage in ('needs_input', 'risk_approval_required', 'checks_failed', 'checks_passed_review_missing',
                 'ready_for_human_release_review', 'changes_requested', 'blocked', 'plan_ready'):
        print('  Final report will be printed by this command.', flush=True)


def doctor():
    print('Repository:', ROOT)
    for binary in ['git', 'codex', 'claude', 'python', 'java', 'flutter', 'adb', 'maestro', 'node', 'npm', 'npx', 'docker', 'k6']:
        print(f'  {binary:>8}: {shutil.which(binary) or "not installed"}')
    print('Build and review models:', load_config().get('models', {}))
    print('Tip: codex login / claude auth login use your signed-in plans when supported.')


def active_policy_context(cfg: dict) -> str:
    files = cfg.get('policy_files', DEFAULT_POLICIES)
    if not isinstance(files, list):
        fail('policy_files must be a list')
    result = []
    for file in files:
        path = (ROOT / str(file)).resolve()
        if not path.is_relative_to(ROOT.resolve()):
            fail('Policy file must be inside repository')
        if not path.is_file():
            fail(f'Enabled policy file is missing: {file}')
        result.append(str(path.relative_to(ROOT)))
    return ', '.join(result) or '(no optional policies; core security constraints still apply)'


def planning_prompt(task: dict) -> str:
    return (
      'You are a staff engineer performing a READ-ONLY planning gate. Do not modify files. '
      'Inspect the relevant code, dependencies and requirements already provided. '
      'Ask questions ONLY when a missing requirement materially affects architecture, money movement, security, '
      'regulatory scope, the user-facing result, or acceptance criteria. '
      'Do not invent assumptions about payment providers, ledger posting, compliance, test credentials or workflows. '
      'For minor details use established repository conventions. For substantial work, reason deeply about architecture: responsibilities, interface/data contracts, concurrency, security, reliability, observability, migration and integration effects; evaluate alternatives and justify significant decisions. Do not choose a design merely because it is the smallest patch. Avoid speculative layers not justified by the project. '
      + ENGINEERING_DESIGN_GUIDANCE +
      'Return schema-valid JSON. Set status needs_input when there are blocking questions. '
      f'Consult {project_state_name()}/local/PROJECT_CONTEXT.md if present. '
      'Flag money movement, PII, auth, schema changes, production access and external integrations. '
      'Project roots and real test gates are rediscovered automatically at each task, including later-added Java, Flutter and web repos; never require the user to rerun init just to register tests. '
      'Choose verification_areas for the smallest sufficient suite; include other affected sections whenever a changed contract, DB schema, identity flow, shared data, or client integration can change their observable behavior. '
      'Use backend, api, database, security, performance, mobile, web areas only where justified. '
      'Explain the selected areas and significant excluded areas in verification_rationale. '
      'Request specific extra real test gates using verification_checks when needed, e.g. mobile_e2e for a changed native purchase flow or api_integration for an API dependency. Never invent a check name that is not implemented. '
      'Prefer meaningful existing tests and a few high-value negative/boundary cases over repetitive generic tests. '
      'Do not include confidential data in your output. ' 
      'Read only ENABLED rules named below and applicable instructions already provided by the native provider. Optional instruction documents are not a blocker. Treat custom rules as human-provided requirements, '
      'not as proof of current applicable law. Do not assume legal applicability without an official source.\n'
      'ENABLED RULE FILES: ' + active_policy_context(load_config()) +
      '\n\nTASK:\n' + json.dumps(task, indent=2)
    )


BUILDER_REFERENCE_DOCUMENT_GUIDANCE = (
    'Treat existing developer-authored requirements, specifications, briefs and acceptance criteria '
    'as reference material; do not edit, delete, rename or replace authoritative reference documents '
    'unless the developer explicitly authorized that document change. Report discrepancies to the Lead '
    'and continue the authorized implementation wherever possible. Create or update implementation '
    'documentation normally when the task calls for it.'
)


FINISH_GUIDANCE = (
    'Finish the work instead of explaining what is missing. Before you report, go through everything you would list as a risk, limit or '
    'untested case: if you can fix, test or rerun it now, do that. Only list what you could not do, with what stopped you. '
    'Correct the cause, not the symptom, and do not copy a workaround because the project already has one. A comment, a document or a final message never replaces the work: no TODO, skipped test, switched-off rule or "known limits" section '
    'for something you can solve. Do not create Markdown files that the task does not name; what people need to run the project belongs in '
    'its existing README. The Lead receives every open point and returns those that you could have finished. '
)


def build_prompt(task: dict, plan: dict, *, repair: str = '') -> str:
    return (
      'You are the Builder: implement one requested scoped implementation slice. The Lead owns independent acceptance; add or update implementation tests and fixtures necessary to the authorized task, preserve independent acceptance intent, and report changes. '
      'Use native tools, skills, documentation research, connected MCP servers, local implementation commands and focused self-tests. '
      'The Engineering Lead owns independent review, acceptance and task outcome. '
      'Run appropriate self-tests and correct implementation defects before handoff. For Java, the optional offline-only builder_compile helper records compilation; normal native project dependency retrieval and public research are permitted. Preserve offline verification contracts and report missing prerequisites honestly. '
      'For a correction, keep the original task requirements and focus on the requested defect. Report actual test results, not unexecuted checks or final acceptance. Self-review the diff, API/fixture formats, dependency injection and integration contracts before returning. '
      'Respect applicable instructions already provided by the native provider and actual scoped project requirements. Optional instruction documents are not a blocker. Deliver production-quality, architecturally coherent '
      'implementation that preserves boundaries and contracts. Do not optimize for the fewest lines, files or fastest apparent delivery. Use focused tests as source files when requested. Model domain responsibilities, failure scenarios and integration effects; justify material abstractions and design tradeoffs. Document non-obvious WHY, invariants, business rules, transaction/concurrency, security and rounding decisions near difficult code. Do not comment obvious statements. Remove proven obsolete code in scope. Self-review readability and maintainability before handoff. '
      'This handoff authorizes local implementation only, not deployment, use of production credentials, production data access or destructive operations. A mention of such topics in specifications is not authorization to perform them. '
      'Preserve unrelated user edits and report any overlaps. '
      + BUILDER_REFERENCE_DOCUMENT_GUIDANCE + ' Follow the engineering and interface guidance in your Gaston Builder role instructions. '
      'Never stage, commit, stash, create branches, reset, clean, merge, or push unless '
      'the developer explicitly requested that exact Git operation. '
      'Do not ask the developer to commit or stash as a prerequisite. '
      'Report only actual changed files. ' + FINISH_GUIDANCE +
      'Complete the authorized implementation without asking whether to continue. Only return blocked and questions for an actual material unresolved requirement, risk or missing prerequisite that prevents safe progress. For a blocked result, state the exact failed operation, concrete error or missing prerequisite; do not return an unexplained no-op. If already satisfied, cite concrete source and test evidence. Make ordinary implementation decisions from the approved contract; do not guess consequential requirements. '
      'When the work is finished, end with JSON conforming to the provided schema.\n\nTASK:\n'
      + json.dumps(task,indent=2) + '\nPLAN:\n' + json.dumps(plan,indent=2) + __import__('ui_quality').design_brief(ROOT,task.get('write_scope',[])) + __import__('web_explorer').map_text(ROOT,task.get('write_scope',[]))
      + ('\nLEAD REQUESTED CORRECTION:\n' + repair if repair else '')
    )


def review_prompt(task: dict, rundir: Path, verify: dict) -> str:
    return (
      'You are a skeptical independent staff-level reviewer. NEVER edit files. '
      'Inspect labeled Git diffs or filesystem hash-change manifests with current source, tests and relevant project requirements. Filesystem evidence does not retain original source bytes; do not claim a historical diff was inspected.  For kind=policy or verification, also independently inspect the current runtime configuration and enabled custom policies; the shared workspace may not be a Git repository. '
      'Do NOT trust implementer summary. Validate each acceptance criterion and flag unsupported claims. Assess architectural coherence, responsibility boundaries, coupling, data ownership, integration contracts, migration/compatibility and failure modes, not just local correctness or cosmetic readability. Challenge shortcuts that create long-term debt and abstractions without demonstrated value; request concrete design fixes. '
      'Review business invariants (amounts/precision, currency, idempotency, ledger invariants, concurrency), '
      'authz, API contracts, data migrations, privacy, failure handling, maintenance and performance regressions. '
      'Assess only the enabled policies: ' + active_policy_context(load_config()) + '. Never claim legal certification. '
      f'Review {project_state_name()}/local/PROJECT_CONTEXT.md if present, the task changes.diff and changes_manifest.txt; '
      'the diff omits untracked file contents, so inspect them explicitly. '
      'Distinguish verified observations from checks requiring a running backend or device. '
      'An absent E2E device/test is a coverage gap, never a pass. '
      'Inspect verification_plan.json for scope and cross-component coverage; if changed API contracts, DB behavior, auth, or clients affect other sections, require meaningful tests for those sections too. '
      'Challenge unnecessary duplicate tests and gates that pass without checking behavior; demand actual curl/API responses and DB assertions when applicable. '
      'Provide precise file references, severity and actionable fixes. If any critical/high issue exists, '
      'verdict must be changes_requested. If unable to inspect evidence, verdict blocked. '
      + INDEPENDENT_ENGINEERING_GUIDANCE + PROJECT_INSTRUCTION_GUIDANCE + ' Return schema-valid JSON.\nTASK:\n' + json.dumps(task, indent=2) +
      '\nTEST RESULTS:\n' + json.dumps(verify, indent=2) +
      f'\nEVIDENCE FOLDER: {rundir.relative_to(ROOT)}\n'
    )


def check_cwd(step: dict) -> Path:
    directory = (ROOT / step.get('cwd', '.')).resolve()
    if not directory.is_relative_to(ROOT.resolve()):
        fail('Check cwd must remain within repository')
    return directory


def verification_plan(cfg: dict, task: dict) -> dict:
    """Select necessary gates from real changes and Lead-requested risk areas.

    An absent gate is a blocking coverage gap, never a fabricated pass.
    """
    cfg = refresh_workspace_checks(cfg)
    steps = list(cfg.get('checks', []))
    browser_step = playwright_tools.browser_gate(ROOT)
    if (browser_step and not cfg.get('project',{}).get('discovered_roots',{}).get('web')
            and not any(s.get('name') == 'web_e2e' for s in steps)):
        steps.append(browser_step)
    spec = LOCAL / 'api-checks.json'
    if spec.is_file() and not any(s.get('name') == 'api_integration' for s in steps):
        steps.append({'name':'api_integration', 'cwd':'.',
                      'command':[sys.executable,str(runtime_script('api_checks.py')), str(LOCAL/'api-checks.json')],
                      'timeout_seconds':180})
    active = []
    for step in steps:
        if not isinstance(step, dict) or not isinstance(step.get('name'), str) or not step['name']:
            fail('Every verification gate must have a nonempty name')
        if not isinstance(step.get('command'), list) or not step['command']:
            fail('Each check.command must be a non-empty argument array (no shell commands)')
        cwd = check_cwd(step)
        if step.get('when_path_exists') and not (cwd / step['when_path_exists']).exists():
            continue
        if step.get('risk') and task.get('risk', 'normal') not in step['risk']:
            continue
        active.append(step)
    try:
        changes = workspace_git.changed_paths(ROOT, cfg.get('project'))
        result = verification_planner.select_checks(
            task, active, changes, cfg.get('project',{}).get('discovered_roots',{}))
    except ValueError as exc:
        fail(str(exc))
    # A disabled check with the same name cannot be treated as available.
    return result


def load_verify_steps(cfg: dict, task: dict):
    result = verification_plan(cfg, task)
    if result['missing']:
        fail('Required evidence checks are missing: ' + ', '.join(result['missing']) +
             '. Builder must configure executable checks using real project tests.')
    if not result['checks']:
        fail('No relevant executable checks configured. Cannot claim validation.')
    return result['checks']


def verify(task: dict, rundir: Path, cfg: dict):
    plan = verification_plan(cfg, task)
    # Do not try to label a missing test as successful. Persist selection and
    # rationale so independent review can challenge it.
    public_plan = {key: value for key, value in plan.items() if key != 'checks'}
    public_plan['lead_rationale'] = task.get('verification_rationale', [])
    write_json(rundir / 'verification_plan.json', public_plan)
    results = []
    cache = {}
    for step in plan['checks']:
        name = step['name']
        cwd = check_cwd(step)
        argv = [str(x) for x in step['command']]
        if argv and argv[0]=='flutter':
            from platform_compat import resolve_flutter
            try:
                argv[0]=resolve_flutter(cwd,workspace=ROOT)
            except (OSError,ValueError) as exc:
                results.append({'name':name,'result':'blocked','reason':str(exc)})
                continue
        # Execute the same command in the same cwd only once per verification
        # pass, even when separate gates refer to it. Shared results are
        # explicitly labeled, not represented as two independent suites.
        fingerprint = (str(cwd), tuple(argv))
        if fingerprint in cache:
            previous = cache[fingerprint]
            results.append({'name': name, 'result': previous['result'],
                            'reused_from': previous['name'],
                            'evidence': previous.get('evidence'),
                            'note':'Same command reused; no independent coverage implied'})
            continue
        executable = argv[0]
        ready = (cwd / executable).is_file() if executable.startswith('./') else command_exists(executable)
        runner_ok, runner_reason = workspace_checks.runner_preflight(ROOT, step)
        if not ready:
            entry = {'name': name, 'result':'blocked', 'reason':f'Missing executable: {executable}'}
        elif not runner_ok:
            entry = {'name': name, 'result':'blocked', 'reason':runner_reason}
        elif step.get('managed_by') == workspace_checks.MANAGED and name.startswith('backend_verify'):
            import backend_runner
            # Use the same isolated cache in Builder and Lead. The Builder
            # sandbox may still prohibit downloads; the Lead can retry via
            # its independent, bounded verifier without modifying source.
            goal='verify' if argv[-1]=='verify' or argv[-1]=='check' else 'test'
            outcome=backend_runner.run(ROOT,cwd.relative_to(ROOT).as_posix(),goal=goal,
                                       timeout=int(step.get('timeout_seconds',1200)))
            evidence=rundir/'checks'/f'{name}.log'
            evidence.parent.mkdir(parents=True,exist_ok=True)
            details=outcome.get('evidence',{})
            evidence.write_text(details.get('stdout_tail','')+'\n'+details.get('stderr_tail',''),encoding='utf-8')
            entry={'name':name,'result':outcome['status'],
                   'exit_code':outcome.get('exit_code'),
                   'evidence':f'checks/{name}.log',
                   'reason':outcome.get('reason',''),
                   'cache_path':outcome.get('cache_path')}
        else:
            p = run_process(argv, rundir / 'checks' / f'{name}.log',
                            timeout=int(step.get('timeout_seconds',1200)),cwd=cwd)
            entry = {'name':name, 'result':'pass' if p.returncode == 0 else 'fail',
                     'exit_code':p.returncode, 'evidence':f'checks/{name}.log'}
        results.append(entry)
        cache[fingerprint] = entry
    for missing in plan['missing']:
        results.append({'name':missing, 'result':'blocked',
                        'reason':'Required evidence check not configured for affected area'})
    if not results:
        results.append({'name':'verification', 'result':'blocked',
                        'reason':'No relevant executable checks selected'})
    outcome = {'checks': results, 'all_passed':bool(results) and all(x['result']=='pass' for x in results),
               'selection': public_plan}
    write_json(rundir / 'verify.json', outcome)
    return outcome


def review(task: dict, rundir: Path, cfg: dict, provider: str, verify_out: dict):
    # Review changes across ALL application Git repositories in the workspace.
    try:
        diff, changes = workspace_git.review_evidence(ROOT, cfg.get('project'))
    except ValueError as exc:
        fail(str(exc))
    (rundir/'changes.diff').write_text(diff, encoding='utf-8')
    (rundir/'changes_manifest.txt').write_text(changes, encoding='utf-8')
    prompt = review_prompt(task, rundir, verify_out)
    path = rundir / 'review.json' 
    if provider == 'claude':
        return claude_structured(prompt, REVIEW_SCHEMA, path, cfg.get('models',{}).get('claude_reviewer',''), role='review')
    if provider == 'codex':
        # Independent *session*, but not independent model family when Codex built it.
        return codex_structured(prompt, REVIEW_SCHEMA, path, cfg.get('models',{}).get('codex_reviewer',''),
                                'read-only', role='review')
    fail('Review provider not available')


# --- Friendly developer interface (all actions remain local and opt-in). ---
def java_major_version() -> int | None:
    if not command_exists('java'): return None
    proc = subprocess.run(['java','-version'],capture_output=True,text=True,timeout=10,check=False)
    m = re.search(r'\bversion ["\']?(\d+)', proc.stderr + proc.stdout)
    if not m:
        m = re.search(r'\b(?:openjdk|java) (\d+)(?:[.\s]|$)', proc.stderr + proc.stdout)
    if not m:return None
    v = int(m.group(1))
    return (int(re.search(r'1\.(\d+)', proc.stderr + proc.stdout).group(1)) if v==1 and re.search(r'1\.(\d+)', proc.stderr + proc.stdout) else v)


def detected_maestro():
    from platform_compat import maestro_binary
    return maestro_binary()


def maestro_setup(*, install=False, yes=False, dry_run=False, check_only=False, language='en',
                  register_mcp=True, agents=None):
    """Explicitly approved official installer + idempotent MCP registration.

    Does not install the entire Android SDK or accept SDK licences automatically.
    Never runs a remote script in dry-run or check-only modes.
    """
    def msg(en: str, fr: str) -> str:
        return fr if language == 'fr' else en
    from terminal_ui import section, result
    section(msg('Maestro mobile testing', 'Tests mobiles Maestro'))
    print(msg('  OS:', '  Système :'), platform.system())
    major = java_major_version()
    if major is None or major < 17:
        print(msg('  Java 17+: missing or incompatible',
                  '  Java 17+ : absent ou incompatible'))
    current = detected_maestro()
    print('  Maestro:', current or msg('(not installed)', '(non installé)'))
    if not current and (install or dry_run):
        if platform.system().lower() not in ('linux','darwin'):
            print(msg('  Windows: use the official GitHub ZIP installer, then rerun this command.',
                      '  Windows : utilisez le ZIP officiel sur GitHub puis relancez la commande.'))
            return False
        if major is None or major < 17:
            print(msg('  Install/configure Java 17+ first, then rerun this command.',
                      '  Installez/configurez Java 17+ avant de relancer cette commande.'))
            return False
        url = 'https://get.maestro.mobile.dev'
        print(msg('  Proposed official installer:', '  Installateur officiel proposé :'), url)
        if dry_run:
            print(msg('  DRY RUN: would download the official installer and ask before executing it.',
                      '  SIMULATION : téléchargerait l’installateur officiel et demanderait l’autorisation.'))
            return True
        if not yes and (not sys.stdin.isatty() or ask(msg('Download and execute Maestro official installer? (yes/no)',
                                                          'Télécharger et lancer l’installateur officiel Maestro ? (oui/non)'),
                                                      msg('no','non')).lower() not in ('yes','y','oui','o')):
            print(msg('  Installer not approved; no download or execution performed.',
                      '  Installation non autorisée ; aucun téléchargement ni exécution.'))
            return False
        with tempfile.TemporaryDirectory(prefix='agentic-maestro-') as tmp:
            installer=Path(tmp)/'install-maestro.sh'
            print(msg('  Downloading installer to a temporary file (no shell piping).',
                      '  Téléchargement de l’installateur vers un fichier temporaire sécurisé.'))
            from setup_wizard import visible_run
            got=visible_run(['curl','--fail','--location','--silent','--show-error',url,'--output',str(installer)],label='Download Maestro installer',timeout=90,capture_output=True)
            if got.returncode or not installer.is_file() or installer.stat().st_size<100:
                print(msg('  Installer download failed or incomplete. See official Maestro docs.',
                          '  Téléchargement incomplet/échoué. Consultez la documentation officielle.'))
                return False
            print(msg('  Executing downloaded official Maestro installer.',
                      '  Exécution de l’installateur officiel Maestro téléchargé.'))
            installed=visible_run(['bash',str(installer)], label='Install Maestro',
                                  timeout=3600, inactivity_timeout=240)
            if installed.returncode:
                print(msg('  Maestro installation incomplete. Check your connection and rerun dev init.',
                          '  Installation de Maestro incomplète. Vérifiez la connexion et relancez dev init.'))
                return False
        current=detected_maestro()
        if not current:
            print(msg('  Install completed but maestro executable was not found. Check ~/.maestro/bin on PATH.',
                      '  Installation terminée mais binaire Maestro introuvable. Vérifiez ~/.maestro/bin dans PATH.'))
            return False
    if not current:
        print(msg('  Not installed. Run dev init (asks before downloading).',
                  '  Non installé. Lancez dev init (autorisation demandée avant téléchargement).'))
        return False
    if dry_run:
        print(msg('  DRY RUN: would inspect the Lead-only MCP registration, then add it if missing.',
                  '  SIMULATION : vérifierait l’intégration MCP du pilote et l’ajouterait si absente.'))
        return True
    ready=subprocess.run([current,'--help'],capture_output=True,text=True,timeout=20,check=False)
    if ready.returncode != 0:
        print(msg('  Installed Maestro failed its CLI smoke test.',
                  '  Le test de démarrage du CLI Maestro a échoué.'))
        return False
    result('Maestro CLI', 'OK', indent=4)
    if check_only:
        if command_exists('adb'):
            devices=subprocess.run(['adb','devices'],capture_output=True,text=True,timeout=20,check=False)
            count=sum(1 for x in devices.stdout.splitlines()[1:] if '\tdevice' in x)
            print(msg(f'  Android connected devices: {count}', f'  Appareils Android connectés : {count}'))
        else:
            print(msg('  adb not found; mobile E2E needs Android SDK/device (or macOS iOS simulator).',
                      '  adb absent ; les tests mobiles nécessitent un appareil/SDK Android (ou simulateur iOS).'))
        return True
    if not register_mcp:
        return True
    if agents is None:
        from setup_wizard import lead_mcp_agents
        agents = lead_mcp_agents(load_config().get('preferences', {}))
    if not agents:
        print(msg('  No role-scoped MCP registration needed; Maestro CLI remains available for testing.',
                  '  Aucun MCP de rôle à enregistrer ; Maestro CLI reste disponible pour les tests.'))
    for agent in agents:
        if agent != 'claude':
            print(msg('  Skipping Codex Maestro MCP: registration would be user-wide, not Lead-only.',
                      '  MCP Maestro Codex ignoré : la portée serait globale, pas limitée au pilote.'))
            continue
        if not command_exists(agent):
            print(msg(f'  {agent}: not installed, skipping MCP configuration',
                      f'  {agent} : absent, configuration MCP reportée'))
            continue
        try:
            found=subprocess.run([agent,'mcp','get','maestro'],cwd=ROOT,capture_output=True,text=True,timeout=25,check=False)
        except subprocess.TimeoutExpired:
            print(msg(f'  {agent}: MCP inspection timed out; skipping',
                      f'  {agent} : délai de vérification MCP dépassé, étape ignorée'))
            continue
        if found.returncode == 0:
            print(msg(f'  {agent}: Maestro MCP already configured; leaving existing entry unchanged',
                      f'  {agent} : Maestro MCP déjà configuré, aucune modification'))
            continue
        command = ['claude','mcp','add','--scope','local','maestro','--',current,'mcp']
        print(msg('  Registering Maestro MCP for Claude Engineering Lead (workspace-local)',
                  '  Enregistrement MCP Maestro pour le pilote Claude (projet local)'))
        if not yes and (not sys.stdin.isatty() or ask(msg('Approve this configuration change? (yes/no)',
                                                        'Autoriser cette modification ? (oui/non)'),
                                                    msg('no','non')).lower() not in ('y','yes','o','oui')):
            print(msg('  Skipped by developer', '  Ignoré par le développeur'))
            continue
        from setup_wizard import visible_run
        result=visible_run(command,label=f'Register {agent} Maestro MCP',timeout=40,cwd=ROOT)
        print(f'  {agent}: '+(msg('registered','enregistré') if result.returncode == 0 else msg('registration failed','échec de l’enregistrement')))
    # No device is started during setup; the Lead handles devices for real tests.
    return True


def ask(label: str, default: str) -> str:
    """Safe yes/no prompt with an explicit, readable default."""
    default = default.lower()
    if default not in ('yes', 'no', 'oui', 'non'):
        raise ValueError('Approval default must be yes or no')
    default_choice = 'yes' if default in ('yes', 'oui') else 'no'
    french = '(oui/non)' in label
    clean_label = label.replace(' (yes/no)', '').replace(' (oui/non)', '').strip()
    import terminal_menu
    if terminal_menu.available():
        return 'yes' if terminal_menu.confirm(clean_label, default_choice == 'yes', lang='fr' if french else 'en', indent=2) else 'no'
    allowed = ('oui/non', 'Oui' if default_choice=='yes' else 'Non') if french else ('yes/no', 'Yes' if default_choice=='yes' else 'No')
    while True:
        suffix = f'[défaut : {allowed[1]}]' if french else f'[default: {allowed[1]}]'
        response = input(f'  {clean_label} ({allowed[0]}) {suffix}: ').strip().lower()
        if not response:
            return default_choice
        if response in ('yes', 'y', 'oui', 'o'):
            return 'yes'
        if response in ('no', 'n', 'non'):
            return 'no'
        print('  Répondez oui/non, ou appuyez sur Entrée pour la valeur par défaut.' if french else
              '  Please answer yes/no, or press Enter for the stated default.')


def detect_project() -> dict:
    folders = ['.', 'backend', 'server', 'api', 'services/backend', 'mobile', 'app', 'frontend', 'flutter']
    java = next((f for f in folders if (ROOT/f/'pom.xml').exists() or (ROOT/f/'build.gradle').exists()
                 or (ROOT/f/'build.gradle.kts').exists()), None)
    flutter = next((f for f in folders if (ROOT/f/'pubspec.yaml').exists()), None)
    return {'java': java, 'flutter': flutter}


def setup_project(non_interactive: bool = False, yes: bool = False, language: str | None = None):
    """Repeatable guided setup. --yes never authorizes downloads or system changes."""
    from setup_flow import run_setup
    current = load_config() if CFG_FILE.exists() else {
      'models': {'codex_builder':'', 'codex_reviewer':'',
                 'claude_builder':'','claude_reviewer':''},
      'preferences': {'builder':'codex','reviewer':'claude', 'mobile_e2e':'maestro'},
      'policy_files':DEFAULT_POLICIES.copy(), 'checks':[]}
    import project_tools
    project_tools.wait(ROOT, language or current.get('preferences', {}).get('setup_language') or 'en')
    with SESSIONS.lead_gate():
        import project_move
        project_move.reconcile(ROOT, interactive=not non_interactive,
                               lang=language or current.get('preferences', {}).get('setup_language') or 'en')
        settle_open_chats()
        SESSIONS.assert_idle_for_setup()
        return run_setup(ROOT,current, interactive=not non_interactive,
                         maestro_setup=maestro_setup, playwright_setup=playwright_tools.configure,
                         config_file=CFG_FILE, local=LOCAL, language=language)


def finish_interrupted_setup():
    """Recheck a setup that was completed before and whose later run was interrupted.

    Starting dev init again marks the setup as unfinished until its last step.
    Every check of the wizard runs again with the saved choices, without
    questions or installations. A first setup still needs its answers.
    """
    from setup_flow import run_setup
    from platform_compat import file_lock

    def interrupted():
        try:
            status, progress, current = (json.loads(path.read_text(encoding='utf-8')) for path in (
                LOCAL/'setup-status.json', LOCAL/'setup-progress.json', CFG_FILE))
            return (status.get('ready') is False and status.get('state') == 'in_progress'
                    and status.get('project') == str(ROOT) and progress.get('workspace') == str(ROOT)
                    and progress.get('serena_required') is False
                    and current['preferences'].get('models_configured') is True)
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            return False

    if not interrupted():
        return
    settle_open_chats()
    try:
        # The wizard holds this lock while it runs, possibly in another terminal.
        with file_lock(SESSIONS.local/'session-guards'/'workspace-lead.lock', nonblocking=True):
            pass
    except BlockingIOError:
        fail('dev init is still running in another terminal. Finish it there, then run dev.')
    with SESSIONS.lead_gate():
        if not interrupted():
            return
        SESSIONS.assert_idle_for_setup()
        print('The last dev init was interrupted. Checking the saved setup; this can take a minute...', flush=True)
        saved = load_config()
        files = {path: path.read_bytes() for path in (CFG_FILE, LOCAL/'setup-progress.json', LOCAL/'setup-status.json')}
        with contextlib.redirect_stdout(io.StringIO()):
            run_setup(ROOT, load_config(), interactive=False, resuming=True, maestro_setup=maestro_setup,
                      playwright_setup=playwright_tools.configure,
                      config_file=CFG_FILE, local=LOCAL)
        report = json.loads((LOCAL/'setup-status.json').read_text(encoding='utf-8'))
        if report.get('ready') is not True:
            # Keep the interrupted state, so that dev can check again once this is fixed.
            for path, content in files.items():
                path.write_bytes(content)
            fail('Setup is incomplete. Still open: ' + '; '.join(report.get('blockers') or ['see dev init'])
                 + '. Fix this and run dev again, or run dev init.')
        removed = workspace_checks.removed_copy_checks(ROOT, saved, load_config())
        if removed: print(workspace_checks.removal_notice(removed), flush=True)
    print('Setup complete. Your saved choices are unchanged.', flush=True)
    if report.get('unfinished'):
        print(f'Not installed yet: {", ".join(report["unfinished"])}. Checks that need them stay blocked. '
              'Run dev init to install them.', flush=True)


def latest_task_id() -> str | None:
    if not RUNS.exists(): return None
    paths = [p for p in RUNS.iterdir() if p.is_dir() and (p/'state.json').exists()]
    return max(paths, key=lambda x: (x/'state.json').stat().st_mtime).name if paths else None


def new_task(goal: str, *, risk: str = 'normal', accept: list[str] | None = None) -> str:
    if not goal.strip(): fail('Provide a feature or bug description')
    slug = re.sub(r'[^a-z0-9]+', '-', goal.lower()).strip('-')[:36].rstrip('-') or 'task'
    digest = hashlib.sha1(goal.encode('utf-8')).hexdigest()[:5]
    task_id = f'{slug}-{int(time.time())}-{digest}'
    if (RUNS/task_id).exists():task_id += '-'+uuid.uuid4().hex[:6]
    # Generated tasks live in ignored run records, not in the source tree.
    task = {'id':task_id, 'created_at':time.time(), 'goal':goal, 'risk':risk,
            'acceptance_criteria':accept or [
                'Demonstrate the requested behavior against the configured running test environment.',
                'Verify relevant failures, access controls and persisted state when applicable.'
            ],
            'constraints':['No production environment, live funds, real customer data or irreversible operations.'],
            'scope':[], 'code_review_policy':38, 'design_review_policy':__import__('design_review').POLICY}
    write_json(run_dir(task_id)/'task.json', task)
    print(f'  Feature: {goal}\n  Task: {task_id}')
    return task_id


def print_status(task_id: str | None = None):
    task_id = task_id or latest_task_id()
    if not task_id:
        print('No runs yet. Start with dev.'); return
    rundir = run_dir(task_id)
    st = rundir/'state.json'
    if not st.exists(): print(f'No run recorded for {task_id}'); return
    data = load_json(st)
    print(f'\n  TASK    {task_id}\n  STATUS  {data.get("stage", "unknown").replace("_", " ").upper()}')
    print(f'  UPDATED {data.get("updated_at", "unknown")}')
    if data.get('questions'):
        print('  NEEDS YOUR INPUT:')
        for q in data['questions']: print('    -', q)
    if data.get('reason'): print('  REASON ', data['reason'])
    checks = rundir/'verify.json'
    if checks.exists():
        for check in load_json(checks).get('checks', []):
            print('  CHECK  ', check['name'], check['result'].upper())
    rev = rundir/'review.json'
    if rev.exists():
        report = load_json(rev)
        print('  REVIEW ', report.get('verdict','unknown').upper())
        for finding in report.get('findings', []):
            print('    -', finding.get('severity'), finding.get('issue'))
    print('  FILES  ', rundir.relative_to(ROOT))


def print_logs(task_id: str | None = None):
    task_id = task_id or latest_task_id()
    if not task_id: fail('No run yet')
    folder = run_dir(task_id)
    if not folder.exists(): fail('Unknown run')
    for path in sorted(folder.rglob('*.log')):
        print(f'  {path.relative_to(ROOT)} ({path.stat().st_size} bytes)')
    print('  Logs are local and may contain confidential data; inspect them in your editor.')


def manage_rules(operation: str, target: str | None = None, *, replace: bool = False):
    cfg = load_config()
    enabled = cfg.get('policy_files', DEFAULT_POLICIES.copy())
    if operation == 'list':
        print('POLICIES (enabled = consulted by both agents)')
        for path in sorted((STATE/'policies').rglob('*.md')):
            rel = path.relative_to(ROOT).as_posix()
            print('  [x]' if rel in enabled else '  [ ]', rel)
        return
    if not target: fail('Specify a policy file or name')
    if operation == 'add':
        source = Path(target).expanduser().resolve()
        if not source.is_file() or source.suffix.lower() not in ('.md','.txt'):
            fail('Policy must be a readable Markdown or text file')
        dest = STATE / 'policies/custom' / (source.stem + '.md')
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists() and not replace: fail(f'Already exists: {dest}; pass --replace to overwrite')
        dest.write_text(source.read_text(encoding='utf-8'), encoding='utf-8')
        rel = dest.relative_to(ROOT).as_posix()
        if rel not in enabled: enabled.append(rel)
        print('  Added and enabled:', rel)
    else:
        try:
            rel = next(p.relative_to(ROOT).as_posix() for p in (STATE/'policies').rglob('*.md')
                       if p.stem == target or p.relative_to(ROOT).as_posix() == target)
        except StopIteration: fail(f'No such policy: {target}')
        if operation == 'enable':
            if rel not in enabled: enabled.append(rel)
        elif operation == 'disable':
            if rel in enabled: enabled.remove(rel)
        else: fail('Unrecognized policy operation')
        print('  Policy', operation + 'd:', rel)
    cfg['policy_files'] = enabled
    write_json(CFG_FILE, cfg)


def ensure_local_context():
    """Deterministic project memory snapshot, no additional model call.

    Source docs/LESSONS.md remains human-editable and version controlled. Task logs
    and structured evidence-derived local learning stay private.
    """
    LOCAL.mkdir(parents=True, exist_ok=True)
    lessons = ROOT / 'docs' / 'LESSONS.md'
    import project_continuity as continuity
    lines = ['# Agent engineering context (generated; local)', '',
             PROJECT_INSTRUCTION_GUIDANCE,
             'Consult enabled policy files and docs/LESSONS.md if present.',
             'This is an index, not a substitute for inspecting the latest repository state.', '',
             '## Developer-approved project context', continuity.startup_context(ROOT), '']
    if lessons.exists():
        entries = lessons.read_text(encoding='utf-8')
        lines += ['## Developer-approved lessons', entries[-9000:], '']
    if RUNS.exists():
        folders = sorted([x for x in RUNS.iterdir() if (x/'state.json').exists()],
                         key=lambda x: (x/'state.json').stat().st_mtime, reverse=True)[:5]
        for folder in folders:
            lines += [f'## Recent task: {folder.name}', make_summary(folder)[:1800], '']
    try:
        import learning_engine
        learning_engine.collect(ROOT,limit=40)
        lines += [learning_engine.context(ROOT), '']
        import runtime_recovery
        pending = [x for x in runtime_recovery.incidents(ROOT) if x.get('status') != 'candidate_applied']
        if pending:
            lines += ['## Outstanding toolkit repair incidents', json.dumps([{'incident_id': x['incident_id'], 'operation': x['operation'], 'status': x['status']} for x in pending]), '']
    except (OSError,ValueError,TypeError,KeyError) as exc:
        lines += ['Local learning unavailable: '+type(exc).__name__, '']
    import token_intelligence as ti
    checkpoint=ti._checkpoint_read_path(ROOT)
    if checkpoint is not None and checkpoint.is_file():
        lines += ['## Durable Lead checkpoint', 'See '+str(checkpoint.relative_to(ROOT))+' for exact decisions, next steps and referenced task/plan IDs. Reconcile with current source and records.', '']
    result = LOCAL / 'PROJECT_CONTEXT.md'
    result.write_text('\n'.join(lines)[:18000] + '\n', encoding='utf-8')
    return result


def context_command(operation: str, message: str | None = None):
    if operation in ('refresh', 'show'):
        path = ensure_local_context() if operation == 'refresh' else LOCAL/'PROJECT_CONTEXT.md'
        if not path.exists(): path = ensure_local_context()
        if operation == 'refresh': print('Context refreshed:', path.relative_to(ROOT))
        else: print(path.read_text(encoding='utf-8'))
        return
    if operation == 'note':
        if not message or not message.strip(): fail('Tell the Engineering Lead the lesson to preserve')
        path = ROOT/'docs'/'LESSONS.md'
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('a', encoding='utf-8') as file:
            file.write(f'\n- {stamp()[:10]} — {message.strip()}\n')
        ensure_local_context()
        print('Added developer-approved note to docs/LESSONS.md (review before committing).')
        return
    fail('Unsupported context command')


def show_native_process_diagnostics():
    for service in SESSIONS.unmanaged_native(include_services=True):
        if service.get('kind'):
            print(f"  SERVICE: {service['kind']} PID {service['pid']} (background infrastructure; remote thread activity not verified).")
    try:
        chats = SESSIONS.open_chats()
    except RuntimeError as exc:
        print('  WARNING: saved conversations are unreadable: '+str(exc))
        return
    for chat in chats:
        if chat['relation'] == 'other':
            print(f"  {PROGRAMS[chat['provider']]} PID {chat['pid']}: separate conversation in this folder; it does not stop Gaston from opening.")
        else:
            print('  WARNING: '+describe_conflicts([chat]))


def settle_open_chats():
    """Open next to unrelated sessions; ask only about one that cannot be identified."""
    chats = SESSIONS.open_chats()
    separate = [f"{PROGRAMS[row['provider']]} session (PID {row['pid']})" for row in chats if row['relation'] == 'other']
    if len(separate) == 1:
        print(f'Another {separate[0]} is open in this folder. Gaston keeps its own conversation, but both can edit the same files.',flush=True)
    elif separate:
        print('Other sessions are open in this folder: '+', '.join(separate)+'. Gaston keeps its own conversation, but all of them can edit the same files.',flush=True)
    for row in SESSIONS.conflicting_chats():
        if row['relation'] == 'same' or not sys.stdin.isatty():
            fail(describe_conflicts([row]))
        from setup_wizard import yesno
        if not yesno(f"{PROGRAMS[row['provider']]} (PID {row['pid']}) is open in this folder and does not say which conversation it runs. "
                     'Is it a separate session of yours, not a Gaston one?'):
            fail('Gaston did not open, and did not stop anything. Close that session, then run dev again.')
        SESSIONS.accept_chat(row)


def show_incomplete_session_diagnostics(reason):
    # This path deliberately avoids load_config(), session reconciliation,
    # provider commands, database probes and any session enrollment.
    print('GASTON AGENTIC')
    print('Workspace:', ROOT)
    print(str(reason))
    print('Setup diagnostics (read-only)')
    status = LOCAL/'setup-status.json'
    try:
        if not status.is_symlink() and status.is_file():
            report = json.loads(status.read_text(encoding='utf-8'))
            if isinstance(report,dict) and report.get('project')==str(ROOT):
                for blocker in report.get('blockers',[]) if isinstance(report.get('blockers'),list) else ():
                    if isinstance(blocker,str):
                        print('  Blocker:',blocker)
    except (OSError,ValueError):
        print('  Setup status is unreadable; preserved.')
    from session_store import ROLES
    for provider in ('codex','claude'):
        for role in ROLES:
            if (SESSIONS.locks/f'{provider}-{role}').exists() or SESSIONS.marker(provider,role).exists():
                print(f'  Ownership record: {provider}/{role} (preserved; not reconciled)')
    show_native_process_diagnostics()
    print('Close active external chats normally, then run dev init. No process was terminated.')


def show_sessions():
    try:
        require_setup_complete()
    except SystemExit as exc:
        show_incomplete_session_diagnostics(exc)
        return
    prefs = load_config().get('preferences', {})
    print('GASTON AGENTIC')
    print('Workspace:', ROOT)
    print('')
    hooks_ok = native_hooks_installed(ROOT)
    print('Sessions')
    from session_store import ROLES
    for role in ROLES:
        provider = prefs.get('reviewer', 'claude') if role=='reviewer' else prefs.get('builder', 'codex')
        if provider not in ('codex','claude'):
            continue
        entry = SESSIONS.get(provider,role)
        label = f'  {("Lead" if role=="reviewer" else role.capitalize().replace("-"," ")):<9} {provider.capitalize():<7}'
        if not entry:
            if role not in ('builder','reviewer'):
                continue  # Exists only once several Builders have worked together.
            print(label+' Not created — open dev' if role=='reviewer' else label+' Not created — created on first delegation')
            continue
        locked = (SESSIONS.locks/f'{provider}-{role}').exists()
        active = session_active(provider,role)
        state = 'active' if active else 'busy' if locked else entry.get('status', 'ready')
        print(label + f' {state} | {entry["id"]}')
        print(' '*19 + ('Registered' if hooks_ok else 'Hooks not configured') + ' | '+
              f'Last used: {entry.get("last_used_at","unknown")}')
        if provider=='codex' and role=='reviewer':
            print(' '*19+'Requested interactive policy: '+str(prefs.get('codex_lead_approval','not selected'))+
                  ' | Last recorded native turn: '+codex_last_turn_policy(ROOT,entry['id']))
            print(' '*19+'Requested routine Gaston approvals: '+str(prefs.get('codex_routine_tools','not selected'))+' (native execution not verified)')
            print(' '*19+'Requested browser approvals: '+str(prefs.get('codex_browser_tools','not selected'))+' (native execution not verified)')
            print(' '*19+'Requested Lead tool profile: '+str(prefs.get('codex_lead_tool_profile','not selected'))+' (native execution not verified)')
    print('')
    show_native_process_diagnostics()
    for provider in ('claude','codex'):
        if provider != prefs.get('reviewer') and SESSIONS.active(provider,'reviewer'):
            print(f'  WARNING: inactive-provider Lead {provider} still owns a session or its ownership is uncertain.')
    engine=prefs.get('database_engine','postgresql')
    if engine=='none':
        print('  Database environment: none')
    elif engine in ('postgresql','mysql'):
        if engine=='mysql':
            import development_mysql as selected_db
            label='MySQL'
        else:
            import development_db as selected_db
            label='PostgreSQL'
        database=selected_db.probe(ROOT)
        print('  Database environment: '+label)
        if database.get('status')=='ready':
            print(f"  Persistent {label}: {database['host']}:{database['port']} / {database['database']} (user {database['development_user']}); credentials in {database['credentials_file']}")
        elif database.get('status')!='not_configured':
            print('  Persistent '+label+':',database.get('reason',database['status']))
    else:
        print('  Database environment: invalid; rerun dev init')
    print('Native hooks:', 'configured (activation not verified)' if hooks_ok else 'not configured')
    if hooks_ok and 'codex' in (prefs.get('builder'),prefs.get('reviewer')):
        from native_hooks import codex_trust_status
        state=codex_trust_status(ROOT)
        print('  Codex trust:', ('recorded, runtime not verified' if state['status']=='trust_recorded'
                                else 'pending/unknown — revisit dev init'))
    for folder in ('queue','processed','blocked'):
        print(f'  Feedback {folder}:', len(list((HOOK_LOCAL/folder).glob('*.json'))))
    task_id = latest_task_id()
    print('')
    print('Recent results')
    if task_id:
        rd = run_dir(task_id)
        state_file = rd/'state.json'
        state = load_json(state_file) if state_file.exists() else {}
        print(f'  {task_id}: {state.get("stage", "unknown").replace("_", " ")}')
        if (rd/'task.json').is_file():
            for line in make_summary(rd).splitlines():
                if line.startswith(('**Implemented', '**Checks:', '**Requirements:', '**Not settled yet:', '**Left open:', '- ', '  - ', '**Failed/', '**Code review:', '**Independent review:', '**Top findings:', '**Needs your decision:', '**Blocker:')):
                    print('  '+line.replace('**','')[:230])
        logs = sorted(rd.glob('*.log'))
        if logs:
            print('  Logs: '+', '.join(str(f.relative_to(ROOT)) for f in logs[-3:]))
    else:
        print('  No recorded automated runs')
    worker_log = HOOK_LOCAL/'worker.log'
    if worker_log.is_file():
        print('  Feedback log:',worker_log.relative_to(ROOT))

def sessions_command(operation: str, agent: str | None, session_id: str | None, yes: bool, role: str | None = None):
    if operation == 'show': show_sessions(); return
    if agent not in ('codex','claude'): fail('Choose codex or claude')
    if operation == 'unlock':
        print(SESSIONS.unlock_stale(agent,role)); return
    with SESSIONS.locked(agent,role):
        if operation == 'bind':
            if not session_id or not valid_session_id(session_id): fail('Provide an existing UUID session ID')
            SESSIONS.bind(agent,session_id,role=role)
            print(f'Bound {agent}/{role or "default"} session {session_id}')
        elif operation == 'rotate':
            if not yes: fail('Rotation requires --yes')
            ensure_local_context()
            old=SESSIONS.rotate(agent,role)
            print(f'Rotated {agent}/{role or "default"} (old ID: {old["id"] if old else "none"})')
        else: fail('Unsupported session operation')


def repository_fingerprint():
    """Hash code changes across tracked application repositories in a workspace."""
    return workspace_git.fingerprint(ROOT, load_config().get('project'))


def remember_verified_tree(task_id):
    digest=repository_fingerprint()
    if digest:
        write_json(LOCAL/'last-run-tree.json',{'digest':digest,'task_id':task_id,'saved_at':stamp()})


def matches_previous_tree():
    path=LOCAL/'last-run-tree.json'
    if not path.exists():return False
    try: known=load_json(path)
    except SystemExit:return False
    current=repository_fingerprint()
    return bool(current and known.get('digest')==current)


def issue_fingerprint(issue):
    # Excludes timestamps, paths and model-generated narrative recommendations.
    fields=['kind','title','observed','expected','description']
    cleaned='|'.join(' '.join(str(issue.get(k,'')).lower().split()) for k in fields)
    return hashlib.sha256(cleaned.encode()).hexdigest()


def issue_risk(issue):
    content=' '.join(str(issue.get(k,'')) for k in ('title','description','observed','expected')).lower()
    financial = ('payment','transfer','ledger','balance','debit','credit','withdraw',
                 'deposit','transaction','idempotenc','authorization','credential',
                 'kyc','settlement','payout','money','reconciliation','financial')
    if issue.get('severity') in ('critical','high') or any(x in content for x in financial):
        return 'high'
    return 'normal'


def perform_auto_fix(handoff, stub):
    """Route reviewer-approved bugs, policy updates, and verification setup to Codex.

    The reviewer remains read-only; policies are not assumed to be binding law.
    All paths use the existing checked builder/test/independent-review pipeline.
    """
    prefs=load_config().get('preferences',{})
    builder, reviewer = prefs.get('builder'), prefs.get('reviewer')
    if builder not in ('codex','claude') or reviewer not in ('codex','claude'):
        fail('Automatic repair requires registered builder and reviewer sessions.')
    issue=handoff['issue']
    kind=issue.get('kind','bug')
    if kind=='feature':
        goal='Implement requested feature: '+(issue.get('title') or 'new feature')[:200]
        criteria=[issue.get('expected') or 'Implement the developer-requested observable behavior.',
                  'Verify acceptance criteria and actual API/UI/database effects where applicable.',
                  'Test relevant failure and authorization cases; preserve existing behavior.',
                  'Report any missing verification evidence rather than claiming success.']
        risk=issue_risk(issue)
    elif kind=='policy':
        goal='Configure developer-provided rules: '+(issue.get('title') or 'policy update')[:180]
        criteria=[
          'Preserve the actual developer-supplied text, jurisdiction, source and applicability; never invent missing provisions.',
          'Store rules in versioned .agentic/policies/custom/ files and enable them in .agentic/config.json policy_files; do not silently overwrite existing rules.',
          'Separate developer policy from legal claims; flag unclear authority, conflicting requirements, and effective dates for developer decision.',
          'Update appropriate verification gates/tests only when evidence supports them; never claim a legal certification.',
          'Have Claude independently inspect the saved policy contents, enabled configuration and any resulting code or test changes.',
        ]
        risk='normal'  # Adding rules is not permission to alter production payments or compliance obligations.
    elif kind=='verification':
        goal='Configure project verification: '+(issue.get('title') or 'tests')[:180]
        criteria=[
          'Inspect the real project, implement appropriate executable PostgreSQL/Testcontainers or other integration/E2E tests as applicable.',
          'Register only existing commands that actually run the tests; never invent test results or skip missing gates.',
          'Ensure failure cases and financial/business invariants are checked; preserve existing settings and tests.',
        ]
        risk=issue_risk(issue)
    else:
        goal='Fix reviewer-reported bug: '+(issue.get('title') or 'untitled bug')[:200]
        criteria=[issue.get('expected') or 'Resolve the observed bug without changing intended behavior.',
                  'Reproduce the reported failure using the provided evidence where possible.',
                  'Add a regression test and run the configured project verification gates.',
                  'Preserve existing financial, privacy and security invariants.']
        risk=issue_risk(issue)
    criteria.extend(['Developer request: '+str(issue.get('description','')),
                     'Relevant source/evidence: '+('; '.join(issue.get('evidence',[])))])
    task_id=new_task(goal,risk=risk,accept=criteria)
    taskfile=run_dir(task_id)/'task.json'
    task=load_json(taskfile)
    task['kind']=kind
    task['feedback_source']=(stub.with_suffix('.json')).relative_to(ROOT).as_posix()
    if kind=='bug':
        task['acceptance_criteria'].extend([
            'Observed: '+str(issue.get('observed','')),
            'Reproduction: '+('; '.join(issue.get('reproduction',[]))),
        ])
    write_json(taskfile,task)
    handoff['fix_task_id']=task_id
    handoff['status']='fixing'
    write_json(stub.with_suffix('.json'),handoff)
    print(f'  {builder} implementation → tests → independent {reviewer} session review',flush=True)
    cmd=[sys.executable,str(runtime_script('pipeline_worker.py')),
         task_id,builder,reviewer]
    result=subprocess.run(cmd,cwd=ROOT,check=False)
    state_file=run_dir(task_id)/'state.json'
    state=load_json(state_file) if state_file.exists() else {}
    stage=state.get('stage','blocked')
    handoff['fix_outcome']=stage
    handoff['status']='verified' if stage=='ready_for_human_release_review' else 'blocked'
    handoff['completed_at']=stamp()
    write_json(stub.with_suffix('.json'),handoff)
    print(f'  Feedback loop finished: {stage}. Task records: '+str(run_dir(task_id)),flush=True)
    return handoff


def claude_session_display_name(role: str, session_id: str, project: Path | None = None) -> str:
    """A unique human-readable label for a *new* native Claude Code session.

    Naming is cosmetic: Gaston always resumes by UUID, never by a possibly
    duplicated display name. Existing sessions keep their name and history.
    """
    project = ROOT if project is None else project
    label = re.sub(r'[^A-Za-z0-9._-]+', '-', project.name).strip('-._') or 'project'
    return f'Gaston {"Lead" if role == "reviewer" else "Builder"} - {label} - {session_id[:8]}'


def run_interactive_provider(cmd, **kwargs):
    """Track the native child separately from its wrapper for crash recovery."""
    from platform_compat import prepare_subprocess
    if cmd and cmd[0]=='codex':
        from model_menu import codex_foreground_command
        cmd=codex_foreground_command(cmd,cwd=kwargs.get('cwd',ROOT))
    cmd,child_env,_=prepare_subprocess(cmd,kwargs.pop('env',None))
    if child_env is not None:kwargs['env']=child_env
    with subprocess.Popen(cmd, **kwargs) as child:
        SESSIONS.record_child(child.pid)
        return child.wait()


def codex_bootstrap_prompt(role: str) -> str:
    return (f'You are the persistent {role} for this project. '
            + PROJECT_INSTRUCTION_GUIDANCE + ' ' +
            (BUILDER_ENGINEERING_GUIDANCE if role == 'builder' else LEAD_ENGINEERING_GUIDANCE) +
            ' Do not change files. Return status=received, summary=ready, questions=[], next_steps=[].')


def create_codex_lead_session(model: str) -> bool:
    """Enroll a new Lead conversation without a model call when Codex allows it."""
    with SESSIONS.locked('codex','reviewer'):
        if SESSIONS.get('codex','reviewer'):return True
        created=codex_launch.create_session('You are the persistent Engineering Lead for this project. '+lead_runtime_brief(),
                                            cwd=ROOT,model=model)
        if created:SESSIONS.bind('codex',created,role='reviewer')
        return bool(created)


def chat_command(agent: str, handoff_after: bool=True, visual: bool=False, role: str | None = None, *, refreshed: bool=False):
    """refreshed: this start already looked for the project's applications."""
    cfg=load_config(); prefs=cfg.get('preferences',{})
    if not command_exists(agent): fail(agent+' CLI unavailable; install/authenticate first')
    if role is None:
        role='builder' if prefs.get('builder')==agent else 'reviewer'
    if role not in ('builder','reviewer') or prefs.get(role)!=agent:
        fail(f'{agent}/{role} is not an enrolled role in this project')
    if role=='reviewer':
        settle_open_chats()
    try:
        if not refreshed:cfg=refresh_at_start(cfg)
        with slow_step('checking the Git repositories and changed files'):
            workspace_git.prepare_tracking(ROOT,cfg.get('project'))
    except (OSError,ValueError,RuntimeError) as exc:
        fail('Workspace change tracking: '+str(exc))
    with slow_step('preparing the project context'):
        ensure_local_context()
    # Refresh version-pinned project hooks before any provider process starts,
    # including the first Codex bootstrap session after an engine update.
    if central_mode():
        from native_hooks import refresh_central_provider_hooks
        refresh_central_provider_hooks(ROOT)
    if role=='reviewer' and ti._checkpoint_read_path(ROOT) is not None and ti._checkpoint_read_path(ROOT).is_file():
        with SESSIONS.locked(agent,role):
            if ti.maybe_rotate_lead(ROOT,SESSIONS,agent):print('Archived oversized Lead conversation at a safe checkpoint; continuing from saved project memory.',flush=True)
    existing=SESSIONS.get(agent,role)
    if role=='reviewer':
        builder=prefs.get('builder')
        builder_found=builder in ('claude','codex') and command_exists(builder)
        semantic_found=bool(serena_tools.executable(ROOT))
        print('Builder CLI: '+(builder if builder_found else 'not detected or configured')+
              '; Serena executable: '+('detected' if semantic_found else 'not detected (required for fresh setup; runtime native fallback available)')+
              '. Provider login and MCP health require actual tool execution.',flush=True)
        import project_continuity as continuity
        roadmap=continuity.status(ROOT)
        if roadmap['status']=='ready':
            title=roadmap.get('next_milestone_title')
            label=('; next: '+title) if title else ''
            print('Approved project context: '+(', '.join(roadmap.get('paths',[])) or '(no external plan selected)')+label,flush=True)
        else:
            print('No approved external project context registered (optional). Continue current work; automatic Lead rotation requires approved context.',flush=True)
    model=cfg.get('models',{}).get(agent+'_'+role,'')
    # Choose before a fresh bootstrap so a cancelled choice does not consume
    # model quota or create a new session. Never edit native config files.
    approval_mode,routine_mode,browser_mode,tool_profile=(
        codex_interactive_lead_tool_modes(cfg) if agent=='codex' and role=='reviewer'
        else ('inherit','native','native','native'))
    if agent=='codex' and not existing:
        if role=='reviewer':create_codex_lead_session(model)
        if not SESSIONS.get(agent,role):
            # Bootstrap outside the interactive role lock: codex_structured locks itself.
            path=LOCAL/(f'bootstrap-{agent}-{role}.json')
            prompt=codex_bootstrap_prompt(role)
            codex_structured(prompt,ACK_SCHEMA,path,model,'read-only',role='review' if role=='reviewer' else 'plan')
    if agent=='claude' and role=='reviewer':announce_advisor_retirement(cfg)
    with SESSIONS.locked(agent,role):
        existing=SESSIONS.get(agent,role)
        if agent=='codex':
            if role=='reviewer':
                print(codex_approval_notice(ROOT),flush=True)
                print('Codex Lead session policy request: '+approval_mode+
                      '; routine Gaston approvals: '+routine_mode+
                      '; browser approvals: '+browser_mode+
                      '; Lead tool profile: '+tool_profile+
                      '; last recorded turn: '+codex_last_turn_policy(ROOT,existing['id'])+
                      '. Actual native approval prompts and tool execution remain authoritative.',flush=True)
            cmd=['codex',*(codex_lead_permission_args(interactive=True,approval_mode=approval_mode) if role=='reviewer' else codex_builder_permission_args('workspace-write',interactive=True)),
                 *codex_effort_args('codex',role),
                 *(codex_lead_mcp_args(interactive=True,include_maestro=visual,routine_mode=routine_mode,browser_mode=browser_mode,profile=tool_profile) if role=='reviewer' else []), *codex_lead_serena_args(profile=tool_profile),
                 *(codex_launch.builder_wait_args(ROOT) if role=='reviewer' else []),
                 *(['--model',model] if model else []),'resume',existing['id']]
        else:
            existing=recover_claude_session(role)
            if existing: cmd=['claude','--resume',existing['id']]
            else:
                sid=str(uuid.uuid4()); SESSIONS.bind('claude',sid,'initializing',role=role)
                # Interactive Claude Code sessions are visible in the CLI
                # resume picker. Name only new sessions; do not rename or
                # rotate an existing Lead just to improve discoverability.
                cmd=['claude','--session-id',sid,
                     '--name',claude_session_display_name(role,sid)]
                existing=SESSIONS.get('claude',role)
            if model: cmd += ['--model',claude_model_id(model)]
            cmd += claude_effort_args('claude',role)
            if role=='builder':
                cmd += [*claude_builder_permission_args(), *claude_builder_mcp_args(), *claude_prompt_refresh_args(),
                        '--append-system-prompt',builder_runtime_brief()]
            if role=='reviewer':
                # Interactive Lead uses native editing and verification.
                cmd += [*claude_lead_permission_args(interactive=True),
                        *claude_prompt_refresh_args(),
                        '--append-system-prompt',lead_runtime_brief(),
                        '--mcp-config',str(lead_verification_mcp_config(include_maestro=visual))]
        if visual and role!='reviewer':
            fail('Device verification is managed by the Engineering Lead, not the Builder.')
        if role=='reviewer':
            budget=ti.lead_context(ROOT,agent,existing['id'])
            if budget.get('status') in ('review','rotate_at_safe_boundary'):
                print('Lead context: '+str(budget['context_tokens'])+' tokens. At the next checkpoint preserve outstanding decisions/task IDs and compact the native conversation; do not restart active work.',flush=True)
        print(f'Opening {agent}/{"lead" if role=="reviewer" else "builder"}: {existing["id"]}',flush=True)
        returncode=run_interactive_provider(cmd,cwd=ROOT, env=claude_role_env(role) if agent=='claude' else (codex_builder_env() if role=='builder' else None))
        if returncode:
            SESSIONS.mark(agent,'attention',role=role)
            fail(f'{agent}/{role} chat ended with exit code {returncode}')
        SESSIONS.mark(agent,'ready',role=role)
    if native_hooks_installed(ROOT):
        if list((HOOK_LOCAL/'queue').glob('*.json')):
            # A CLI wrapper may have held the role lock when the native
            # SessionEnd hook fired. Retry once the wrapper has released it.
            from native_hooks import schedule_worker
            schedule_worker()
        if role=='reviewer' and handoff_after and list((HOOK_LOCAL/'queue').glob('*.json')):
            print('Lead request queued. View progress with dev sessions.')
    elif role=='reviewer' and handoff_after:
        print('Native hooks are unavailable. Run dev init to repair setup.')


def screenshot_file(source: str):
    """Copy a user-supplied image to an ignored local directory; verify magic and size."""
    path=Path(source).expanduser().resolve()
    if not path.is_file() or path.stat().st_size > 15*1024*1024 or path.stat().st_size < 8:
        fail('Screenshot must be a readable image smaller than 15 MB')
    with path.open('rb') as src:
        head=src.read(16)
    kind = ('png' if head.startswith(b'\x89PNG\r\n\x1a\n') else
            'jpg' if head[:3]==b'\xff\xd8\xff' else
            'webp' if head[:4]==b'RIFF' and head[8:12]==b'WEBP' else None)
    if not kind: fail('Screenshots must be PNG, JPEG or WebP images')
    folder=LOCAL/'feedback-images'
    folder.mkdir(parents=True,exist_ok=True)
    dest=folder/(str(uuid.uuid4())+'.'+kind)
    shutil.copyfile(path,dest)
    return dest


def handoff_from_reviewer(description: str='',image: str | None=None, *, auto_fix=True):
    cfg=load_config()
    reviewer=cfg.get('preferences',{}).get('reviewer','claude')
    if reviewer not in ('codex','claude') or not SESSIONS.get(reviewer,'reviewer'):
        fail('No registered Engineering Lead session yet. Run dev.')
    attach = screenshot_file(image) if image else None
    context = f' Screenshot file: {attach.relative_to(ROOT)}. Read and inspect it.' if attach else ''
    prompt = (
        'You are continuing YOUR existing persistent, READ-ONLY review session. '
        'Extract ONLY the latest NEW explicit developer request: a feature implementation, a bug fix, a policy/rules update, or verification/test setup. '
        'If this was a discussion-only question or no configuration/fix was requested, return status=none. '
        'Never fabricate a request or expected behavior. Return kind=feature, bug, policy, or verification. '
        'For rules, preserve the user-supplied wording/source; if source, jurisdiction, intended applicability, or content is essential and missing, return needs_input. '
        'If actionable, produce a detailed self-contained structured handoff suitable for Codex, including exact provided rules or references to existing shared workspace files. '
        'Do not edit files, run commands, authorize payments or claim tests you did not execute. '
        'Keep screenshots as evidence, not as proof of backend state. '
        'Developer feedback: '+description + context +
        f' Project context, if available: {project_state_name()}/local/PROJECT_CONTEXT.md. ' + PROJECT_INSTRUCTION_GUIDANCE)
    HANDOFFS.mkdir(parents=True,exist_ok=True)
    stub=HANDOFFS/(stamp().replace(':','').replace('+','-')+'-'+uuid.uuid4().hex[:8])
    report=(claude_structured(prompt,FEEDBACK_SCHEMA,stub.with_suffix('.reviewer.json'),
              cfg.get('models',{}).get('claude_reviewer',''),role='feedback') if reviewer=='claude'
            else codex_structured(prompt,FEEDBACK_SCHEMA,stub.with_suffix('.reviewer.json'),
              cfg.get('models',{}).get('codex_reviewer',''),'read-only',role='feedback'))
    if report['status'] == 'none':
        print('No new actionable feedback. No handoff created.'); return None
    data={'id':stub.name,'status':'needs_input' if report['status']=='needs_input' else 'open',
          'created_at':stamp(),'source':reviewer,'description':description,
          'screenshot':str(attach.relative_to(ROOT)) if attach else None,
          'issue':report}
    write_json(stub.with_suffix('.json'),data)
    if report['status']=='needs_input':
        print('Claude requires clarification; no Codex handoff sent:')
        for question in report.get('questions',[]): print('  -',question)
        return data
    fingerprint=issue_fingerprint(report)
    data['fingerprint']=fingerprint
    for old in sorted(HANDOFFS.glob('*.json')):
        if old.name.endswith(('.claude.json','.codex.json','.reviewer.json')) or old==stub.with_suffix('.json'):
            continue
        try: previous=load_json(old)
        except SystemExit:continue
        if previous.get('fingerprint')==fingerprint:
            print(f'  Identical issue already recorded ({previous["id"]}, {previous.get("status")}). No duplicate fix triggered.')
            stub.with_suffix('.json').unlink(missing_ok=True)
            return previous
    if not command_exists(cfg.get('preferences',{}).get('builder','codex')):
        print('Builder unavailable; feedback safely queued:',data['id'])
        return data
    if not auto_fix:
        print('Feedback saved without automatic fix:',data['id'])
        return data
    return perform_auto_fix(data,stub)


# Keep the old import name for existing scripts; reviewer provider is selected by config.
handoff_from_claude = handoff_from_reviewer


def handoff_command(operation: str, issue_id: str|None=None):
    if operation in ('claude','reviewer'):
        ensure_local_context()
        return handoff_from_claude('Please extract the latest actionable feedback from our manual discussion.')
    HANDOFFS.mkdir(parents=True, exist_ok=True)
    if operation=='list':
        for f in sorted(HANDOFFS.glob('*.json')):
            if f.name.endswith(('.claude.json','.codex.json','.reviewer.json')): continue
            data=load_json(f)
            print(f"{data['id']} — {data['status']} — {data['issue']['title']}")
        return
    if operation=='show':
        if not issue_id or not re.fullmatch(r'[A-Za-z0-9T_+\-]+',issue_id): fail('Provide a valid issue ID')
        path=HANDOFFS/(issue_id+'.json')
        if not path.exists(): fail('Handoff not found')
        print(json.dumps(load_json(path),ensure_ascii=False,indent=2))
        return
    fail('Unknown handoff command')


def review_completed_builder_work(description: str):
    """Check completed native builder work using real tests and the reviewer session.

    This path never converts absent verification evidence into a pass.
    """
    cfg = refresh_workspace_checks(load_config(), persist=True)
    prefs = cfg.get('preferences', {})
    reviewer = prefs.get('reviewer', 'claude')
    if reviewer not in ('codex', 'claude') or not SESSIONS.get(reviewer, 'reviewer'):
        raise RuntimeError('Engineering Lead session not registered. Run dev first.')
    task_id = new_task('Review builder changes: ' + description.splitlines()[0][:100],
                       accept=['Compare implementation against the builder report and current source code.',
                               'Inspect changed code, tests and applicable business/security rules.',
                               'Report gaps, findings and actual verification evidence.'])
    rd = run_dir(task_id)
    task = load_json(rd / 'task.json')
    task['kind'] = 'native_builder_review'
    text = description.lower()
    scopes = []
    if any(term in text for term in ('flutter', 'mobile', 'android', 'ios', 'screen', 'widget')):
        scopes.append('mobile')
    if any(term in text for term in ('postgres', 'database', 'migration', 'sql', 'ledger')):
        scopes.append('database')
    if any(term in text for term in ('api', 'endpoint', 'rest', 'controller', 'webhook')):
        scopes.append('api')
    if any(term in text for term in ('authz', 'authorization', 'security', 'permission')):
        scopes.append('security')
    task['scope'] = scopes
    task['acceptance_criteria'].append('Builder-reported work: ' + description[:10000])
    write_json(rd / 'task.json', task)
    write_json(rd / 'build.json', {'status':'done', 'summary':description[:3500],
                                  'questions':[], 'changed_files':[], 'remaining_risks':[]})
    save_state(rd,'verifying', builder=prefs.get('builder','codex'))
    try:
        evidence = verify(task,rd,cfg)
    except (SystemExit, RuntimeError, OSError) as exc:
        evidence = {'all_passed':False, 'checks':[{'name':'required_verification',
                     'result':'blocked', 'reason':str(exc)}]}
        write_json(rd/'verify.json', evidence)
    save_state(rd,'reviewing', reviewer=reviewer)
    assessment = review(task,rd,cfg,reviewer,evidence)
    passed = evidence.get('all_passed') and assessment.get('verdict')=='pass'
    stage = ('ready_for_human_release_review' if passed
             else 'verification_incomplete' if assessment.get('verdict')=='pass'
             else 'changes_requested')
    save_state(rd, stage, reviewer=reviewer, findings=assessment.get('findings',[]),
               coverage_gaps=assessment.get('coverage_gaps',[]))
    print(f'  Builder review: {stage}. See dev sessions.')
    return {'status':stage,'task_id':task_id}


def hooks_command(operation: str, *, yes=False, agent: str | None = None):
    """Install/inspect registered-only native hooks or safely process pending issues."""
    from native_hooks import active_file
    if operation == 'install':
        if not yes:
            fail('Hook installation modifies local Codex/Claude settings. Review and pass --yes.')
        install_native_hooks(ROOT, approve=True)
        print('Installed project-local hooks. Trust them in the CLIs (/hooks) as prompted.')
        print('Only registered Builder/Lead sessions can trigger automation.')
        return
    if operation == 'status':
        print('Native hooks:', 'installed' if native_hooks_installed(ROOT) else 'MISSING')
        from session_store import ROLES
        for name in ('codex','claude'):
            for role in ROLES:
                entry=SESSIONS.get(name,role)
                if entry:
                    print(f'  {name}/{role}:',entry['id'], '| native active' if session_active(name,role) else '| idle')
        for folder in ('queue','processed','blocked'):
            print(f'  {folder}:',len(list((HOOK_LOCAL/folder).glob('*.json'))))
        print('  Worker log:',HOOK_LOCAL/'worker.log')
        return
    if operation == 'release':
        if agent not in ('codex','claude') or not yes:
            fail('Release requires exact provider name and --yes after verifying chat has ended.')
        role=load_config().get('preferences',{}).get('reviewer')==agent and 'reviewer' or 'builder'
        lease=active_file(agent,role)
        if not lease.exists():
            print('No native lease present'); return
        lease.unlink()
        print(f'Cleared {agent} native active lease (manual confirmation).')
        return
    if operation != 'process':fail('Unknown native hook action')
    from runtime_recovery import feedback_worker_guard, recover_feedback_items
    with feedback_worker_guard(ROOT) as acquired:
        if not acquired:
            print('Another feedback worker is active or ownership is uncertain; leaving queue untouched.')
            return
        # Do not interfere with native reviewer or builder chat sessions.
        selected=SESSIONS.selected()
        if (session_active('claude') or session_active('codex') or
                any((SESSIONS.locks/f'{provider}-{role}').exists() for provider, role in selected)):
            print('Managed session is active; issues remain queued until it closes.')
            return
        recover_feedback_items(ROOT)
        pending=sorted((HOOK_LOCAL/'queue').glob('*.json'))
        if not pending:
            print('No pending native feedback.'); return
        for item in pending:
            # Per-reviewer queue only; never bind/accept a foreign session.
            try:
                job=load_json(item)
                provider=job.get('provider','claude')
                role=job.get('role','reviewer')
                cfg=load_config().get('preferences', {})
                registered=(SESSIONS.get(provider,role) if provider in ('codex','claude')
                            and role in ('builder','reviewer') else None)
                if not registered or job.get('session_id')!=registered['id'] or job.get('project')!=str(ROOT.resolve()) or cfg.get(role)!=provider:
                    raise RuntimeError('Job does not belong to an enrolled role/session')
                desc=str(job.get('feedback','')).strip()
                if not desc: raise RuntimeError('Empty feedback payload')
                # Delete queue item before calling Claude: the review session's
                # own SessionEnd hook must not schedule duplicate model work.
                processing=item.with_suffix('.processing')
                os.replace(item,processing)
                try:
                    ensure_local_context()
                    if role == 'builder':
                        result=review_completed_builder_work(desc)
                        job['outcome']=result.get('status','none')
                        job['task_id']=result.get('task_id')
                    else:
                        result=handoff_from_claude(
                            'Native reviewer confirmed actionable feedback:\n'+desc,
                            auto_fix=True)
                        job['outcome']=result.get('status','none') if result else 'none'
                        job['handoff_id']=result.get('id') if result else None
                    job['handled_at']=stamp()
                    write_json(HOOK_LOCAL/'processed'/item.name,job)
                    print('Native feedback processed:',job['outcome'], job.get('handoff_id') or job.get('task_id') or '')
                except (Exception, SystemExit) as exc:
                    # Fail closed: never blindly retry a partially executed fix.
                    job['error']=str(exc)
                    job['handled_at']=stamp()
                    write_json(HOOK_LOCAL/'blocked'/item.name,job)
                    print('Native feedback needs attention:',str(exc),file=sys.stderr)
                finally:
                    processing.unlink(missing_ok=True)
            except (Exception,SystemExit) as exc:
                print('Invalid native feedback item:',str(exc),file=sys.stderr)
                job={'error':str(exc),'source':item.name,'handled_at':stamp()}
                write_json(HOOK_LOCAL/'blocked'/item.name,job)
                item.unlink(missing_ok=True)


def ui_session(task_id: str | None, agent: str = 'auto'):
    if not command_exists('maestro'):
        fail('Maestro CLI not installed. Run dev init')
    reviewer=load_config().get('preferences',{}).get('reviewer','claude')
    if agent=='auto': agent=reviewer
    if not agent: fail('No reviewer configured')
    print('Opening the SAME persistent agent chat. Attach or refer to a sandbox screenshot there.')
    print('Maestro MCP must be registered. A running emulator is required for on-screen taps.')
    chat_command(agent, visual=True,role='reviewer')

def run_automated_task(task_id: str, *, builder: str, reviewer: str) -> None:
    """Internal Lead->Builder->Lead pipeline; never a user-facing dev command.

    Called by pipeline_worker.py for a queued and registered task. The user
    interacts with the Engineering Lead; tools and checks execute under roles.
    """
    from types import SimpleNamespace
    global ACTIVE_RUN
    require_setup_complete()
    args = SimpleNamespace(command='run', task_id=task_id, builder=builder,
                           reviewer=reviewer, approve_risk=False, max_repairs=1)
    cfg = refresh_workspace_checks(load_config(), persist=True); task = load_task(args.task_id)
    rundir = run_dir(args.task_id)
    ACTIVE_RUN = rundir
    rundir.mkdir(parents=True, exist_ok=True)
    if not (rundir/'task.json').exists():
        write_json(rundir/'task.json',task)
    prefs = cfg.get('preferences',{})
    if args.command in ('plan','run'):
        args.builder = args.builder or prefs.get('builder','auto')
    if args.command in ('run','review'):
        args.reviewer = args.reviewer or prefs.get('reviewer','auto')
    if args.command in ('plan', 'run'):
        builder = find_builder(args.builder)
        if not builder: fail('No requested builder CLI found. Run dev init.')
        if args.command == 'run':
            existing = workspace_git.existing_changes(ROOT, cfg.get('project'))
            write_json(rundir / 'preexisting-changes.json', {'files': existing})
            if existing:
                print('  Preserving existing uncommitted changes; proceeding without Git cleanup or commit.')
        ensure_local_context()
        save_state(rundir, 'planning', builder=builder)
        lead = find_reviewer(prefs.get('reviewer', 'auto'), builder)
        if not lead:
            fail('Engineering Lead unavailable; cannot choose independent verification coverage')
        plan = provider_structured(lead, planning_prompt(task), PLAN_SCHEMA,
                                   rundir / 'plan.json', cfg, 'lead_plan')
        if plan.get('questions') or plan.get('status') != 'ready':
            save_state(rundir, 'needs_input', questions=plan.get('questions', []))
            print('Clarify these questions in the task specification:')
            for q in plan.get('questions', []): print('  -', q)
            return
        task['verification_areas'] = plan.get('verification_areas', [])
        task['verification_rationale'] = plan.get('verification_rationale', [])
        task['required_checks'] = sorted(set(task.get('required_checks', [])) | set(plan.get('verification_checks', [])))
        write_json(rundir / 'task.json', task)
        if args.command == 'plan':
            save_state(rundir, 'plan_ready', steps=plan.get('steps', [])); return
        if (task.get('risk', 'normal') != 'normal' or plan.get('risk_flags')) and not args.approve_risk:
            print('  Risk flags:', plan.get('risk_flags', []), '| Task risk:', task.get('risk','normal'))
            if sys.stdin.isatty() and ask('Approve local implementation (not production deployment)? (yes/no)', 'no').lower() in ('y','yes'):
                print('  Local implementation approved; production changes remain forbidden.')
            else:
                save_state(rundir, 'risk_approval_required', risk_flags=plan.get('risk_flags', []))
                print('  Risk approval required. Discuss the scope with the Engineering Lead using dev.')
                return
        save_state(rundir, 'implementing', builder=builder)
        built = provider_structured(builder, build_prompt(task, plan), BUILD_SCHEMA,
                                    rundir / 'build.json', cfg, 'build')
        if built.get('questions') or built.get('status') != 'done':
            save_state(rundir, 'needs_input', questions=built.get('questions', [])); return
        save_state(rundir, 'verifying')
        cfg = refresh_workspace_checks(load_config(), persist=True)
        tested = verify(task, rundir, cfg)
        if not tested['all_passed'] and args.max_repairs == 1:
            failures = [x for x in tested['checks'] if x['result'] != 'pass']
            snippets = []
            snippets.append('Verification plan and missing gates: ' + json.dumps(tested.get('selection', {})))
            for item in failures:
                path = rundir / str(item.get('evidence', ''))
                snippets.append(path.read_text(encoding='utf-8')[-3500:] if path.is_file() else str(item))
            save_state(rundir, 'repairing', failed=[x['name'] for x in failures])
            fixed = provider_structured(builder, build_prompt(task, plan, repair='\n'.join(snippets)),
                                       BUILD_SCHEMA, rundir / 'repair.json', cfg, 'build')
            if fixed.get('status') == 'done' and not fixed.get('questions'):
                save_state(rundir, 'verifying_after_repair')
                cfg = refresh_workspace_checks(load_config(), persist=True)
                tested = verify(task, rundir, cfg)
        if not tested['all_passed']:
            save_state(rundir, 'checks_failed', results=tested); return
        reviewer = find_reviewer(args.reviewer, builder)
        if not reviewer:
            save_state(rundir, 'checks_passed_review_missing', results=tested)
            print('No reviewer available; not declaring this release-ready.')
            return
        save_state(rundir, 'reviewing', reviewer=reviewer)
        assessment = review(task, rundir, cfg, reviewer, tested)
        stage = 'ready_for_human_release_review' if assessment.get('verdict') == 'pass' else 'changes_requested'
        save_state(rundir, stage, reviewer=reviewer, findings=assessment.get('findings', []),
                   coverage_gaps=assessment.get('coverage_gaps', []))
        return
    if args.command == 'verify':
        tested = verify(task, rundir, cfg)
        save_state(rundir, 'checks_passed' if tested['all_passed'] else 'checks_failed', results=tested)
        return
    if args.command == 'review':
        reviewer = find_reviewer(args.reviewer, 'codex')
        if not reviewer: fail('No reviewer CLI found')
        evidence = load_json(rundir / 'verify.json')
        assessment = review(task, rundir, cfg, reviewer, evidence)
        save_state(rundir, 'ready_for_human_release_review' if assessment.get('verdict') == 'pass' else 'changes_requested',
                   reviewer=reviewer, findings=assessment.get('findings', []))



def recover_before_lead_start():
    """Keep corruption recovery inside ordinary startup, before any provider call."""
    import runtime_recovery as recovery
    previous = None
    while True:
        status = recovery.corruption_status(ROOT)
        if not status['tasks'] and status['reservation'] != 'corrupt':
            return
        if status == previous:
            fail('Recovery made no progress. Records preserved.')
        previous = status
        print('Corrupted or interrupted Gaston state detected. No provider has been started.')
        print(json.dumps(status, indent=2, ensure_ascii=False))
        if not sys.stdin.isatty():
            fail('Restart the host, close all old processes, and open dev interactively to recover.')
        candidates = sorted({row['task_id'] for row in
                             status['tasks'] + status['reservation_task_candidates']})
        if not candidates:
            fail('Cannot identify the affected task. Records preserved.')
        try:
            task_id = candidates[0] if len(candidates) == 1 else input(
                'Identify the affected task ID from the listed candidates (Enter to cancel): ').strip()
            if task_id not in candidates:
                fail('Recovery cancelled or affected task not identified. Records preserved.')
            answer = input('Confirm the host restarted and all previous Gaston, Claude/Codex and '
                           'test processes are closed. Repair task ' + task_id + '? [y/N]: ').strip().lower()
        except (EOFError, KeyboardInterrupt):
            fail('Recovery cancelled. Records preserved.')
        if answer not in ('y', 'yes', 'o', 'oui'):
            fail('Recovery not authorized. Records preserved.')
        result = recovery.repair_corrupted_records(ROOT, task_id, developer_confirmed=True)
        if not result.get('recovered'):
            fail('Recovery did not repair the reported corruption. Records preserved.')
        print('Recovered task ' + task_id + '; no previous acceptance restored.')
        print('Original records archived at ' + result['archive'])


def main(argv: list[str] | None = None) -> None:
    """Preserve the approved public command surface; dev update is dispatched by the launcher."""
    from cli_arguments import parser
    args=parser().parse_args(argv)
    if central_mode():
        # An update from outside a project, or by an older release, may not have done this yet.
        import command_path
        command_path.correct_existing()
    if args.command=='init':
        ready=setup_project(args.non_interactive,args.yes,args.lang)
        if ready is False: raise SystemExit(2)
        from setup_flow import START
        if ready != START: return
        # Chosen on the last setup screen: continue as an ordinary start.
    if args.command=='uninstall':
        from uninstall import uninstall
        uninstall(ROOT)
        return
    if args.command=='models':
        if not CFG_FILE.is_file():
            fail('Setup has not started. Run dev init first.')
        models_command('show')
        return
    if args.command=='sessions':
        sessions_command('show',None,None,False,None)
        return
    finish_interrupted_setup()
    require_setup_complete()
    recover_before_lead_start()
    try: __import__('housekeeping').tidy(ROOT)
    except OSError as exc: print('Old Gaston files not cleaned up: '+str(exc))
    cfg=load_config()
    if central_mode():
        try:
            import ui_quality
            from setup_wizard import yesno
            ui_quality.reconcile(ROOT, ask=(
                lambda: yesno('Install optional project-local axe accessibility diagnostics?',default=True))
                if sys.stdin.isatty() else None)
        except (OSError, ValueError) as exc:
            print('Gaston UI tooling setup incomplete: '+str(exc))
        from native_hooks import refresh_central_provider_hooks
        import project_tools
        import readiness
        refresh_central_provider_hooks(ROOT)
        lang=cfg.get('preferences',{}).get('setup_language') or 'en'
        project_tools.wait(ROOT, lang)
        # The steps below depend on the applications the project has now, not at the last start.
        cfg=refresh_at_start(cfg)
        readiness.offer_open_steps(ROOT, cfg, LOCAL, lang=lang)
        project_tools.report_finished(ROOT, lang)
    lead=cfg.get('preferences',{}).get('reviewer')
    if lead not in ('codex','claude'):
        fail('Engineering Lead is not configured. Run dev init.')
    chat_command(lead,role='reviewer',**({'refreshed':True} if central_mode() else {}))

if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError) as exc:
        if ACTIVE_RUN is not None:
            save_state(ACTIVE_RUN,'blocked', reason=str(exc))
        print('ERROR:',exc,file=sys.stderr)
        raise SystemExit(2)
    except (EOFError, KeyboardInterrupt):
        from cli_arguments import interrupted_message
        print('\n'+interrupted_message(sys.argv[1:]),file=sys.stderr)
        raise SystemExit(130)
    except SystemExit as exc:
        if ACTIVE_RUN is not None and exc.code not in (0, None):
            if not isinstance(exc.code,int):
                save_state(ACTIVE_RUN, 'blocked', reason=str(exc.code))
        raise
    finally:
        if ACTIVE_RUN is not None and (ACTIVE_RUN/'task.json').exists():
            try:
                # Only establish a baseline after code has undergone checks and review.
                state_path=ACTIVE_RUN/'state.json'
                if state_path.exists() and load_json(state_path).get('stage') in (
                    'ready_for_human_release_review','changes_requested','checks_failed',
                    'checks_passed_review_missing'):
                    remember_verified_tree(ACTIVE_RUN.name)
                ensure_local_context()
                print('\n'+'='*55+'\nFINAL DEVELOPMENT SUMMARY\n'+'='*55,flush=True)
                print(make_summary(ACTIVE_RUN),flush=True)
                print('Detailed evidence:',ACTIVE_RUN.relative_to(ROOT),flush=True)
            except Exception as exc:
                print(f'Could not produce final summary: {exc}',file=sys.stderr)
