"""Hold work back until nothing is left open without somebody deciding so.

An agent can end a task with a list of risks, a TODO, a skipped test or a
"Known limits" section, and every check still passes. Those are found here and
each one must be finished, or named to the developer. The same rule makes a
correction leave a check behind, and links every requirement to its proof.
"""
from __future__ import annotations

from collections import Counter
import difflib
import hashlib
import os
from pathlib import Path
import re
import time

import orchestration as orch
from project_layout import project_state

BEFORE='completion-before.json'
RECORD='completion.json'
RESULTS=('done','fine','left_open')
DOCUMENTS=frozenset({'.md','.mdx','.rst','.adoc'})
MAX_FILE_BYTES=2_000_000
SCAN_SECONDS=20
SHOWN=60
# Added to a plan by Gaston. They repeat the goal that the other criteria describe.
WHOLE_GOAL=('Complete original authorized deliverable: ','Complete planned work item: ')

_COMMENT=re.compile(r'(?:^\s*(?:\*|--|;|<!--)|(?:^|\s)(?://|#|/\*|<!--|\{/\*))\s?(.*)$')
_TODO=re.compile(r'\b(?:TODO|FIXME|XXX|HACK)\b')
_SHORTCUT=re.compile(
    r"(?i)\b(?:for now|work-?around|quick fix|hacky|temporary (?:fix|hack|solution)|placeholder (?:until|for now)"
    r"|not production.ready|in a real (?:app|application|system|deployment|project|world)|in production,? (?:this|you|use|replace)"
    r"|pour l['’]instant|pour le moment|provisoire(?:ment)?|contournement|en production,? (?:il faudra|utiliser|remplacer))\b")
_STUB=re.compile(
    r"(?i)raise NotImplementedError|(?:Error|Exception)\(\s*['\"`](?:not (?:yet )?implemented|todo)|\btodo!\(|\bunimplemented!\(|\bTODO\(\s*[\"')]")
_SKIPPED=re.compile(
    r'\b(?:it|test|describe|context)\.(?:skip|only|fixme|todo)\b|\b(?:xit|xdescribe|xtest|fit|fdescribe)\(|@(?:Disabled|Ignore)\b'
    r'|@pytest\.mark\.(?:skip|skipif|xfail)\b|\bpytest\.skip\(|@unittest\.skip|\bt\.Skip(?:f|Now)?\(|\bmarkTest(?:Skipped|Incomplete)\(|#\[ignore')
_SWITCHED_OFF=re.compile(
    r'\beslint-disable|@ts-(?:ignore|nocheck|expect-error)\b|#\s*type:\s*ignore|#\s*noqa|@SuppressWarnings\b|//\s*nolint'
    r'|@phpstan-ignore|@psalm-suppress|rubocop:disable|//\s*ignore(?:_for_file)?:|biome-ignore|#\[allow\(')
_ASSERTION=re.compile(r'\bassert\w*\b|\bexpect\w*\s*[(.]|\bshould\b|\brequire\.\w+\(|\bverify\(|\bt\.(?:Error|Fatal)f?\(')
# Files that decide how strictly the project is checked.
_RULES=re.compile(r'(?:^|/)(?:package\.json|composer\.json|pyproject\.toml|setup\.cfg|tox\.ini|Makefile|\.?eslintrc[\w.]*|eslint\.config\.\w+|biome\.jsonc?|'
                  r'tsconfig[\w.-]*\.json|\.?ruff\.toml|\.?mypy\.ini|\.flake8|phpstan[\w.-]*|\.rubocop\.yml|analysis_options\.yaml|(?:vite|vitest|jest|playwright)\.config\.\w+|\.github/workflows/[^/]+\.ya?ml)$')
