"""Evidence-linked acceptance coverage across project components.

A unit test pass is not an API/mobile/web acceptance pass. Each check must
have real trusted runner output recorded by Gaston's restricted verifier.
"""
from __future__ import annotations
from project_layout import project_root, project_state, project_state_name, runtime_script, runtime_manifest, central_mode
from pathlib import Path
import json
import os
import time
import secrets
import hashlib

GATE_TYPES={'native_unit':'native_unit','native_integration':'native_integration','backend':'backend_verify','api':'api_integration',
            'web':'web_e2e','web_verify':'web_verify','mobile':'mobile_e2e','flutter_tests':'flutter_tests','flutter_analyze':'flutter_analyze'}


def read(folder: Path) -> list[dict]:
    path=folder/'acceptance-evidence.json'
    try:record=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError):return []
    return record if isinstance(record,list) else []


def review_only_document(name):
    """Classify ordinary prose only. Specs/contracts and build inputs stay material."""
    p=Path(name)
    if p.is_absolute() or '..' in p.parts or 'docs' not in p.parts[:-1] or p.suffix.lower() not in ('.md','.rst'):return False
    return not any(word in p.stem.lower() for word in ('spec','requirement','contract','openapi','swagger','acceptance','policy','checkpoint','schema'))


def specification_documents(folder):
    from task_runtime import read_record
    import re
    task=read_record(folder/'task.json');tasks=[task]
    for tid in task.get('source_tasks',[]):
        if isinstance(tid,str) and re.fullmatch(r'[a-z0-9-]{8,120}',tid):
            source=folder.parent/tid
            if not source.is_symlink():tasks.append(read_record(source/'task.json'))
    return {x.get('original_path') for t in tasks for x in t.get('specifications',[]) if isinstance(x,dict)}


def declared_review_documents(folder):
    """Exact paths attested by Lead as unrelated to executable behavior."""
    from task_runtime import read_record
    task=read_record(folder/'task.json');specs=specification_documents(folder)
    return frozenset(x for x in task.get('review_only_documents',[]) if isinstance(x,str) and review_only_document(x) and x not in specs)


def revision_fingerprint(folder: Path, *, review_only=False, input_hashes=None) -> str | None:
    """Bind evidence to actual task source/deletions, not just a running task ID."""
    if folder.parent.name!='runs' or folder.parent.parent.name!=project_state_name():return None
    import workspace_git
    root=folder.parent.parent.parent.resolve()
    try:build=json.loads((folder/'build.json').read_text(encoding='utf8'))
    except (OSError,ValueError):return None
    paths=build.get('changed_files',[])
    if not isinstance(paths,list):return None
    # Lead-authored tests and takeover edits invalidate earlier evidence too.
    from orchestration import lead_paths
    paths=list(set(paths)|lead_paths(folder))
    prose=declared_review_documents(folder) if review_only else frozenset()
    sha=hashlib.sha256(b'gaston-runtime-revision-v1\0' if review_only else b'')
    generation_path = folder/'recovery-generation.json'
    if generation_path.exists() or generation_path.is_symlink():
        import re
        if generation_path.is_symlink():
            return None
        try:
            generation = json.loads(generation_path.read_text(encoding='utf-8'))['generation']
        except (OSError, ValueError, TypeError, KeyError):
            return None
        if not isinstance(generation, str) or not re.fullmatch(r'[0-9a-f]{32}', generation):
            return None
        # Recovery never reuses the old acceptance or integrated-review generation.
        sha.update(b'gaston-recovered\0' + generation.encode('ascii') + b'\0')
    if review_only:
        # Changes in classification never retroactively make old evidence reusable.
        sha.update(json.dumps(sorted(prose)).encode()+b'\0')
    for name in sorted({p.replace('\\','/') for p in paths if isinstance(p,str)}):
        part=hashlib.sha256()
        def add(data):
            sha.update(data)
            if input_hashes is not None:part.update(data)
        path=root/name
        if Path(name).is_absolute() or '..' in Path(name).parts or not path.parent.resolve().is_relative_to(root):return None
        if review_only and name in prose and not path.is_dir():continue
        add(name.encode('utf8'));add(b'\0')
        if path.is_symlink():
            # The link is the changed source. Its target is bound too when it is
            # another workspace file; content outside is never read.
            try:
                add(b'<symlink>'+os.fsencode(os.readlink(path)))
                target=path.resolve()
                if target.is_relative_to(root) and target.is_file():add(b'\0'+target.read_bytes())
            except (OSError,RuntimeError):return None
        elif not path.exists():add(b'<deleted>')
        elif path.is_file():
            try:
                with path.open('rb') as f:
                    for chunk in iter(lambda:f.read(1024*1024),b''):add(chunk)
            except OSError:return None
        elif path.is_dir():
            # Builder reports may include new directories in changed_files.
            # Bind the review to *every* contained file so adding a new source
            # invalidates evidence just as editing an existing file does.
            add(b'<directory>\0')
            try:
                for child in workspace_git.tree_entries(path,root):
                    child_name=child.relative_to(root).as_posix()
                    add(child_name.encode('utf8'));add(b'\0')
                    if child.is_symlink() or not child.resolve().is_relative_to(root):return None
                    if child.is_dir():add(b'<directory>')
                    elif child.is_file():
                        with child.open('rb') as f:
                            for chunk in iter(lambda:f.read(1024*1024),b''):add(chunk)
                    else:return None
                    add(b'\0')
            except OSError:return None
        else:return None
        add(b'\0')
        if input_hashes is not None:input_hashes[name]=part.hexdigest()
    return sha.hexdigest()


