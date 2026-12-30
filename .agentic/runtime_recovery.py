"""Native interruption reconciliation and durable, deduplicated repair incidents.

Recovery never kills a process, restarts a deliberately stopped task, or edits
provider history. A repair incident is work for the enrolled Lead, not a new
background model invocation.
"""
from __future__ import annotations
from project_layout import project_root, project_state, project_state_name, runtime_script, runtime_manifest, central_mode
from contextlib import contextmanager
import hashlib
import os
import json
from pathlib import Path
import time
import traceback
import re
import secrets

from session_store import Store, process_state


def reconcile_tasks(root):
    """Under the orchestration mutation guard, persist proven abandoned jobs."""
    import orchestration as orch
    root = Path(root).resolve()
    store = Store(root)
    outcomes = []
    for folder in (project_state(root)/'runs').glob('*'):
        if not folder.is_dir() or folder.is_symlink():
            continue
        task = orch.read_record(folder/'task.json')
        state = orch.read_record(folder/'state.json')
        worker = orch.read_record(folder/'worker.json')
        if not task or task.get('owner') == 'lead' or state.get('stage') not in ('queued_for_builder','implementing','repairing','verifying'):
            continue
        launch = orch.read_record(folder/'worker-launch.json')
        from task_runtime import worker_ownership
        ownership,_=worker_ownership(state,worker,launch)
        if ownership!='dead':
            continue
        # A dead Python wrapper does not imply its Codex/Claude child died.
        builder = state.get('builder') or store._configured_roles()[0]
        from parallel_builders import slot
        if builder not in ('claude', 'codex') or store.active(builder, slot(folder)):
            continue
        prior = orch.read_record(folder/'build.json')
        orch.put(folder/'build.json', {**prior, 'status': 'blocked', 'interrupted': True,
                 'changed_files': sorted(set(prior.get('changed_files', [])) | set(orch.lead_paths(folder))),
                 'questions': []})
        reason = 'Worker exited without terminal evidence; recovered abandoned ownership. Resume the same task.'
        orch.put(folder/'state.json', {**state, 'stage': 'blocked', 'reason': reason,
                 'blocker': 'worker_interrupted', 'resumable': True, 'lead_verified': False,
                 'previous_stage': state.get('stage'), 'recovered_at': time.time()})
        orch.put(folder/'worker-finished.json', {'finished_at': time.time(), 'stage': 'blocked',
                 'revision': state.get('revision', 0), 'recovered': True})
        outcomes.append({'task_id': folder.name, 'action': 'recovered_abandoned_worker', 'resumable': True})
    return outcomes


def recover(root):
    """Run native repair before deciding a workspace is busy."""
    import orchestration as orch
    with orch.mutation_guard(root):
        return reconcile_tasks(root)




def _safe_recovery_path(path, state_root):
    path = Path(path)
    if (not path.is_relative_to(state_root) or state_root.resolve() != state_root
            or not path.resolve().is_relative_to(state_root)):
        raise ValueError('Recovery path outside project state or linked state root')
    for part in (path, *path.parents):
        if part.is_symlink() or (getattr(part, 'is_junction', lambda: False)()):
            raise ValueError('Linked recovery path: ' + str(part))
        if part == state_root:
            break
    return path


def _recovery_record(path, state_root, *, required=False):
    path = _safe_recovery_path(path, state_root)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        if required:
            raise ValueError('Missing required recovery evidence: ' + str(path))
        return {}, None
    try:
        value = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeError) as exc:
        raise ValueError('Unreadable recovery evidence: ' + str(path)) from exc
    if not isinstance(value, dict) or not value:
        raise ValueError('Invalid recovery evidence: ' + str(path))
    return value, raw


def corruption_status(root):
    """Read-only discovery, including task IDs; no repair or acceptance."""
    from task_runtime import critical_status
    state_root = project_state(Path(root).resolve())
    rows = []
    active_candidates = []
    for folder in sorted((state_root/'runs').glob('*')):
        if not folder.is_dir() or folder.is_symlink() or not (folder/'task.json').is_file():
            continue
        path = _safe_recovery_path(folder/'state.json', state_root)
        status, _, row = critical_status(path)
        if status != 'valid':
            rows.append({'task_id': folder.name, 'status': status})
        elif row.get('stage') not in ('abandoned', 'superseded', 'ready_for_human_release_review', 'slice_reviewed'):
            active_candidates.append({'task_id': folder.name, 'stage': row.get('stage')})
    reservation = _safe_recovery_path(state_root/'local/verification-reservation.json', state_root)
    status, _, _ = critical_status(reservation)
    return {'tasks': rows, 'reservation': status,
            'reservation_task_candidates': active_candidates if status == 'corrupt' else []}