_LOOSER=re.compile(
    r'''["']off["']|["'][\w@/-]+["']\s*:\s*(?:0\s*,?\s*$|\[\s*0\b)|"(?:strict\w*|no(?:Implicit|Unchecked|Unused|Fallthrough|Property)\w+)"\s*:\s*false|\|\|\s*(?:true|exit 0)\b|continue-on-error:\s*true|passWithNoTests'''
    r'''|ignore_errors\s*=\s*true|ignore_missing_imports\s*=\s*true|ignoreErrors|ignoreBuildErrors\s*:\s*true|ignoreDuringBuilds\s*:\s*true|\bEnabled:\s*false|:\s*ignore\s*$''',re.I)
_LIMITS=re.compile(
    r"(?i)\b(?:known (?:limits?|limitations?|issues?|gaps?|problems?)|limitations?|not (?:yet )?(?:implemented|supported|done|covered|tested)"
    r"|(?:still )?(?:doesn['’]t|does not) work|future work|remaining (?:work|risks?)|to ?do|limites?|restrictions connues|reste à faire|à faire|non (?:implémenté|testé|couvert)\w*|manques?|lacunes?)\b")
# Files whose whole purpose is to list what was not done.
_LIMIT_FILE=re.compile(r"(?i)(?:^|[_ -])(?:limitations?|known[_ -]issues?|gaps?|manques?|lacunes?|unreachable|not[_ -]done|todo)(?:$|[_ -])")
_NOTHING=re.compile(r"(?i)^\W*(?:none|nothing|n/?a|no (?:known|remaining|open|material|outstanding)\b[^.]*|aucun\w*[^.]*)\W*$")
_USUAL_DOCUMENTS=frozenset({'readme','changelog','changes','license','licence','contributing','security','code_of_conduct','credits','notice','skill'})

WHAT={
    'builder_remark':'The Builder left this open.',
    'unfinished_code':'Unfinished code.',
    'skipped_test':'A test that does not run.',
    'switched_off_check':'A type or lint check that was switched off.',
    'looser_rules':'A setting that makes the checks of this project less strict.',
    'weaker_test':'A test file that checks less than before.',
    'no_checks':'New code that no lint or type rule looks at.',
    'shortcut_comment':'A comment that excuses a shortcut.',
    'stated_limit':'A document describes this limit instead of removing it.',
    'new_document':'A new document that the request does not name.',
    'correction':'A correction that needs a lasting check.',
    'app_problem':'Found by using the application.',
    'saving_not_tried':'Using the application never saved, changed or deleted anything.',
    'not_explored':'Nobody has used the application since its last change.',
}
HOW=('Settle every point with open_points={id:{result,note,proof}}. First have the work finished: a point found in a file disappears once the '
     'file is corrected. result=done needs proof. result=fine means there is nothing to finish; note says why, for a correction why no '
     'test, type, lint rule or design change can catch it. result=left_open keeps a real gap; Gaston has you name it to the developer. '
     'Never leave open what the developer asked for or what you or the Builder can do now. proof is "path::exact text in that file", such '
     'as a test file and its test name, or the name of a test that passed.')


def _identity(kind,where,text):
    return hashlib.sha256('\0'.join((kind,where,' '.join(text.split()))).encode('utf-8','replace')).hexdigest()[:10]


def _point(kind,where,text):
    text=' '.join(text.split())
    return {'id':_identity(kind,where,text),'kind':kind,'where':where,'text':text[:400]+('...' if len(text)>400 else '')}


def _text(path):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size>MAX_FILE_BYTES:return ''
        return path.read_text(encoding='utf-8',errors='replace')
    except OSError:return ''


def _code_points(name,text):
    for line in text.splitlines():
        if len(line)>2000:continue  # Generated or minified.
        comment=_COMMENT.search(line)
        remark=comment.group(1) if comment else ''
        if _SKIPPED.search(line):kind='skipped_test'
        elif _SWITCHED_OFF.search(line):kind='switched_off_check'
        elif _STUB.search(line) or _TODO.search(remark):kind='unfinished_code'
        elif _SHORTCUT.search(remark):kind='shortcut_comment'
        else:continue
        yield _point(kind,name,line)


