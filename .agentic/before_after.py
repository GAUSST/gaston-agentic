"""Compare a project's tests before and after a task, one test at a time.

A complete run is remembered with the exact source it tested. The state before
a task comes from such a run, or from one made just before the Builder starts.
Acceptance can then name the tests that this work broke, leave alone the ones
that already failed, and ask about tests that stopped running.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import time

import native_test_runner
import result_formats
from project_layout import project_state

BEFORE='tests-before.json'
EXPLAINED='test-changes.json'
# Waiting longer than this before every piece of work costs more than it tells.
BUDGET_SECONDS=180
NOT_RECORDED='tests-not-recorded.json'
SHOWN=20
KINDS=('backend','native_unit','native_integration','web_verify')


def _read(path):
    try:
        if path.is_symlink():return {}
        data=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError):return {}
    return data if isinstance(data,dict) else {}


def _key(kind,project):return f'{kind}:{project}'


def _latest(root):return project_state(root)/'local/test-latest.json'


def _source(root):
    """Identity of the project files a run tested, or None if it cannot be established."""
    try:
        import eng,workspace_git
        project=eng.load_config().get('project')
        return workspace_git.fingerprint(root,project if isinstance(project,dict) else {})
    except (OSError,ValueError,RuntimeError,TypeError,SystemExit):return None


def complete(kind,parameters):
    """Only a whole suite says something about tests that did not run."""
    return kind in KINDS and parameters.get('test_filter') is None and parameters.get('local_check') is None


def access(result):
    """What a run could reach. Tests that need more than that fail for this reason alone."""
    return {name:bool(result.get(name+'_allowed')) for name in ('docker','network')}


def remember(root,kind,project,result,source):
    """Keep the last complete run of each project, so the next task need not repeat it."""
    import orchestration as orch
    name=result.get('outcomes_file')
    if not name or not source:return
    path=_latest(root)
    with orch.mutation_guard(root):  # Two Builders can get here at the same moment.
        rows=_read(path)
        rows[_key(kind,project)]={'outcomes_file':name,'source':source,'recorded_at':time.time(),'seconds':result.get('seconds'),'access':access(result)}
        orch.put(path,rows)


def _related(folder):
    """This task and those whose work it continues, checkpoint sources included."""
    import orchestration as orch
    task=_read(folder/'task.json')
    ids=[folder.name,*(x for x in task.get('source_tasks',[]) if isinstance(x,str))]
    if task.get('work_plan_id'):
        try:ids+=[item['task_id'] for item in orch.get_plan(folder.parent.parent.parent,task['work_plan_id'])['items'].values() if item.get('task_id')]
        except (OSError,ValueError,KeyError,TypeError):pass
    return [folder.parent/tid for tid in dict.fromkeys(ids) if re.fullmatch(r'[a-z0-9-]{8,120}',tid)]


def before(folder,kind,project):
    """The state before the first of these tasks changed anything."""
    rows=[row for related in _related(folder)
          if isinstance(row:=_read(related/BEFORE).get(_key(kind,project)),dict) and isinstance(row.get('outcomes'),dict)]
    return min(rows,key=lambda row:row.get('recorded_at',0),default=None)


def targets(root,scope):
    """Suites that test the files a task is expected to change."""
    import backend_runner,native_stack
    from verification_planner import _documentation_only
    root=Path(root)
    java=[row['path'] for row in backend_runner.discover(root)]
    native={row['path']:row for row in native_stack.tested_components(root)}
    folders={*java,*native}
    def owner(path):return max((f for f in folders if f=='.' or path==f or path.startswith(f+'/')),key=lambda f:0 if f=='.' else len(f),default=None)
    paths=[p.rstrip('/') for p in scope if isinstance(p,str) and not _documentation_only(p)]
    chosen={owner(p) for p in paths} | {f for f in folders for p in paths if f.startswith(p+'/') or p=='.'} if scope else folders
    found=[]
    for project in sorted(chosen-{None}):
        if project in java:found.append(('backend',project,None))
        if project in native:
            checks=native_stack.contracts(root,project,native[project]['technologies'])
            found+=[(kind,project,check) for kind,check in checks.items()]
    # What a project checks by itself: its web unit tests, linting, types and build.
    import project_checks,workspace_checks
    web=set(workspace_checks.web_projects(root))
    own={*web,*(f for f in folders if project_checks.applies(root,f))}
    def nearest(path):return max((f for f in {*own,*folders} if f=='.' or path==f or path.startswith(f+'/')),key=lambda f:0 if f=='.' else len(f),default=None)
    wanted=({nearest(p) for p in paths}|{f for f in own for p in paths if f.startswith(p+'/') or p=='.'})&own if scope else own
    from web_acceptance import local_scripts
    for project in sorted(wanted):
        if project_checks.applies(root,project) or project in web and local_scripts(root/project):found.append(('web_verify',project,None))
    return found


def _run(root,kind,project,check,seconds,docker):
    if kind=='backend':
        import backend_runner
        return backend_runner.run(root,project,goal='test',timeout=seconds,allow_docker=docker)
    if kind=='web_verify':
        import web_acceptance
        deadline=time.monotonic()+seconds
        def execute(argv,*,cwd,env,timeout):
            left=deadline-time.monotonic()
            if left<5:return {'exit_code':None,'reason':'no time left before the work starts'}
            return web_acceptance.execute_owned(argv,cwd=cwd,env=env,timeout=left,log_dir=project_state(root)/'local/verification-logs')
        result=web_acceptance.run_local(root,project,execute=execute)
        # Half a comparison would call old problems new.
        return result if result['status']!='blocked' else {**result,'outcomes_file':None}
    import network_isolation
    return network_isolation.run_worker('native_tests',root,project,
        options={'argv':check['argv'],'reports':check['reports'],'timeout_seconds':seconds},timeout=seconds+30,allow_docker=docker)


def capture(root,folder,*,run=True,budget=BUDGET_SECONDS,notify=None):
    """Record the tests as they are before a task starts. Never delays it for long.

    Returns what could not be recorded, in words for the Lead.
    """
    import orchestration as orch
    folder=Path(folder);saved=_read(folder/BEFORE);notes=[]
    latest=_read(_latest(root));source=None
    deadline=time.monotonic()+budget
    for kind,project,check in targets(root,_read(folder/'task.json').get('write_scope') or []):
        key=_key(kind,project)
        if key in saved or before(folder,kind,project):continue
        source=source or _source(root)
        known=latest.get(key) or {}
        outcomes=native_test_runner.load_outcomes(root,known.get('outcomes_file')) if source and known.get('source')==source else None
        reached=known.get('access') or {}
        if outcomes is None and run:
            left=int(deadline-time.monotonic())
            if left<10 or (known.get('seconds') or 0)>left:
                notes.append(f'{project}: its tests take longer than the {budget} seconds allowed before work starts')
                continue
            if notify:notify(project)
            started=time.monotonic()
            # A project whose checks last used Docker needs it to say anything.
            result=_run(root,kind,project,check,left,bool(reached.get('docker')))
            result['seconds']=round(time.monotonic()-started,1)
            outcomes=native_test_runner.load_outcomes(root,result.get('outcomes_file'))
            if outcomes is None:
                notes.append(f"{project}: {result.get('reason') or 'no test results'}")
                continue
            remember(root,kind,project,result,source)
            reached=access(result)
        if outcomes is None:
            notes.append(f'{project}: no run on the current files')
            continue
        saved[key]={'recorded_at':time.time(),'outcomes':outcomes,'access':reached}
        orch.put(folder/BEFORE,saved)
    if notes or (folder/NOT_RECORDED).is_file():orch.put(folder/NOT_RECORDED,{'reasons':notes})
    return notes


def not_recorded(folder):
    """What this work could not be compared with, for the developer."""
    return sorted({text for related in _related(folder) for text in _read(related/NOT_RECORDED).get('reasons',[]) if isinstance(text,str)})[:10]


def keep_outcomes(root,folder,result):
    """Store this check's test names with the task, before the shared copy is pruned."""
    import orchestration as orch
    outcomes=native_test_runner.load_outcomes(root,result.get('outcomes_file'))
    if outcomes is not None:orch.put(folder/'test-outcomes'/result['outcomes_file'],outcomes)