def client_impact_signature(folder: Path, cfg: dict) -> dict | None:
    """Bind a semantic non-impact review to the inspected workspace and task revision."""
    import workspace_checks, workspace_git
    root=folder.parent.parent.parent.resolve()
    try:
        current,_=workspace_checks.refresh(root,cfg)
        revision=revision_fingerprint(folder)
        workspace=workspace_git.fingerprint(root,current.get('project'))
    except (OSError,ValueError,RuntimeError,TypeError):
        return None
    if not revision or not workspace:return None
    return {'revision':revision,'workspace':workspace}


def current_client_review(folder: Path, cfg: dict) -> dict:
    from task_runtime import read_record
    path=folder/'client-impact-review.json'
    if path.is_symlink():return {}
    record=read_record(path)
    clients=record.get('clients',{});focused=record.get('focused_checks',{})
    if not isinstance(clients,dict) or not isinstance(focused,dict) or not (clients or focused):return {}
    signature=client_impact_signature(folder,cfg)
    return record if signature and signature==record.get('signature') else {}


def current_unaffected_clients(folder: Path, cfg: dict) -> dict:
    return current_client_review(folder,cfg).get('clients',{})


def record(folder: Path, kind: str, outcome: dict, *, parameters: dict | None=None, reused_from: dict | None=None) -> dict:
    if kind not in GATE_TYPES:raise ValueError('Unsupported acceptance type')
    if not isinstance(outcome,dict) or outcome.get('status') not in ('pass','fail','blocked'):
        raise ValueError('Real verification-tool outcome required')
    inputs={}
    fingerprint=revision_fingerprint(folder,input_hashes=inputs)
    entry={'id':secrets.token_hex(8),'recorded_at':time.time(),
           'kind':kind,'gate':GATE_TYPES[kind],
           'result':outcome['status'],'parameters':parameters or {},
           'evidence':outcome,'revision_fingerprint':fingerprint,
           **({'revision_inputs':inputs} if fingerprint and len(inputs)<=512 else {}),
           **({'reused_from':reused_from} if reused_from else {}),
           **({'runtime_revision_fingerprint':revision_fingerprint(folder,review_only=True)} if kind=='backend' else {})}
    if outcome.get('outcomes_file'):
        import before_after
        before_after.keep_outcomes(folder.parent.parent.parent,folder,outcome)
    path=folder/'acceptance-evidence.json'
    existing=read(folder)
    existing.append(entry)
    path.write_text(json.dumps(existing,indent=2,ensure_ascii=False)+'\n',encoding='utf8')
    return entry