def _limit_points(name,text):
    """Every statement below a heading such as "Known limits"."""
    whole=bool(_LIMIT_FILE.search(Path(name).stem));level=int(whole);block=[];fenced=False
    def flush():
        value=' '.join(block).strip();block.clear()
        return [_point('stated_limit',name,value)] if value and not _NOTHING.match(value) else []
    for line in [*text.splitlines(),'']:
        if line.lstrip().startswith(('```','~~~')):fenced=not fenced
        heading=None if fenced else re.match(r'(#{1,6}|={1,6})\s+(.*)',line)
        if heading:
            yield from flush()
            depth=len(heading.group(1))
            if whole or level and depth>level:continue
            level=depth if _LIMITS.search(heading.group(2)) else 0
        elif level:
            if not line.strip() or re.match(r'\s*(?:[-*+]|\d+[.)])\s+',line):yield from flush()
            if line.strip():block.append(line.strip())
    yield from flush()


def points_in(name,text):
    from code_quality import is_source
    if _RULES.search(name):
        rules=[_point('looser_rules',name,line) for line in text.splitlines() if len(line)<2000 and _LOOSER.search(line)
               and not _COMMENT.match(line)]
        return rules+(list(_code_points(name,text)) if is_source(name) else [])
    if Path(name).suffix.lower() in DOCUMENTS:return list(_limit_points(name,text))
    return list(_code_points(name,text)) if is_source(name) else []


def project_files(root,everything=False):
    """Source and documents of the project, or all of its files, without packages, output and private state."""
    import workspace_snapshot
    from code_quality import is_source
    from stack_inventory import is_dependency_copy
    deadline=time.monotonic()+SCAN_SECONDS
    for current,dirs,names in os.walk(root,followlinks=False):
        here=Path(current);inside=here.relative_to(root)
        dirs[:]=[d for d in sorted(dirs) if d not in ('vendor','third_party') and not (here/d).is_symlink()
                 and not workspace_snapshot.excluded((inside/d).as_posix())]
        if here!=root and is_dependency_copy(here,dirs,names):
            dirs[:]=[];continue
        for name in names:
            relative=(inside/name).as_posix()
            if not workspace_snapshot.excluded(relative) and (everything or _RULES.search(relative) or is_source(name) or Path(name).suffix.lower() in DOCUMENTS):yield relative
        if time.monotonic()>deadline:raise TimeoutError


def remember(root,folder):
    """Record what was already open, so that a task only answers for its own work."""
    root=Path(root).resolve();known={};names=[];complete=True;assertions={}
    try:
        for name in project_files(root):
            names.append(name);text=_text(root/name)
            if is_test(name):assertions[name]=len(_ASSERTION.findall(text))
            found=Counter(p['id'] for p in points_in(name,text))
            if found:known[name]=dict(found)
    except (OSError,TimeoutError):complete=False
    import web_explorer
    orch.put(Path(folder)/BEFORE,{'recorded_at':time.time(),'complete':complete,'points':known,'files':names,'assertions':assertions,'app_problems':web_explorer.known_problems(root)})


def _tasks(folder):
    """This task, or the slices that a combined acceptance covers."""
    task=orch.read_record(folder/'task.json')
    result=[folder]
    if task.get('checkpoint_acceptance'):
        for tid in task.get('source_tasks',[]):
            if isinstance(tid,str) and re.fullmatch(r'[a-z0-9-]{8,120}',tid) and tid!=folder.name:
                if orch.read_record(folder.parent/tid/'state.json').get('stage') not in ('superseded','abandoned'):result.append(folder.parent/tid)
    return result


def _before(tasks):
    rows=[row for t in tasks if (row:=orch.read_record(t/BEFORE))]
    return min(rows,key=lambda row:row.get('recorded_at',0),default=None)


def required(folder):
    """Tasks that started under an earlier release keep the rules they started with."""
    return _before(_tasks(Path(folder))) is not None