def repair_corrupted_records(root, task_id, *, developer_confirmed=False):
    """Explicit post-reboot repair, preserving original bytes and task identity.

    A backup is evidence only. Never replay its ownership or acceptance flags.
    Require idle sessions, dead known owners and independent completion receipts.
    """
    if developer_confirmed is not True:
        raise ValueError('Confirm the host was restarted and all Gaston/provider/test processes are closed.')
    if not isinstance(task_id, str) or not re.fullmatch(r'[a-z0-9-]{8,120}', task_id):
        raise ValueError('Specify the exact existing task ID shown during Gaston startup.')
    import orchestration as orch
    from task_runtime import critical_status, RUNNING
    root = Path(root).resolve()
    state_root = project_state(root)
    folder = _safe_recovery_path(state_root/'runs'/task_id, state_root)
    state_path = _safe_recovery_path(folder/'state.json', state_root)
    reservation = _safe_recovery_path(state_root/'local/verification-reservation.json', state_root)
    store = Store(root)
    with store.lead_gate():
        store.assert_idle_for_setup()
        with orch.mutation_guard(root):
            task, _ = _recovery_record(folder/'task.json', state_root, required=True)
            if task.get('id') != task_id:
                raise ValueError('Task ID does not match immutable task record.')
            state_status, state_raw, state = critical_status(state_path)
            res_status, res_raw, res = critical_status(reservation)
            if state_status == 'valid' and res_status != 'corrupt':
                return {'status': 'ready', 'task_id': task_id, 'recovered': False,
                        'note': 'No corrupted record to repair; use ordinary interruption recovery.'}

            # Check every known launch and worker before touching a global
            # reservation. Unknown identity is not interpreted as dead.
            for run in (state_root/'runs').glob('*'):
                if not run.is_dir() or run.is_symlink():
                    continue
                worker, _ = _recovery_record(run/'worker.json', state_root)
                launch, _ = _recovery_record(run/'worker-launch.json', state_root)
                for identity in (worker, launch.get('launcher')):
                    if identity and process_state(identity) != 'dead':
                        raise ValueError('Live or uncertain runtime owner in task ' + run.name)
                other_status, _, other = critical_status(_safe_recovery_path(run/'state.json', state_root))
                if other_status == 'valid' and other.get('stage') == 'queued_for_builder':
                    queued = other.get('queued_launcher')
                    if queued and process_state(queued) != 'dead':
                        raise ValueError('Live or uncertain queued launcher in task ' + run.name)
                if run != folder and other_status == 'valid' and other.get('stage') in RUNNING and not worker and not launch:
                    raise ValueError('Unresolved implementation ownership in task ' + run.name)
            if res_status == 'valid' and process_state(res.get('owner')) != 'dead':
                raise ValueError('Verification owner is live or uncertain; preserve reservation.')

            backups = {}
            for path, kind in ((state_path, 'task state'), (reservation, 'verification reservation')):
                backup = _safe_recovery_path(path.with_name('.' + path.name + '.last-good'), state_root)
                backup_status, backup_raw, backup_row = critical_status(backup, kind)
                if backup_raw is not None:
                    backups[path.name] = (backup_raw, backup_row)
                if path == reservation and res_status == 'corrupt' and backup_row:
                    if process_state(backup_row.get('owner')) != 'dead':
                        raise ValueError('Last known verification owner is live or uncertain.')

            rebuilt = None
            interrupted_build = None
            build_raw = None
            if state_status != 'valid':
                build, build_raw = _recovery_record(folder/'build.json', state_root)
                revision_request, _ = _recovery_record(folder/'revision-request.json', state_root)
                worker, _ = _recovery_record(folder/'worker.json', state_root)
                launch, _ = _recovery_record(folder/'worker-launch.json', state_root)
                finish, _ = _recovery_record(folder/'worker-finished.json', state_root)
                takeover, _ = _recovery_record(folder/'takeover.json', state_root)
                previous = backups.get('state.json', (None, None))[1] or {}
                revision = revision_request.get('number', 0)
                if type(revision) is not int or revision < 0:
                    raise ValueError('Invalid correction revision; preserve task for inspection.')
                for row in (previous, finish):
                    number = row.get('revision', 0)
                    if type(number) is not int or number < 0 or number > revision:
                        raise ValueError('Correction history is incomplete; cannot infer a revision.')
                if previous.get('stage') in ('abandoned', 'superseded'):
                    raise ValueError('Last known task was deliberately retired; never reopen automatically.')
                if not build and not worker and not launch and task.get('owner') != 'lead':
                    raise ValueError('No independent implementation or launch evidence for this task.')
                questions = build.get('questions') or []
                changed = build.get('changed_files') or []
                if not isinstance(questions, list) or not isinstance(changed, list):
                    raise ValueError('Invalid Builder completion evidence.')
                rebuilt = {'revision': revision, 'lead_verified': False,
                           'verification_owner': 'reviewer', 'recovered_at': time.time(),
                           'reason': 'Recovered corrupted task state; independent current checks required.'}
                if task.get('owner') == 'lead' or takeover:
                    complete = (build.get('status') == 'done' and not build.get('interrupted')
                                and (build.get('implementation_owner') == 'lead' or task.get('checkpoint_acceptance')))
                    rebuilt.update(stage='awaiting_lead_review' if complete and not questions and not build.get('scope_review_required')
                                   else 'needs_lead_decision' if complete else 'lead_implementing',
                                   takeover=bool(takeover), questions=questions)
                else:
                    attempt = worker.get('attempt')
                    begun, ended = worker.get('started_at'), finish.get('finished_at')
                    complete = (isinstance(attempt, str) and bool(re.fullmatch(r'[0-9a-f]{32}', attempt))
                                and attempt == launch.get('attempt')
                                and isinstance(begun, (int, float)) and isinstance(ended, (int, float))
                                and ended >= begun and finish.get('revision', 0) == revision
                                and finish.get('stage') in ('awaiting_lead_review', 'needs_lead_decision'))
                    if complete:
                        receipt, _ = _recovery_record(folder/'worker-attempts'/f'{attempt}-finished.json', state_root)
                        if receipt and (receipt.get('revision') != revision or receipt.get('finished_at') != ended
                                        or receipt.get('stage') != finish.get('stage')):
                            raise ValueError('Conflicting worker completion receipts.')
                    if complete and not build.get('interrupted') and build.get('status') in ('done', 'blocked'):
                        rebuilt.update(stage='awaiting_lead_review' if build.get('status') == 'done'
                                       and not questions and not build.get('scope_review_required')
                                       else 'needs_lead_decision', questions=questions)
                    else:
                        # A stale done build must not let an interrupted task
                        # bypass the current Builder attempt and acceptance.
                        interrupted_build = {**build, 'status': 'blocked', 'interrupted': True,
                                             'changed_files': changed, 'questions': questions}
                        rebuilt.update(stage='blocked', blocker='worker_interrupted', resumable=True)

            elif res_status == 'corrupt':
                # An affected task with readable state still needs a fresh
                # acceptance generation. Do not leave its accepted flag set
                # while invalidating the corresponding evidence.
                if state.get('stage') in ('abandoned', 'superseded'):
                    raise ValueError('Choose the affected active task, not a retired task.')
                if state.get('lead_verified') or state.get('stage') in (
                        'ready_for_human_release_review', 'slice_reviewed', 'awaiting_acceptance'):
                    build, _ = _recovery_record(folder/'build.json', state_root, required=True)
                    if (build.get('status') != 'done' or build.get('questions')
                            or build.get('interrupted') or build.get('scope_review_required')):
                        raise ValueError('Cannot reconcile acceptance state with implementation evidence.')
                    rebuilt = {**state, 'stage': 'awaiting_lead_review', 'lead_verified': False,
                               'recovered_at': time.time(),
                               'reason': 'Interrupted verification; rerun current review and gates.'}
                    for field in ('acceptance', 'acceptance_policy', 'verification', 'reviewer'):
                        rebuilt.pop(field, None)

            if state_status == 'missing' and state_raw is None and rebuilt is None:
                raise ValueError('No recoverable task state.')
            generation = secrets.token_hex(16)
            archive = _safe_recovery_path(folder/'crash-recovery'/generation, state_root)
            archive.mkdir(parents=True, exist_ok=False)
            # Persist newly created archive directories before replacing or
            # unlinking any original record. File publication syncs archive itself.
            orch.sync_parent(archive)
            orch.sync_parent(archive.parent)
            records = {}
            def preserve(name, raw):
                if raw is None:
                    return
                orch.publish_bytes(archive/name, raw, durable=True)
                records[name] = hashlib.sha256(raw).hexdigest()
            if rebuilt is not None:
                preserve('state.json.original', state_raw)
            if res_status == 'corrupt':
                preserve('verification-reservation.json.original', res_raw)
            for name, (raw, _) in backups.items():
                preserve(name + '.last-good.original', raw)
            if interrupted_build is not None:
                preserve('build.json.original', build_raw)
            marker_path = _safe_recovery_path(folder/'recovery-generation.json', state_root)
            if marker_path.exists():
                preserve('recovery-generation.json.original', marker_path.read_bytes())
            metadata = {'generation': generation, 'task_id': task_id, 'recorded_at': time.time(),
                        'state_status': state_status, 'reservation_status': res_status,
                        'record_sha256': records, 'developer_confirmed_restart': True,
                        'outcome': 'interrupted_no_acceptance'}
            orch.publish_bytes(archive/'recovery.json', json.dumps(metadata, indent=2).encode('utf-8'), durable=True)
            # Commit evidence invalidation before restoring any usable stage.
            orch.publish_bytes(marker_path, json.dumps(metadata, indent=2).encode('utf-8'), durable=True)
            if interrupted_build is not None:
                orch.put(folder/'build.json', interrupted_build)
            if rebuilt is not None:
                orch.put(state_path, rebuilt, repair_corrupt=True)
            if res_status == 'corrupt':
                reservation.unlink()
                orch.sync_parent(reservation)
            return {'status': 'ready', 'task_id': task_id, 'recovered': True,
                    'task_stage': (rebuilt or state).get('stage'),
                    'archive': archive.relative_to(root).as_posix(),
                    'note': 'Original bytes preserved; no verification accepted. Review and rerun current gates or resume the same task.'}