def changed_inputs(before, after):
    """Report changed explicit task paths; directories are aggregate hashes."""
    if not isinstance(before,dict) or not isinstance(after,dict):return []
    return sorted(p for p in set(before)|set(after) if before.get(p)!=after.get(p))[:40]


def expired_checks(folder, current_rows):
    """Explain stale gate evidence without reclassifying or accepting it."""
    current_ids={row.get('id') for row in current_rows}
    latest={}
    for row in read(folder):
        if isinstance(row,dict) and row.get('kind') in GATE_TYPES:
            params=row.get('parameters') or {}
            latest[(row['kind'],str(params.get('project')),str(params.get('test_filter')),
                    str(params.get('browser_project')),str(params.get('local_check')))]=row
    stale=[row for row in latest.values() if row.get('id') not in current_ids]
    if not stale:return []
    from task_runtime import read_record
    worker=read_record(folder/'worker.json')
    finished=read_record(folder/'worker-finished.json').get('finished_at')
    boundary=max((float(x) for x in (worker.get('started_at'),finished) if isinstance(x,(int,float))),default=0)
    inputs={}
    fingerprint=revision_fingerprint(folder,input_hashes=inputs)
    out=[]
    for row in stale:
        params=row.get('parameters') or {}
        detail={'kind':row['kind'],'check_id':row.get('id'),'project':params.get('project'),
                **{k:params[k] for k in ('test_filter','browser_project','local_check') if params.get(k) is not None}}
        stamp=row.get('recorded_at')
        if isinstance(stamp,(int,float)) and stamp<boundary:
            detail['reason']='newer_builder_attempt'
        elif fingerprint is None:
            detail['reason']='task_inputs_unverifiable'
        elif row.get('revision_fingerprint')!=fingerprint:
            detail['reason']='task_inputs_changed'
            if isinstance(row.get('revision_inputs'),dict):
                detail['changed_inputs']=changed_inputs(row['revision_inputs'],inputs)
        else:
            detail['reason']='verification_scope_changed_or_evidence_unverifiable'
        out.append(detail)
    return out[:20]


def scoped_test_result(check, evidence):
    """Each reviewed selection needs current real evidence; a full run covers all.
    A failed full suite is not repaired by a passing subset.
    """
    selections=check.get('test_selections') or [{}]
    required={(s.get('test_filter'),s.get('browser_project'),s.get('local_check')):None for s in selections}
    outstanding={}
    for entry in evidence:
        params=entry.get('parameters') or {}
        key=(params.get('test_filter'),params.get('browser_project'),params.get('local_check'))
        status=entry.get('result')
        if status not in ('pass','fail','blocked'):continue
        if key==(None,None,None):
            outstanding.clear()
            for selection in required:required[selection]=status
        elif key in required:
            required[key]=status
        if status=='pass':outstanding.pop(key,None)
        else:outstanding[key]=status
    missing=[{'test_filter':k[0],'browser_project':k[1],**({'local_check':k[2]} if k[2] is not None else {}),'status':v or 'missing'}
             for k,v in required.items() if v!='pass']
    if 'fail' in outstanding.values():status='fail'
    elif 'blocked' in required.values():status='blocked'
    elif missing:status='incomplete'
    else:status='pass'
    return status,missing