def _requested_text(root,tasks):
    parts=[]
    for folder in tasks:
        task=orch.read_record(folder/'task.json')
        parts+=[task.get('goal'),task.get('planned_goal'),*(task.get('acceptance_criteria') or [])]
        parts+=[_text(root/x['snapshot_path']) for x in task.get('specifications',[]) if isinstance(x,dict) and isinstance(x.get('snapshot_path'),str)]
        try:parts.append(orch.get_plan(root,task['work_plan_id'])['goal'])
        except (OSError,ValueError,KeyError,TypeError):pass
    return '\n'.join(p for p in parts if isinstance(p,str)).casefold()


def _changed(folder):
    return sorted({p for p in orch.read_record(folder/'build.json').get('changed_files',[]) if isinstance(p,str)}|orch.lead_paths(folder))


def _file_points(root,folder,tasks,before):
    known=before.get('points',{});files=set(before.get('files',[]));asked=None;found=[]
    for name in _changed(folder):
        path=root/name
        if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root):continue
        # After an incomplete scan nobody can tell old from new in an unseen file.
        if not before.get('complete') and name not in files:continue
        left=Counter(known.get(name,{}));text=_text(path)
        had=before.get('assertions',{}).get(name,0);has=len(_ASSERTION.findall(text)) if had else 0
        if has<had:found.append(_point('weaker_test',name,f'{had} assertions before this work, {has} now. Restore what they checked, or say where it is checked now.'))
        for point in points_in(name,text):
            if left[point['id']]>0:left[point['id']]-=1
            else:found.append(point)
        if (Path(name).suffix.lower() in DOCUMENTS and name not in files and Path(name).stem.lower() not in _USUAL_DOCUMENTS
                and not any(part.startswith('.') for part in Path(name).parts)):
            if asked is None:asked=_requested_text(root,tasks)
            if Path(name).name.casefold() not in asked and Path(name).stem.casefold() not in asked:
                found.append(_point('new_document',name,'Put what people need in the README or the code and delete this file, or quote the request for it.'))
    return found


def _remarks(folder):
    attempts=sorted((orch.read_record(p) for p in folder.glob('builder-outcome-*.json') if not p.is_symlink()),key=lambda r:r.get('revision') or 0)
    values=[r for row in attempts if row.get('provider_status')=='done' for r in row.get('provider_remaining_risks') or []]
    values+=orch.read_record(folder/'build.json').get('remaining_risks') or []
    kept=[]
    for value in values:
        if not isinstance(value,str) or not value.strip() or _NOTHING.match(value):continue
        # A correction repeats earlier remarks in slightly other words. Its latest wording counts.
        same=lambda old:difflib.SequenceMatcher(None,old.casefold(),value.casefold(),autojunk=False).ratio()>=.8
        kept=[old for old in kept if not same(old)]+[value]
    return [_point('builder_remark',folder.name,v) for v in kept]


def corrections(folder):
    rows=[orch.read_record(p) for p in folder.glob('revision-request*.json') if not p.is_symlink()]
    rows=[r for r in rows if isinstance(r.get('feedback'),str) and r.get('continuation')!='clarification']
    return [_point('correction',f"{folder.name} revision {r.get('number')}",r['feedback']) for r in sorted(rows,key=lambda r:r.get('number') or 0)]


def _rule_points(root,folder,before):
    """A project that this work started has to look at its own code."""
    import project_checks,stack_inventory
    known=set(before.get('files',[]));found=[]
    if not before.get('complete'):return []
    from code_quality import is_source
    for row in stack_inventory.discover(root):
        project=row['path'];prefix='' if project=='.' else project+'/'
        if any(is_source(name) and name.startswith(prefix) for name in known):continue
        if not any(is_source(name) and not is_test(name) and name.startswith(prefix) and Path(name).suffix.lower() not in ('.html','.css','.sql') for name in _changed(folder)):continue
        if not project_checks.judges_code(root,project,row['technologies']):
            found.append(_point('no_checks',project,'Set up strict lint and type rules for this new project, as a script or configuration that Gaston can run, and correct what they find.'))
    return found