def _legacy_feedback_worker_visible(root):
    """Check exact old worker entry points in this Linux workspace, not names alone."""
    proc = Path('/proc')
    if not proc.is_dir():
        return True
    scripts = {runtime_script('hook_worker.py'), runtime_script('eng.py')} if central_mode() else {root/'.agentic/hook_worker.py', root/'.agentic/eng.py'}
    for entry in proc.iterdir():
        if not entry.name.isdigit() or int(entry.name) == os.getpid():
            continue
        try:
            if entry.stat().st_uid != os.getuid():
                continue
            if process_state({'pid':int(entry.name)}) == 'dead':
                continue
            argv = (entry/'cmdline').read_bytes().split(b'\0')
            for argument in argv[1:]:
                candidate = Path(os.fsdecode(argument))
                if candidate.name not in ('hook_worker.py', 'eng.py'):
                    continue
                if not candidate.is_absolute():
                    candidate = (entry/'cwd').resolve(strict=True)/candidate
                if candidate.resolve() in scripts:
                    return True
        except (FileNotFoundError, ProcessLookupError):
            continue
        except OSError:
            return True
    return False


@contextmanager
def feedback_worker_guard(root):
    """Portable kernel lease; the OS releases it automatically on crash.

    Use the same guard from the hook worker, activation and uninstall checks.
    """
    from platform_compat import file_lock
    root=Path(root).resolve()
    local=project_state(root)/'local/native-hooks'
    local.mkdir(parents=True,exist_ok=True)
    old=local/'worker-lock'
    try:
        with file_lock(local/'feedback-worker.lock',nonblocking=True):
            if old.exists() or old.is_symlink():
                if old.is_symlink() or not old.is_dir() or any(old.iterdir()) or _legacy_feedback_worker_visible(root):
                    yield False
                    return
                old.rmdir()
            yield True
    except BlockingIOError:
        yield False