def summarize(plan: dict, evidence: list[dict]) -> dict:
    planned={c.get('name') for c in plan.get('selected_checks',[]) if isinstance(c,dict)}
    missing=set(plan.get('missing_gates',[]))
    latest={};compared={};scoped_evidence={};unverified_selections={}
    checked=[c for c in plan.get('selected_checks',[]) if isinstance(c,dict)]
    for e in evidence:
        if not isinstance(e,dict) or e.get('gate') not in GATE_TYPES.values():continue
        gate=e['gate']
        # Multi-repository workspaces number discovered gate names. A pass for
        # backend A must never be counted as a pass for backend B.
        target=(e.get('parameters') or {}).get('project') or (e.get('evidence') or {}).get('project')
        if target:
            match=[c.get('name') for c in checked if
                   (c.get('name')==gate or str(c.get('name','')).startswith(gate+'__'))
                   and c.get('cwd','.')==target]
            if len(match)==1:gate=match[0]
            elif checked:continue
        elif any(c.get('name')==gate and c.get('cwd','.')!='.' for c in checked):
            continue
        if gate not in planned and planned:
            # Unknown execution evidence does not satisfy a different gate.
            continue
        if gate.startswith('api_integration') and plan.get('managed_api_gates') and gate in plan['managed_api_gates'] and e.get('result')=='pass' and not (e.get('evidence') or {}).get('managed_application'):
            continue
        check=next((c for c in checked if c.get('name')==gate),{})
        if gate.startswith(('native_unit','native_integration')) and e.get('result')=='pass':
            contract=check.get('native_contract') or {}
            params=e.get('parameters') or {}; receipt=e.get('evidence') or {}
            if (not contract or params.get('native_command')!=contract.get('argv') or
                    params.get('native_reports')!=contract.get('reports') or
                    params.get('native_timeout')!=contract.get('timeout_seconds') or
                    params.get('test_filter') is not None or receipt.get('network_enforced') is not True
                    or receipt.get('native_tests') is not True
                    or (receipt.get('failures')!=0 and not (receipt.get('comparison') or {}).get('only_known_failures'))
                    or type(receipt.get('tests')) is not int or type(receipt.get('skipped')) is not int
                    or not 0<=receipt['skipped']<receipt['tests']):
                continue
        comparison=(e.get('evidence') or {}).get('comparison')
        if comparison:compared[gate]=comparison
        if gate.startswith(('web_e2e','web_verify')) or check.get('test_selections'):
            scoped_evidence.setdefault(gate,[]).append(e)
            continue
        if gate in plan.get('full_backend_gates',[]) and e.get('result')=='pass' and (e.get('parameters') or {}).get('test_filter') is not None:
            continue
        latest[gate]=e.get('result')
    for check in checked:
        gate=check.get('name','')
        if gate.startswith(('web_e2e','web_verify')) or check.get('test_selections'):
            status,unverified=scoped_test_result(check,scoped_evidence.get(gate,[]))
            if scoped_evidence.get(gate):latest[gate]=status
            if unverified:unverified_selections[gate]=unverified
    # The developer decided about these. They are named in the result, never counted as passed.
    accepted=plan.get('accepted_exceptions') or {}
    missing-=set(accepted)
    unexecuted=sorted(name for name in planned if latest.get(name)!='pass' and name not in accepted)
    failed=sorted(name for name,status in latest.items() if status=='fail' and name not in accepted)
    blocked=sorted(name for name,status in latest.items() if status=='blocked' and name not in accepted)
    gaps=sorted(missing)
    document_only=plan.get('document_review_only') is True and not planned and not gaps
    status=('fail' if failed else 'incomplete' if (gaps or unexecuted or blocked or (not planned and not document_only and not accepted))
            else 'pass')
    return {'status':status,'coverage':('documentation_only' if document_only else 'accepted_with_exceptions' if accepted else 'complete') if status=='pass' else 'partial',
            'planned_gates':sorted(planned),'observed_gates':latest,
            'unverified_planned_gates':unexecuted,'missing_configured_gates':gaps,
            'failed_gates':failed,'blocked_gates':blocked,'advisory_unconfigured_gates':plan.get('advisory_gaps',[]),'full_backend_gates':plan.get('full_backend_gates',[]),
            'excluded_client_checks':plan.get('excluded_client_checks',[]),
            'focused_checks':plan.get('focused_checks',{}),'unverified_test_selections':unverified_selections,
            **({'accepted_without':accepted} if accepted else {}),
            **({'test_comparison':compared} if compared else {}),
            'note':'Only real runner records count as passing checks. Other project components are not implicitly tested.'}