def _app_points(root,folder,before):
    """What using the web applications that this work changed has shown."""
    import design_review,web_explorer,workspace_checks
    from code_quality import is_source
    screens={name for name in _changed(folder) if design_review.is_screen(root,name)}
    # Logic can break a page as well. Around an application at the top, any other code may lie.
    logic={name for name in _changed(folder) if is_source(name) and not is_test(name)}
    if not screens and not logic:return []
    projects=workspace_checks.web_projects(root)
    found=[]
    for project in sorted({p for name in screens|logic if (p:=web_explorer.owner(root,name,projects)) and (p!='.' or name in screens)}):
        if not web_explorer.available(root,project):continue
        row=web_explorer.record(root,project);source=web_explorer.fingerprint(root,project)
        if row.get('source')!=source:
            # The decision not to explore belongs to this source only.
            found.append({**_point('not_explored',project,f'Run explore_web_application(project="{project}") on the finished work.'),'id':_identity('not_explored',project,source)})
            continue
        if row.get('changes_not_sent'):
            found.append({**_point('saving_not_tried',project,f"{row['changes_not_sent']} change(s) were stopped to protect real data. Have this check use data of its own, such as "
                'a temporary file or database that the webServer entry of playwright.config names, confirm that no real data is behind it, set "disposable_data": true in '
                f'{project}/gaston-web-e2e.json and explore again.'),'id':_identity('saving_not_tried',project,source)})
        old=set(before.get('app_problems',{}).get(project,[]))
        for problem in row.get('problems',[]):
            if problem['key'] in old:continue
            found.append({**_point('app_problem',project,web_explorer.KINDS.get(problem['kind'],problem['kind'])+': '+problem['text']+' | '+problem['page']+' | '+', '.join(problem.get('how',[])[-6:])),
                          'id':_identity('app_problem',project,problem['key'])})
    return found


def points(root,folder,*,application=True):
    root=Path(root).resolve();folder=Path(folder);tasks=_tasks(folder);before=_before(tasks)
    if before is None:return []
    found=_file_points(root,folder,tasks,before)
    if application:found+=_app_points(root,folder,before)+_rule_points(root,folder,before)
    for task in tasks:
        if (task/BEFORE).is_file():found+=_remarks(task)+corrections(task)
    return list({p['id']:p for p in found}.values())


def usual_document(name):
    return Path(name).suffix.lower() in DOCUMENTS and Path(name).stem.lower() in _USUAL_DOCUMENTS


def is_test(name):
    file=Path(name).name.lower()
    return orch.test_path(name) or bool(re.search(r'(?:[._-](?:test|spec|tests)\.[a-z]+$)|(?:tests?\.(?:php|cs|swift|scala)$)|\.feature$',file))


def _passing(folder,evidence):
    """What passed on the current files: known test names, suites without them, and what passed before the work."""
    import before_after
    names=set();suites=[];old=set()
    for entry in evidence:
        if entry.get('result')!='pass':continue
        parameters=entry.get('parameters') or {};data=entry.get('evidence') or {}
        file=data.get('outcomes_file')
        outcomes=orch.read_record(folder/'test-outcomes'/file) if isinstance(file,str) and Path(file).name==file else {}
        if outcomes:
            names.update(n for n,o in outcomes.items() if isinstance(o,dict) and o.get('pass') and not o.get('fail'))
            earlier=before_after.before(folder,entry.get('kind'),parameters.get('project') or data.get('project')) or {}
            old.update(n for n,o in earlier.get('outcomes',{}).items() if isinstance(o,dict) and o.get('pass') and not o.get('fail'))
        else:suites.append((parameters.get('project') or data.get('project') or '.',parameters.get('test_filter')))
    return names,suites,old


def _covers(suites,name,text):
    for project,chosen in suites:
        if project!='.' and not name.startswith(project.rstrip('/')+'/'):continue
        if not chosen:return True
        wanted=str(chosen).removeprefix('title:').strip().casefold()
        if wanted and (wanted in name.casefold() or wanted in text.casefold() or Path(name).stem.casefold() in wanted or text.casefold() in wanted):return True
    return False


