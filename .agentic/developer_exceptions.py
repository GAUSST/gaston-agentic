"""Work the developer accepted without one of its checks.

Some checks cannot exist yet: a component library has no page to open, and a
small site may never get browser tests. Whether that is good enough is the
developer's decision. It is recorded with their own words, and every report
keeps naming the check that did not run.
"""
from __future__ import annotations

import json
from pathlib import Path
import time

from project_layout import project_state

RECORD='accepted-exceptions.json'
LABELS={'web_e2e':'Browser tests','api_integration':'Checks against the running application','native_unit':'Automated tests',
        'native_integration':'Server integration tests','backend_verify':'Java tests','flutter_tests':'Flutter tests',
        'flutter_analyze':'Flutter code analysis','mobile_e2e':'Tests on an Android device','web_verify':'Linting, types, unit tests and build'}

GONE='some tests no longer run'


def _read(path):
    try:
        if path.is_symlink():return {}
        data=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError):return {}
    return data if isinstance(data,dict) else {}


def _project_file(folder):
    return project_state(folder.parent.parent.parent)/'local'/RECORD


def identify(plan,name):
    """Gate names are numbered in discovery order, so remember the project instead."""
    base,_,rest=name.partition(':')
    project=rest.partition(' (')[0] or next((c.get('cwd','.') for c in plan.get('selected_checks',[]) if c.get('name')==name),'')
    return base.split('__',1)[0]+':'+project


def describe(plan,name):
    base,_,project=identify(plan,name).partition(':')
    return LABELS.get(base,base)+(' for '+('this project' if project=='.' else project) if project else '')


def outstanding(summary):
    """Every gate that holds this work back, with its state."""
    states={name:'not set up' for name in summary.get('missing_configured_gates',[])}
    for name in summary.get('unverified_planned_gates',[]):states.setdefault(name,'did not run')
    for name in summary.get('blocked_gates',[]):
        gone=summary.get('test_comparison',{}).get(name,{}).get('unexplained_count')
        if states.get(name)!='not set up':states[name]=GONE if gone else 'could not finish'
    for name in summary.get('failed_gates',[]):states[name]='failed'
    return states


def failing_tests(evidence,plan,name):
    """The tests that fail in the current run of this gate, when they are known by name."""
    from acceptance_audit import GATE_TYPES
    base,_,project=identify(plan,name).partition(':')
    for entry in reversed(evidence):
        if GATE_TYPES.get(entry.get('kind'))!=base or entry.get('result')!='fail':continue
        if ((entry.get('parameters') or {}).get('project') or (entry.get('evidence') or {}).get('project') or project)!=project:continue
        comparison=(entry.get('evidence') or {}).get('comparison') or {}
        counts=comparison.get('counts',{})
        names=comparison.get('new_failures',[])+comparison.get('already_failing',[])+comparison.get('failing_tests',[])
        total=sum(counts.get(key,0) for key in ('new_failures','already_failing','failing_tests')) if counts else len(names)
        return names if names and len(names)==total else None
    return None


def record(folder,plan,summary,evidence,names,*,reason,developer_message,always):
    import acceptance_audit,orchestration as orch
    states=outstanding(summary)
    entries={}
    for name in names:
        entry={'state':states[name],'label':describe(plan,name),'reason':reason,'developer_message':developer_message,'recorded_at':time.time()}
        if states[name]=='failed':
            tests=failing_tests(evidence,plan,name)
            entry.update({'failing_tests':tests} if tests else {'revision':acceptance_audit.revision_fingerprint(folder)})
        elif states[name]==GONE:entry['revision']=acceptance_audit.revision_fingerprint(folder)
        entries[identify(plan,name)]=entry
    orch.put(folder/RECORD,{**_read(folder/RECORD),**entries})
    if always:
        standing={key:value for key,value in entries.items() if value['state']=='not set up'}
        if standing:orch.put(_project_file(folder),{**_read(_project_file(folder)),**standing})
    return entries


def forget(folder,plan,names):
    import orchestration as orch
    for path in (folder/RECORD,_project_file(folder)):
        rows=_read(path)
        kept={k:v for k,v in rows.items() if k not in {identify(plan,n) for n in names}}
        if kept!=rows:orch.put(path,kept)


def valid(folder,plan,summary,evidence):
    """The decisions that still describe what the developer was shown."""
    import acceptance_audit
    task=_read(folder/RECORD);standing=_read(_project_file(folder));accepted={}
    for name,state in outstanding(summary).items():
        key=identify(plan,name)
        entry=task.get(key) or (standing.get(key) if state=='not set up' else None)
        if not isinstance(entry,dict):continue
        # A later failure or a test that disappears is news. It needs its own decision.
        if state in ('failed',GONE) and entry.get('state')!=state:continue
        if state==GONE and entry.get('revision')!=acceptance_audit.revision_fingerprint(folder):continue
        if state=='failed':
            now=failing_tests(evidence,plan,name)
            if entry.get('failing_tests'):
                if not now or set(now)-set(entry['failing_tests']):continue
            elif entry.get('revision')!=acceptance_audit.revision_fingerprint(folder):continue
        accepted[name]={'label':entry.get('label'),'state':state,'reason':entry.get('reason'),
                        'scope':'task' if key in task else 'project'}
    return accepted