def feedback_worker_busy(root, *, settle=False):
    """Only settle feedback while this invocation holds the kernel lease."""
    with feedback_worker_guard(root) as acquired:
        if acquired and settle:
            recover_feedback_items(root)
        return not acquired


def recover_feedback_items(root):
    """Quarantine interrupted fallback feedback; don't repeat possible partial edits.

    Call only while owning the feedback lease and with no live native sessions.
    Preserve the original JSON evidence in the blocked queue.
    """
    import orchestration as orch
    local = project_state(root)/'local/native-hooks'
    for item in (local/'queue').glob('*.processing'):
        if item.is_symlink() or not item.is_file():
            continue
        # Atomically record evidence before removing the interrupted queue entry.
        target = local/'blocked'/item.with_suffix('.json').name
        if not target.exists():
            original = orch.read_record(item)
            if not original:
                continue  # Never discard malformed evidence.
            orch.put(target, {**original, 'error':'Feedback worker interrupted; inspect partial work before retrying', 'interrupted':True})
        item.unlink()

def _store(root):
    return project_state(root)/'local/runtime-incidents'


def record_internal_error(root, operation, exc, *, task_id=None):
    """Escalate demonstrable implementation exceptions, not external failures.

    Keep exception type and toolkit stack locations, not exception text, input
    payloads, secrets, or arbitrary tracebacks. Deduplication prevents repair loops.
    """
    if not isinstance(exc, (AssertionError, AttributeError, IndexError, KeyError, NameError, TypeError, UnboundLocalError)):
        return None
    root = Path(root).resolve()
    from orchestration import put, read_record, mutation_guard
    frames = []
    runtime_root = Path(__file__).resolve().parent if central_mode() else root/'.agentic'
    for frame in traceback.extract_tb(exc.__traceback__):
        path = Path(frame.filename).resolve()
        if path.parent == runtime_root and path.suffix == '.py':
            frames.append(f'{path.name}:{frame.lineno}:{frame.name}')
    if not frames:
        return None
    # The build dimension permits a new incident after a genuine upgrade.
    manifest = read_record((runtime_manifest() if central_mode() else root/'.agentic/manifest.json'))
    signature = [manifest.get('build'), operation, type(exc).__name__, frames[-1]]
    key = 'incident-' + hashlib.sha256(json.dumps(signature).encode()).hexdigest()[:20]
    with mutation_guard(root):
        path = _store(root)/f'{key}.json'
        prior = read_record(path)
        case = {**prior, 'incident_id': key, 'operation': operation, 'exception_type': type(exc).__name__,
                'locations': frames[-6:], 'build': manifest.get('build'), 'occurrences': prior.get('occurrences', 0)+1,
                'first_seen_at': prior.get('first_seen_at', time.time()), 'last_seen_at': time.time(),
                'task_id': task_id or prior.get('task_id'), 'status': 'repair_required'}
        put(path, case)
    next_action = ('Preserve the incident and report engine defects for correction through a verified signed release; do not stage project-local toolkit changes.' if central_mode() else 'Lead: inspect toolkit source and reproduce the defect; stage_evolution with incident_id, regression and source review; validate and queue. Do not retry blindly or delegate toolkit repair to Builder.')
    return {**case, 'next_action': next_action}