def check_proof(root,proof,passing=None,changed=()):
    """Return what backs this; refuse what does not exist.

    test: passes now. old test: passed before the work as well, so on its own it
    shows nothing new. unproven test: no current check ran it. file: not a test.
    """
    if not isinstance(proof,str) or len(proof.strip())<3 or len(proof)>1000:raise ValueError('Give proof as "path::exact text in that file" or the name of a passing test')
    proof=proof.strip();name,separator,text=proof.partition('::');text=text.strip()
    root=Path(root).resolve()
    names,suites,old=passing if passing else (set(),[],set())
    def judged(matching):return 'old test' if set(matching)<=old and name not in changed else 'test'
    if separator and not Path(name).is_absolute() and '..' not in Path(name).parts and (root/name).is_file():
        if (root/name).is_symlink() or not (root/name).resolve().is_relative_to(root) or Path(name).parts[0] in ('.gaston','.agentic','.git'):
            raise ValueError('Proof must be a file of the project: '+name)
        # Reports show a parameterised test with its values, the file its template.
        shown=len(text)>=3 and is_test(name) and [n for n in names if text.casefold() in n.casefold()]
        if shown:return judged(shown)
        if len(text)<3 or text not in _text(root/name):raise ValueError(f'{name} does not contain: {text or "(nothing given)"}')
        if not is_test(name):return 'file'
        matching=[n for n in names if text.casefold() in n.casefold()]
        if matching:return judged(matching)
        return 'test' if _covers(suites,name,text) else 'unproven test'
    matching=[n for n in names if proof.casefold() in n.casefold()]
    if matching:return judged(matching)
    raise ValueError('No such file, and no passing test with this name on the current files: '+proof[:200])


def requirements(folder):
    """The criteria that need proof, by their number in the task."""
    rows=dict(enumerate((c for c in orch.read_record(Path(folder)/'task.json').get('acceptance_criteria',[]) if isinstance(c,str)),1))
    own={n:c for n,c in rows.items() if not c.startswith(WHOLE_GOAL)}
    return own or rows


def _settled(tasks):
    """Later decisions win; a combined acceptance starts from those of its slices."""
    rows={}
    for folder in reversed(tasks):rows.update(orch.read_record(folder/RECORD).get('points',{}))
    return rows


def _open_point(root,point,row,passing):
    """Why a recorded decision does not settle this point, or None."""
    if not isinstance(row,dict):return 'needs a decision'
    if row['result']!='done':return None
    try:
        # Between slices the named tests may not have run again. At the end they must have passed.
        known=passing or (set(row.get('passing') or ()),[],set())
        for proof in row['proof']:
            if check_proof(root,proof,known)=='unproven test' and passing:
                return 'The named test did not pass in a current check: '+proof[:200]
    except ValueError as exc:return str(exc)
    return None