def assess(folder,plan):
    """Summarize the current evidence, including what the developer decided to accept."""
    import developer_exceptions
    rows=current(folder)
    summary=summarize(plan,rows)
    accepted=developer_exceptions.valid(folder,plan,summary,rows)
    if accepted:
        plan['accepted_exceptions']=accepted
        summary=summarize(plan,rows)
    steps=next_steps(plan,summary,Path(folder).resolve().parents[2])
    import before_after
    latest={}
    for row in rows:latest[(row.get('gate'),(row.get('parameters') or {}).get('project') or (row.get('evidence') or {}).get('project'))]=row
    for name in (*summary['failed_gates'],*summary['blocked_gates']):
        base,_,project=developer_exceptions.identify(plan,name).partition(':')
        row=latest.get((base,project)) or {}
        step=before_after.advice(row) or (row.get('evidence') or {}).get('reason')
        if step:steps.append({'gate':name,'why':step})
    if steps:summary['next_steps']=steps
    return rows,summary


def unresolved_failures(evidence):
    """A passing subset cannot conceal a current failed full suite or another subset."""
    failures={}
    for row in evidence:
        params=row.get('parameters') or {}
        group=(row.get('kind'),params.get('project') or (row.get('evidence') or {}).get('project'))
        selection=tuple(params.get(k) for k in ('test_filter','browser_project','local_check','relative_path'))
        key=group+selection
        if row.get('result')=='pass':
            if not any(selection):
                failures={k:v for k,v in failures.items() if k[:2]!=group}
            else:failures.pop(key,None)
        elif row.get('result')=='fail':
            failures[key]={'kind':group[0],'project':group[1],'check_id':row.get('id'),
                           **{k:params[k] for k in ('test_filter','browser_project','local_check','relative_path') if params.get(k) is not None}}
    return list(failures.values())


def next_steps(plan,summary,root=None):
    """How each check that is not set up can be completed, or decided on."""
    import developer_exceptions,native_stack
    steps=[]
    for name in summary.get('missing_configured_gates',[]):
        base,_,project=developer_exceptions.identify(plan,name).partition(':')
        prefix='' if project in ('','.') else project+'/'
        setup={'native_unit':f'Declare the test command in {prefix}gaston-native-tests.json: '+native_stack.FORMAT,
               'native_integration':f'Declare the server integration tests in {prefix}gaston-native-tests.json: '+native_stack.FORMAT,
               'web_e2e':'Add Playwright tests to '+(project or 'the web project')}.get(base,'Set up this check')
        if root is not None and base in native_stack.KINDS:setup=native_stack.problem(root,project or '.') or setup
        steps.append({'gate':name,'set_up':setup,'otherwise':'If that is not possible or not worth it here, ask the developer with accept_without_check.'})
    return steps


def pending_calls(task_id,plan,summary):
    """Return executable argument suggestions, never execute or grant permission."""
    kinds={gate:kind for kind,gate in GATE_TYPES.items()}
    missing=set(summary.get('unverified_planned_gates',[]))
    calls=[]
    for check in plan.get('selected_checks',[]):
        name=check.get('name','');kind=kinds.get(name.split('__',1)[0])
        if name not in missing or not kind:continue
        # Running the same files again cannot bring back tests that are gone.
        if summary.get('test_comparison',{}).get(name,{}).get('unexplained_count'):continue
        selections=summary.get('unverified_test_selections',{}).get(name) or check.get('test_selections') or [{}]
        for selection in selections:
            args={'task_id':task_id,'kind':kind,'project':check.get('cwd','.')}
            args.update({k:v for k,v in selection.items() if k in ('test_filter','browser_project','local_check') and v is not None})
            tool='run_task_acceptance_check_offline' if kind in ('backend','api') else 'run_task_acceptance_check'
            if kind in ('native_unit','native_integration'):
                contract=check.get('native_contract')
                if not contract:continue
                tool='run_native_project_tests'
                args.update(contract,full_suite=True)
            calls.append({'gate':name,'tool':tool,'arguments':args})
    return calls