def incidents(root):
    from orchestration import read_record
    root = Path(root)
    # A central installation has no project-local evolution candidate lifecycle.
    if central_mode():
        candidates = []
    else:
        from evolution import status
        candidates = status(root)['candidates']
    cases = []
    for path in sorted(_store(root).glob('incident-*.json')):
        if path.is_symlink():
            continue
        case = read_record(path)
        if not case:
            continue
        linked = [c for c in candidates if c.get('incident_id') == case['incident_id']]
        case['candidates'] = [{'id': c['id'], 'state': c['state']} for c in linked]
        if any(c['state'] == 'applied' and (c.get('applied_at') or 0) >= case['last_seen_at'] for c in linked):
            case['status'] = 'candidate_applied'
        elif any(c['state'] in ('staged', 'validated') for c in linked):
            case['status'] = 'candidate_in_progress'
        elif linked:
            case['status'] = 'repair_needs_review'
        cases.append(case)
    return cases


def claim_worker(root, folder, attempt):
    """The child cannot invoke a provider after its launch was superseded."""
    import os
    import socket
    import orchestration as orch
    from session_store import process_identity
    with orch.mutation_guard(root):
        launch = orch.read_record(folder/'worker-launch.json')
        state = orch.read_record(folder/'state.json')
        worker = orch.read_record(folder/'worker.json')
        if launch.get('attempt') != attempt or state.get('stage') != 'queued_for_builder':
            return False
        if worker.get('attempt') == attempt and worker.get('pid') != os.getpid():
            # On Windows the venv python.exe is a redirector: Popen records
            # its PID, but the interpreter that executes this script is its
            # direct child. Accept that relationship only for an unclaimed
            # reservation, with the recorded parent's birth identity intact.
            # Never transfer an already-claimed attempt or trust a reused PID.
            if not (os.name == 'nt' and not worker.get('claimed_at')
                    and worker.get('host') == socket.gethostname()
                    and worker.get('start_ticks')
                    and worker.get('pid') == os.getppid()
                    and process_state(worker) == 'live'):
                return False
        orch.put(folder/'worker.json', {'pid':os.getpid(), 'attempt':attempt,
                 'started_at':launch['started_at'], 'claimed_at':time.time(),
                 'host':socket.gethostname(), **process_identity(os.getpid())})
        return True