def report(root,folder,*,final=False,evidence=None):
    """What is still open. final also asks for the proof of every requirement."""
    import acceptance_audit
    root=Path(root).resolve();folder=Path(folder)
    if not required(folder):return {'status':'not_required'}
    tasks=_tasks(folder);rows=_settled(tasks);waiting=[];left=[];fine=0;passing=None
    if final:passing=_passing(folder,acceptance_audit.current(folder) if evidence is None else evidence)
    # An application is used once it is whole, not after each slice.
    for point in points(root,folder,application=final):
        row=rows.get(point['id']);why=_open_point(root,point,row,passing)
        if why:waiting.append({**point,'needs':WHAT[point['kind']]+(' '+why if row else '')})
        elif row['result']=='left_open':left.append({'text':point['text'],'where':point['where'],'note':row['note']})
        elif row['result']=='fine':fine+=1
    result={'open_points':waiting[:SHOWN],'open_point_count':len(waiting),'left_open':left,'judged_fine':fine}
    missing=[]
    if final:
        given=orch.read_record(folder/RECORD).get('requirements',{});changed=_changed(folder);tested=[];inspected=[]
        for number,text in requirements(folder).items():
            row=given.get(str(number));why='no proof given'
            if isinstance(row,dict):
                kinds=[];why=None
                for proof in row.get('proof',[]):
                    try:kinds.append(check_proof(root,proof,passing,changed))
                    except ValueError as exc:why=str(exc)
                if not why and 'unproven test' in kinds:why='the named test did not pass in a current check; run it'
                if not why and 'old test' in kinds and 'test' not in kinds and not row.get('seen'):
                    why=('the named test passed before this work too, so it does not show the change. Name a test that fails without '
                         'the change, or say in seen why the unchanged test covers this requirement')
                if not why:
                    (tested if {'test','old test'}&set(kinds) else inspected).append({'number':number,'text':text[:300],**({'seen':row['seen']} if row.get('seen') else {})})
                    continue
            missing.append({'number':number,'text':text[:300],'needs':why})
        result.update(requirements_without_proof=missing,requirements_tested=len(tested),requirements_only_inspected=inspected)
    result['status']='incomplete' if waiting or missing else 'pass'
    return result


def record(root,folder,decisions=None,proofs=None):
    """Save the Lead's decisions. Raises with everything that is wrong at once."""
    import acceptance_audit
    root=Path(root).resolve();folder=Path(folder);wrong=[]
    saved=orch.read_record(folder/RECORD)
    rows=dict(saved.get('points',{}));given=dict(saved.get('requirements',{}))
    passing=None
    def current():
        nonlocal passing
        if passing is None:passing=_passing(folder,acceptance_audit.current(folder))
        return passing
    known={p['id']:p for p in points(root,folder)} if decisions else {}
    if decisions is not None and not isinstance(decisions,dict):raise ValueError('open_points must map each point id to its result')
    for key,value in (decisions or {}).items():
        point=known.get(key)
        if point is None:continue  # Finished in the meantime.
        if not isinstance(value,dict) or value.get('result') not in RESULTS:
            wrong.append(f'{key}: result must be one of '+', '.join(RESULTS));continue
        note=value.get('note');proof=value.get('proof') or []
        proof=[proof] if isinstance(proof,str) else proof
        if value['result']!='done' and not (isinstance(note,str) and len(note.strip())>=10):
            wrong.append(f'{key}: note must say why this is {value["result"]}');continue
        if value['result']=='done':
            if point['kind'] not in ('builder_remark','correction'):
                wrong.append(f'{key}: still in '+point['where']+'. '+('Run it; ' if point['kind'] in ('not_explored','saving_not_tried') else 'Correct it and explore again; ' if point['kind']=='app_problem' else 'Do it; ' if point['kind']=='no_checks' else 'Correct the file; ')+'the point then disappears');continue
            if not isinstance(proof,list) or not proof:
                wrong.append(f'{key}: done needs proof');continue
            try:
                for item in proof:check_proof(root,item,current())
            except ValueError as exc:
                wrong.append(f'{key}: {exc}');continue
        by_name=[n for n in current()[0] if any('::' not in p and p.strip().casefold() in n.casefold() for p in proof)] if proof else []
        rows[key]={'result':value['result'],'note':(note or '').strip()[:2000],'proof':proof,'recorded_at':time.time(),**({'passing':by_name[:20]} if by_name else {})}
    if proofs is not None and not isinstance(proofs,dict):raise ValueError('requirements must map each requirement number to its proof')
    wanted=requirements(folder)
    for number,value in (proofs or {}).items():
        if not str(number).isdigit() or int(number) not in wanted:
            wrong.append(f'requirement {number}: no such number');continue
        if not isinstance(value,dict):value={'proof':value}
        proof=value.get('proof') or [];proof=[proof] if isinstance(proof,str) else proof;seen=value.get('seen')
        if not isinstance(proof,list) or not proof and not (isinstance(seen,str) and len(seen.strip())>=10):
            wrong.append(f'requirement {number}: give proof, or in seen what you observed when no test can show it');continue
        try:
            for item in proof:check_proof(root,item,current())
        except ValueError as exc:
            wrong.append(f'requirement {number}: {exc}');continue
        given[str(number)]={'proof':proof,**({'seen':seen.strip()[:1000]} if isinstance(seen,str) and seen.strip() else {})}
    orch.put(folder/RECORD,{'points':rows,'requirements':given,'recorded_at':time.time()})
    if wrong:raise ValueError('; '.join(wrong))