def judge(folder,entry):
    """Read a recorded check in the light of the tests before this work."""
    evidence=entry.get('evidence') or {}
    name=evidence.get('outcomes_file')
    if not isinstance(name,str) or Path(name).name!=name or entry.get('kind') not in KINDS:
        return entry
    parameters=entry.get('parameters') or {}
    after=_read(folder/'test-outcomes'/name)
    skipped=sorted(n for n,o in after.items() if o.get('skip') and not o.get('pass'))
    row=before(folder,entry['kind'],parameters.get('project') or evidence.get('project')) if after else None
    comparison={'compared':row is not None,'skipped':len(skipped),'skipped_tests':skipped[:SHOWN]}
    result=entry.get('result')
    if row:
        changes=result_formats.compare(row['outcomes'],after)
        if not complete(entry['kind'],parameters):changes['stopped_running']=[]
        gained=[name for name,allowed in access(evidence).items() if allowed and not (row.get('access') or {}).get(name)]
        if gained and changes['already_failing']:
            # They may only have failed because that run could not reach what they need.
            comparison['reached_only_now']=gained
            changes['failing_tests']=changes.pop('already_failing');changes['already_failing']=[]
        explained=_read(folder/EXPLAINED).get('tests',{})
        unexplained=[n for n in changes['stopped_running'] if n not in explained]
        comparison.update({k:v[:SHOWN] for k,v in changes.items() if v},
                          counts={k:len(v) for k,v in changes.items()},unexplained_tests=unexplained[:SHOWN],
                          unexplained_count=len(unexplained))
        if (result=='fail' and changes['already_failing'] and not changes['new_failures']
                and not evidence.get('broken_outside_tests') and (entry['kind']=='web_verify' or any(o.get('pass') for o in after.values()))):
            result='pass';comparison['only_known_failures']=True
        if result=='pass' and unexplained:result='blocked'
    else:
        failing=sorted(n for n,o in after.items() if o.get('fail'))
        if failing:comparison['failing_tests']=failing[:SHOWN]
    if comparison.get('only_known_failures'):evidence={k:v for k,v in evidence.items() if k!='reason'}
    # Keep what the command itself reported beside the judgement.
    return {**entry,'result':result,'evidence':{**evidence,'status':result,'comparison':comparison,
            **({'run_status':entry.get('result')} if result!=entry.get('result') else {})}}