def scoped_task_context(folder):
    """Do not carry evidence across changes to the actual task or recovery generation."""
    task=folder/'task.json';recovery=folder/'recovery-generation.json'
    if task.is_symlink() or recovery.exists() or recovery.is_symlink():return None
    try:return hashlib.sha256(task.read_bytes()).hexdigest()
    except OSError:return None


def unrelated_component_change(folder, entry, inputs, scopes):
    """Only known standalone component changes can preserve a scoped receipt.

    This is not semantic dependency analysis within a project. Root/shared
    changes, recovery, missing proof and all changes in a read scope expire it.
    """
    from verification_coordination import scope_for,overlaps
    import workspace_git
    params=entry.get('parameters') or {}
    context=scoped_task_context(folder)
    if not context or context!=params.get('scoped_task_context'):return False
    old=entry.get('revision_inputs')
    if not isinstance(old,dict) or len(old)>512 or len(inputs)>512:return False
    changed={p for p in set(old)|set(inputs) if old.get(p)!=inputs.get(p)}
    if not changed or overlaps(list(changed),list(scopes)):return False
    root=folder.parent.parent.parent.resolve()
    if set(scope_for(root,entry.get('kind'),params.get('project')))!=set(scopes):return False
    try:other=[repo for repo in workspace_git.repositories(root)
               if repo!=root and not any(repo==(root/s).resolve() for s in scopes)]
    except (OSError,ValueError,RuntimeError):return False
    return all(any((root/name).resolve().is_relative_to(repo) for repo in other) for name in changed)


def current(folder: Path) -> list[dict]:
    """Ignore all evidence from earlier Builder attempts, even successful ones."""
    import task_runtime
    worker=task_runtime.read_record(folder/'worker.json')
    finished=task_runtime.read_record(folder/'worker-finished.json').get('finished_at')
    started=worker.get('started_at')
    boundary=max((float(x) for x in (started,finished) if isinstance(x,(int,float))),default=0)
    inputs={}
    expected=revision_fingerprint(folder,input_hashes=inputs)
    if expected is None:return []
    runtime=revision_fingerprint(folder,review_only=True)
    rows=[];workspace=None;checked=False
    for e in read(folder):
        if not isinstance(e,dict) or not isinstance(e.get('recorded_at'),(int,float)) or e['recorded_at']<boundary:continue
        scoped=e.get('parameters',{}).get('verification_scope_fingerprints')
        if scoped is not None:
            from verification_coordination import fingerprints
            if not isinstance(scoped,dict) or fingerprints(folder.parent.parent.parent, list(scoped))!=scoped:continue
        if e.get('revision_fingerprint')==expected:rows.append(e);continue
        if scoped and unrelated_component_change(folder,e,inputs,scoped):
            rows.append(e);continue
        # Relaxed backend reuse only with a matching full non-document Git fingerprint.
        # No Git baseline, stale configuration or unclassified documents means rerun.
        if e.get('kind')!='backend' or runtime is None or e.get('runtime_revision_fingerprint')!=runtime or not e.get('parameters',{}).get('workspace_fingerprint'):continue
        if not checked:
            checked=True
            try:
                import workspace_git
                root=folder.parent.parent.parent
                project=task_runtime.read_record(project_state(root)/'config.json').get('project')
                workspace=workspace_git.fingerprint(root,project,review_documents=declared_review_documents(folder))
            except (OSError,ValueError,TypeError):pass
        if workspace and workspace==e['parameters']['workspace_fingerprint']:rows.append(e)
    import before_after
    return [before_after.judge(folder,row) for row in rows]