def open_work(root,folder,decisions,proofs,*,final):
    """Record what was given, then name everything that still holds the task back."""
    if not required(folder):return [],{}
    problems=[]
    try:record(root,folder,decisions,proofs)
    except ValueError as exc:problems.append('completion: '+str(exc))
    state=report(root,folder,final=final)
    if state['open_point_count']:problems.append(f"open_points needs a decision for {state['open_point_count']} point(s). "+HOW)
    if state.get('requirements_without_proof'):
        problems.append('requirements needs proof for number '+', '.join(str(r['number']) for r in state['requirements_without_proof'])
                        +'. Give requirements={number:{proof:[...]}}; when no test can show it, give seen with what you observed in the running product')
    return problems,{'completion':state} if problems else {}


def _narrowed(acceptance):
    """Checks that the Lead chose to run in part or not at all, with the reason given."""
    rows=[]
    for gate,rule in (acceptance.get('focused_checks') or {}).items():
        if isinstance(rule,dict):rows.append({'check':gate,'ran':'only selected tests','reason':str(rule.get('reason') or '')[:300]})
    for row in acceptance.get('excluded_client_checks') or []:
        if isinstance(row,dict):rows.append({'check':row.get('gate') or row.get('name') or row.get('project'),'ran':'nothing','reason':str(row.get('reason') or '')[:300]})
    return rows[:SHOWN]


def _own_edits(folder):
    """Code that the Lead wrote. Its only reviewer is its author."""
    from code_quality import is_source
    names={name for task in _tasks(folder) for name in orch.read_record(task/'lead-edits.json').get('files',{})}
    return sorted(n for n in names if is_source(n) and not is_test(n))[:SHOWN]


def for_developer(root,folder,acceptance=None):
    """What the developer must hear with the result, in the words already recorded."""
    state=report(root,folder,final=True)
    if state['status']=='not_required':return {}
    result={'requirements_tested':state['requirements_tested'],'requirements_only_inspected':state['requirements_only_inspected'],
            'left_open':state['left_open'],'judged_fine':state['judged_fine']}
    if narrowed:=_narrowed(acceptance or {}):result['checked_in_part']=narrowed
    if own:=_own_edits(folder):result['written_and_reviewed_by_lead']=own
    result['say']=('Lead with what works. When design.show_the_developer lists pictures, link them: they show the result faster than words. '+('Name each left_open point in one plain sentence. ' if state['left_open'] else 'Nothing was left open. ')
                   +('Say which requirements no test covers. ' if state['requirements_only_inspected'] else '')
                   +('Say what checked_in_part did not run. ' if result.get('checked_in_part') else '')
                   +('Say that nobody else reviewed the files in written_and_reviewed_by_lead. ' if own else '')
                   +'Do not write a report file unless the developer asked for one.')
    return result


def summary_lines(root,folder):
    try:state=report(root,folder,final=True)
    except (OSError,ValueError,KeyError,TypeError):return []
    if state['status']=='not_required':return []
    lines=[f"**Requirements:** {state['requirements_tested']} proven by a passing test, {len(state['requirements_only_inspected'])} only inspected, {len(state['requirements_without_proof'])} without proof"]
    if state['open_point_count']:lines.append(f"**Not settled yet:** {state['open_point_count']} open point(s)")
    if state['left_open']:lines.append('**Left open:** '+'; '.join(p['text'][:160] for p in state['left_open'][:5]))
    return lines