def advice(entry):
    """What to do about a check that the comparison holds back."""
    evidence=entry.get('evidence') or {}
    comparison=evidence.get('comparison') or {}
    if entry.get('result')=='fail' and evidence.get('native_tests') and not any(evidence.get(x) for x in ('tests','failures','broken_outside_tests')):
        return 'The command stopped before any test ran. Read its output in evidence and correct the command or its setup.'
    if comparison.get('unexplained_count') and not comparison.get('new_failures'):
        return ('Some tests passed before this work and no longer run. Restore them, or record why each one is gone '
                'with explain_test_changes.')
    if comparison.get('new_failures'):return 'These tests did not fail before this work. Correct the cause.'
    if comparison.get('reached_only_now'):
        return ('The run from before this work had no '+' or '.join({'docker':'Docker','network':'Internet'}[x] for x in comparison['reached_only_now'])
                +', so these tests may already have failed or be new failures. Correct them, or let the developer decide with accept_without_check.')
    if entry.get('result')=='fail' and not comparison.get('compared'):
        return ('No run from before this work exists, so Gaston cannot tell whether these tests already failed. '
                'Correct them, or let the developer decide with accept_without_check.')
    return None


def explain(root,folder,tests,reason):
    """Record the Lead's reason for tests that were removed or renamed on purpose."""
    import orchestration as orch
    if not isinstance(reason,str) or not reason.strip() or len(reason)>2000:raise ValueError('Give the factual reason')
    if not isinstance(tests,list) or not 1<=len(tests)<=500 or any(not isinstance(x,str) or not x for x in tests):
        raise ValueError('Name the tests exactly as reported')
    import acceptance_audit
    known=set()
    for entry in acceptance_audit.read(folder):
        name=(entry.get('evidence') or {}).get('outcomes_file') if isinstance(entry,dict) else None
        if not isinstance(name,str) or Path(name).name!=name:continue
        row=before(folder,entry.get('kind'),(entry.get('parameters') or {}).get('project'))
        if row:known.update(result_formats.compare(row['outcomes'],_read(folder/'test-outcomes'/name))['stopped_running'])
    unknown=[x for x in tests if x not in known]
    if unknown:raise ValueError('Not a test that stopped running: '+', '.join(unknown[:5]))
    record=_read(folder/EXPLAINED);rows=record.get('tests',{})
    rows.update({x:reason.strip() for x in tests})
    orch.put(folder/EXPLAINED,{'tests':rows,'recorded_at':time.time()})
    return rows
