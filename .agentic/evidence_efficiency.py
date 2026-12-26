"""Conservative, bounded acceptance reuse and compact results.

Never synthesizes a successful check. Reuse requires actual recorded passes
on matching inputs; standalone isolated runner receipts can also be transferred.
Managed HTTP evidence is not shared by this cache. A checkpoint may reuse identical actual backend or eligible browser receipts from its own plan.
"""
from __future__ import annotations
from project_layout import project_state, project_state_name, project_root

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import shutil
import subprocess
import sys
import time

CACHE_MAX_AGE_SECONDS = 30 * 60
MAX_FOCUSED_TESTS = 8
MAX_TOOL_DIAGNOSTIC = 1800


def _file_identity(path: Path | None):
    if not path:
        return None
    try:
        resolved = path.resolve(strict=True)
        st = resolved.stat()
        return [str(resolved), st.st_size, st.st_mtime_ns]
    except (OSError, RuntimeError):
        return None


def environment_fingerprint(root: Path, project: str) -> str | None:
    """Hash build context without storing secrets. Fail closed if not discoverable."""
    root = Path(root).resolve()
    if not isinstance(project, str) or not project or Path(project).is_absolute() or '..' in Path(project).parts:
        return None
    directory = (root / project).resolve()
    if not directory.is_relative_to(root) or not directory.is_dir() or not (directory/'pom.xml').is_file() and not any((directory/x).is_file() for x in ('build.gradle','build.gradle.kts')):
        return None
    is_maven=(directory/'pom.xml').is_file()
    wrapper = directory / (('mvnw.cmd' if is_maven else 'gradlew.bat') if os.name=='nt' else ('mvnw' if is_maven else 'gradlew'))
    default_binary = 'mvn' if is_maven else 'gradle'
    runner = wrapper if wrapper.is_file() and (os.name=='nt' or os.access(wrapper,os.X_OK)) else Path(shutil.which(default_binary) or '')
    if not runner or str(runner)=='.' or not _file_identity(runner):
        return None
    # Never persist environment values: the whole canonical payload is hashed.
    # Include runtime settings that may affect compiled behavior and tests.
    env_names=('JAVA_HOME','JAVA_TOOL_OPTIONS','JDK_JAVA_OPTIONS','MAVEN_OPTS','GRADLE_OPTS',
               'SPRING_PROFILES_ACTIVE','SPRING_DATASOURCE_URL','SPRING_DATASOURCE_USERNAME',
               'SPRING_DATASOURCE_PASSWORD','DATABASE_URL','DB_HOST','DB_PORT','DB_NAME',
               'PGHOST','PGPORT','PGDATABASE','PGUSER','PGPASSWORD','DOCKER_HOST',
               'TESTCONTAINERS_HOST_OVERRIDE','CI','TZ')
    cache = project_state(root)/'local/backend-dependencies'
    database_identity=None
    build_files = [directory/x for x in ('pom.xml','build.gradle','build.gradle.kts')]
    uses_testcontainers=False
    for build_file in build_files:
        try:
            if build_file.is_file() and 'testcontainers' in build_file.read_text(encoding='utf8').lower():
                uses_testcontainers=True
        except (OSError,UnicodeError):return None
    # Never contact a Docker daemon (including a remote context) merely to
    # compute an offline receipt fingerprint. Without an explicit native DB
    # fixture, Testcontainers-dependent evidence is not reusable.
    import offline_postgres
    try:
        major=offline_postgres.descriptor(directory)
        if major is not None:
            database_identity=[major, *[_file_identity(Path(path)) for path in
                                offline_postgres.binaries(major).values()]]
            if any(item is None for item in database_identity):return None
        elif uses_testcontainers:
            return None
    except (OSError,ValueError,offline_postgres.FixtureUnavailable):return None
    # Use the same selection as the actual Maven/Gradle and managed API
    # runners. PATH may point to Java 17 while the project selects Java 25.
    import backend_runner
    try:
        required=backend_runner.required_java_release(directory)
        selected=backend_runner.select_jdk(required,backend_runner.installed_jdks())
    except (OSError,ValueError,RuntimeError):return None
    if selected is None:return None
    java_home=Path(selected['home'])
    suffix='.exe' if os.name=='nt' else ''
    toolchain=[selected['version'],*[_file_identity(java_home/'bin'/(name+suffix))
                                   for name in ('java','javac')]]
    if any(item is None for item in toolchain):return None
    payload={
        'kind':'gaston-backend-environment-v3','os':os.name,'platform':platform.system(),
        'isolated_database_environment':database_identity,
        'machine':platform.machine(),'python':sys.version_info[:3],
        'runner':_file_identity(runner), 'jdk':toolchain,
        'project':str(directory.relative_to(root)),
        'env':{k:os.environ.get(k) for k in env_names},
        'path':os.environ.get('PATH'),
        'cache_root':str(cache.resolve()),
        # Changes to the project-local cache invalidate old evidence. Directory
        # mtime is a cheap conservative signal, not an assertion of cache state.
        'cache_mtime_ns':cache.stat().st_mtime_ns if cache.exists() else None,
    }
    return hashlib.sha256(json.dumps(payload,sort_keys=True,default=str).encode()).hexdigest()


def _runtime_files_digest(folders):
    """Hash known excluded runtime inputs; never persist file bytes or secrets."""
    digest=hashlib.sha256();total=0;count=0
    for folder in sorted(set(folders)):
        for path in sorted([*folder.glob('.env*'), folder/'dist']):
            if path.is_symlink():return None
            if not path.exists():continue
            digest.update(str(path).encode()+b'\\0')
            candidates=sorted(path.rglob('*')) if path.is_dir() else [path]
            for child in candidates:
                if child.is_symlink():return None
                if child.is_dir():continue
                if not child.is_file():return None
                count+=1;total+=child.stat().st_size
                if count>4096 or total>128*1024*1024:return None
                digest.update(str(child).encode()+b'\\0')
                with child.open('rb') as stream:
                    for chunk in iter(lambda:stream.read(1024*1024),b''):digest.update(chunk)
                digest.update(b'\\0')
    return digest.hexdigest()


def standalone_context(root,kind,project):
    """Conservative identity for recent isolated, non-Docker executions.

    This covers observed workspace, known runtime inputs and local toolchain,
    not arbitrary external state. Unverifiable inputs do not disable execution;
    they simply prevent this optional receipt transfer.
    """
    import workspace_git
    from task_runtime import read_record
    root=Path(root).resolve()
    if not isinstance(project,str) or Path(project).is_absolute() or '..' in Path(project).parts:return None
    folder=(root/project).resolve()
    if not folder.is_relative_to(root) or not folder.is_dir():return None
    try:
        workspace=workspace_git.fingerprint(root,read_record(project_state(root)/'config.json').get('project'))
        if not workspace:return None
        folders=[root,folder]
        if kind=='backend':
            runtime=environment_fingerprint(root,project)
            if not runtime:return None
        elif kind=='web':
            import web_acceptance
            backend=web_acceptance._backend_for(root,folder)
            # Only an actual managed backend with a locally identifiable runtime
            # is eligible. Unknown external services and Docker use direct task linkage.
            if backend is None:return None
            java=environment_fingerprint(root,backend)
            node=shutil.which('node')
            import workspace_checks
            runner=workspace_checks.installed_package(root,folder,'@playwright/test/cli.js')
            if runner is None:return None
            modules=runner.parents[2]
            inputs=[Path(node) if node else None,modules,modules/'@playwright/test/cli.js',
                    modules/'playwright-core/package.json',modules/'playwright-core/browsers.json']
            identities=[_file_identity(path) for path in inputs]
            if not java or any(x is None for x in identities):return None
            browser_path=os.environ.get('PLAYWRIGHT_BROWSERS_PATH')
            browsers=(modules/'playwright-core/.local-browsers' if browser_path=='0' else
                      Path(browser_path).expanduser() if browser_path else Path.home()/'.cache/ms-playwright')
            if not browsers.is_absolute():browsers=folder/browsers
            binaries=sorted([*browsers.glob('chromium-*/chrome-linux*/chrome'),
                             *browsers.glob('chromium_headless_shell-*/chrome-linux*/headless_shell'),
                             *browsers.glob('chromium_headless_shell-*/chrome-linux*/chrome-headless-shell')])
            if not binaries:return None
            browser_ids=[_file_identity(path) for path in binaries]
            if any(x is None for x in browser_ids):return None
            folders.append((root/backend).resolve())
            runtime={'java':java,'node_playwright':identities,'browser_binaries':browser_ids,
                     'environment':web_acceptance._environment()}
        else:return None
        excluded=_runtime_files_digest(folders)
        if excluded is None:return None
        engine=hashlib.sha256(Path(__file__).with_name('manifest.json').read_bytes()).hexdigest()
        return hashlib.sha256(json.dumps([workspace,runtime,excluded,engine],sort_keys=True,default=str).encode()).hexdigest()
    except (OSError,ValueError,RuntimeError,TypeError,AttributeError):return None


def standalone_pass(kind,outcome):
    if (outcome.get('status')!='pass' or outcome.get('network_enforced') is not True
            or outcome.get('network_allowed') is not False or outcome.get('docker_allowed')):return False
    if kind=='backend':return outcome.get('exit_code')==0 and outcome.get('goal') in ('test','verify')
    if kind=='web':
        browser=outcome.get('browser') or {}
        return (outcome.get('managed_application') is True and outcome.get('process_cleanup')=='complete'
                and outcome.get('endpoint_cleanup')=='confirmed_closed' and browser.get('status')=='pass'
                and (browser.get('evidence') or {}).get('exit_code')==0 and not browser.get('visible'))
    return False


def _standalone_path(root):
    return project_state(root)/'local'/'standalone-verification.json'


def standalone_rows(root):
    path=_standalone_path(root)
    try:
        if path.is_symlink() or path.stat().st_size>2*1024*1024:return []
        value=json.loads(path.read_text(encoding='utf-8'))
        return [row for row in value if isinstance(row,dict)][-64:] if isinstance(value,list) else []
    except (OSError,ValueError):return []


def record_standalone(root,kind,project,selection,context,outcome):
    """Called only after a real managed execution under its reservation."""
    from orchestration import put
    if not context or outcome.get('status') not in ('pass','fail','blocked'):return None
    row={'id':secrets.token_hex(8),'recorded_at':time.time(),'kind':kind,'project':project,
         'selection':selection,'context':context,'result':outcome['status'],
         'reusable':standalone_pass(kind,outcome),'evidence':compact_outcome(outcome,failure=outcome['status']!='pass')}
    path=_standalone_path(root)
    try:
        if path.is_symlink() or path.parent.is_symlink():return None
        put(path,[*standalone_rows(root),row][-64:])
    except (OSError,ValueError,TypeError):return None
    return row


def matching_standalone(root,kind,project,selection,context,current=()):
    if not context:return None
    now=time.time()
    rows=[r for r in standalone_rows(root) if r.get('kind')==kind and r.get('project')==project
          and r.get('context')==context and isinstance(r.get('recorded_at'),(float,int))
          and 0<=now-r['recorded_at']<=CACHE_MAX_AGE_SECONDS]
    exact=[r for r in rows if r.get('selection')==selection]
    if not exact:return None
    last=exact[-1]
    if last.get('reusable') is not True or not standalone_pass(kind,last.get('evidence') or {}):return None
    # Do not conceal a later failure or a different failing selection.
    if any(r.get('recorded_at',0)>last['recorded_at'] and r.get('result')!='pass' for r in rows):return None
    if any(r.get('kind')==kind and (r.get('parameters') or {}).get('project')==project
           and r.get('result')!='pass' and r.get('recorded_at',0)>=last['recorded_at'] for r in current):return None
    return last


def matching_task_web(root,project,selection,context,current):
    """Return the latest exact task receipt, never a new acceptance assertion."""
    if not context:return None
    rows=[row for row in current if row.get('kind')=='web'
          and (row.get('parameters') or {}).get('project')==project]
    exact=[row for row in rows if all((row.get('parameters') or {}).get(k)==v
                                     for k,v in selection.items())]
    if not exact:return None
    last=exact[-1]
    params=last.get('parameters') or {}
    source=last.get('reused_from') or {}
    recorded=source.get('recorded_at',last.get('recorded_at'))
    if (not isinstance(recorded,(int,float)) or not 0<=time.time()-recorded<=CACHE_MAX_AGE_SECONDS
            or params.get('isolated_receipt_context')!=context
            or last.get('result')!='pass' or not standalone_pass('web',last.get('evidence') or {})):
        return None
    if any(row.get('result')!='pass' and row.get('recorded_at',0)>=recorded for row in rows):return None
    if any(row.get('kind')=='web' and row.get('project')==project and row.get('context')==context
           and row.get('result')!='pass' and row.get('recorded_at',0)>=recorded
           for row in standalone_rows(root)):return None
    return last


def matching_checkpoint_web(root, target_folder, project, selection, context, current):
    """Reuse an actual prior checkpoint browser receipt from the same plan.

    The existing isolated context checks remain authoritative. Docker, unknown
    runtime inputs and receipts without confirmed cleanup remain ineligible.
    """
    if not context:return None
    import orchestration
    from acceptance_audit import read
    from task_runtime import read_record
    task=read_record(target_folder/'task.json')
    if not task.get('checkpoint_acceptance') or (target_folder/'recovery-generation.json').exists():return None
    try:plan=orchestration.get_plan(root,task.get('work_plan_id'))
    except (ValueError,OSError,TypeError):return None
    if plan.get('checkpoint_task_id')!=target_folder.name:return None
    rows=list(current);sources={}
    for tid in plan.get('previous_checkpoint_tasks',[]):
        if not isinstance(tid,str) or not re.fullmatch(r'[a-z0-9-]{8,120}',tid):continue
        folder=project_state(root)/'runs'/tid
        if folder.is_symlink() or (folder/'recovery-generation.json').exists():continue
        source_task=read_record(folder/'task.json')
        if source_task.get('work_plan_id')!=task.get('work_plan_id'):continue
        for entry in read(folder):
            if not isinstance(entry,dict) or entry.get('kind')!='web':continue
            if entry.get('result')=='pass' and entry.get('reused_from'):continue
            rows.append(entry)
            sources[entry.get('id')]=folder.name
    rows.sort(key=lambda row:row.get('recorded_at') or 0)
    found=matching_task_web(root,project,selection,context,rows)
    if found and found.get('id') in sources:
        return sources[found['id']],found
    return None


def focused_test_selector(root: Path, folder: Path, project: str | None) -> str | None:
    """Only explicitly changed existing Java tests, not guessed source-to-test mappings."""
    if not isinstance(project,str) or not project:return None
    from task_runtime import read_record
    task = read_record(folder/'task.json')
    if task.get('checkpoint_acceptance'):return None
    build = read_record(folder/'build.json')
    paths = build.get('changed_files')
    if not isinstance(paths,list):return None
    root=Path(root).resolve(); project_path=Path(project)
    names=set()
    for raw in paths:
        if not isinstance(raw,str):continue
        p=Path(raw.replace('\\','/'))
        if p.is_absolute() or '..' in p.parts:continue
        try:relative=p.relative_to(project_path).as_posix()
        except ValueError:continue
        if '/src/test/java/' in '/'+relative and re.fullmatch(r'(?:[^/]+/)*[A-Za-z_$][A-Za-z0-9_$]*(?:Test|Tests|IT)\.java', relative.removeprefix('src/test/java/')):
            target=root/p
            if target.is_file() and not target.is_symlink() and target.resolve().is_relative_to(root):names.add(target.stem)
    if not names or len(names)>MAX_FOCUSED_TESTS:return None
    return ','.join(sorted(names))


def matching_backend_evidence(root:Path, target_folder:Path, project:str, selector:str|None,
                              workspace_digest:str|None, environment_digest:str|None):
    """Find a recent genuine backend pass on exact context; checkpoints use only their own plan."""
    if not workspace_digest or not environment_digest:return None
    from acceptance_audit import read
    from task_runtime import read_record
    root=Path(root).resolve(); now=time.time(); runs=project_state(root)/'runs'
    if not runs.is_dir() or target_folder.parent != runs:return None
    task=read_record(target_folder/'task.json')
    if (target_folder/'recovery-generation.json').exists():return None
    allowed=None
    if task.get('checkpoint_acceptance'):
        import orchestration
        try:plan=orchestration.get_plan(root,task.get('work_plan_id'))
        except (ValueError,OSError,TypeError):return None
        allowed=set(task.get('source_tasks',[]))|set(plan.get('previous_checkpoint_tasks',[]))
        if plan.get('checkpoint_task_id')!=target_folder.name or not allowed:return None
    winner=None
    for folder in runs.iterdir():
        if (not folder.is_dir() or folder.is_symlink() or folder==target_folder
                or (folder/'recovery-generation.json').exists()):continue
        if allowed is not None and (folder.name not in allowed or read_record(folder/'task.json').get('work_plan_id')!=task.get('work_plan_id')):continue
        for entry in read(folder):
            if not isinstance(entry,dict) or entry.get('kind')!='backend' or entry.get('result') not in ('pass','fail'):continue
            recorded=entry.get('recorded_at')
            if not isinstance(recorded,(float,int)) or not 0<=now-recorded<=CACHE_MAX_AGE_SECONDS:continue
            params=entry.get('parameters') or {}
            if (params.get('project'),params.get('test_filter')) != (project,selector):continue
            if params.get('workspace_fingerprint')!=workspace_digest or params.get('environment_fingerprint')!=environment_digest:continue
            evidence=entry.get('evidence')
            if not isinstance(evidence,dict) or evidence.get('status')!=entry.get('result'):continue
            if entry.get('reused_from'):
                # No reuse chains: only evidence generated by an actual runner.
                continue
            # Only trusted records of executed tests, not unverified outcomes.
            if evidence.get('exit_code') is None or evidence.get('goal','test') not in ('test','verify'):
                continue
            if winner is None or recorded>winner[0]:winner=(recorded,folder,entry)
    return (winner[1],winner[2]) if winner and winner[2].get('result')=='pass' and winner[2]['evidence'].get('exit_code')==0 else None


def _safe_diagnostic_excerpt(value: str) -> str:
    """Avoid returning common credential/OTP formats in tool diagnostics."""
    value=re.sub(r'(?i)\bBearer\s+\S+','Bearer [REDACTED]',value)
    value=re.sub(r'(?i)\b(password|passwd|secret|token|api[_-]?key|otp|authorization)\b(\s*[:=]\s*)(["\']?)[^\s,;"\']+\3',
                 r'\1\2[REDACTED]',value)
    value=re.sub(r'(?i)(https?://)[^/\s:@]+:[^@\s]+@',r'\1[REDACTED]@',value)
    value=re.sub(r'\bAKIA[0-9A-Z]{16}\b','[REDACTED_AWS_KEY]',value)
    return value


def compact_outcome(outcome:dict, *, failure:bool=False)->dict:
    """Recursively remove raw subprocess output while preserving concise evidence.

    Logs remain in their local evidence files. A failure gets a short diagnostic
    excerpt; successful checks return counts, status, provenance and log paths.
    """
    if not isinstance(outcome,dict):return outcome
    log_fields={'stdout_tail','stderr_tail','stdout','stderr','output','log','logs','summary'}
    collected=[]

    def visit(value, failed=False):
        if isinstance(value,dict):
            # A passed child of a failed aggregate does not need a failure log.
            if value.get('status')=='pass' or value.get('exit_code')==0:
                local_failed=False
            else:
                local_failed=failed or value.get('status') in ('blocked','fail') or (
                    isinstance(value.get('exit_code'),int) and value.get('exit_code')!=0)
            compact={}
            for key,item in value.items():
                if key in log_fields:
                    if isinstance(item,str):
                        collected.append(item)
                        if local_failed and item:
                            compact[key+'_excerpt']=_safe_diagnostic_excerpt(item)[-MAX_TOOL_DIAGNOSTIC:]
                    continue
                if isinstance(item,dict):
                    compact[key]=visit(item,local_failed)
                elif isinstance(item,list):
                    compact[key]=[visit(child,local_failed) if isinstance(child,(dict,list)) else child for child in item]
                else:
                    compact[key]=item
            return compact
        if isinstance(value,list):
            return [visit(child,failed) if isinstance(child,(dict,list)) else child for child in value]
        return value

    value=visit(outcome,failure)
    text='\n'.join(collected)
    reports=re.findall(r'Tests run:\s*(\d+),\s*Failures:\s*(\d+),\s*Errors:\s*(\d+),\s*Skipped:\s*(\d+)',text)
    if reports:
        n,failed_count,errors,skipped=map(int,reports[-1])
        value['last_test_summary']={'run':n,'failed':failed_count,'errors':errors,'skipped':skipped}
    else:
        passed=re.findall(r'(\d+)\s+tests?\s+passed',text,re.I)
        failed_reports=re.findall(r'(\d+)\s+tests?\s+failed',text,re.I)
        if passed or failed_reports:
            value['last_test_summary']={'passed':int(passed[-1]) if passed else 0,
                                        'failed':int(failed_reports[-1]) if failed_reports else 0}
    return value

def record_tool_telemetry(root:Path, name:str, task_id:str|None, duration_seconds:float, output:dict)->None:
    """Log size/timing only, never arguments, prompts, code, logs or credentials."""
    try:
        import os
        import time
        if not isinstance(name,str) or not re.fullmatch(r'[a-z][a-z0-9_]{1,80}',name):return
        if not isinstance(task_id,str) or not re.fullmatch(r'[a-z0-9-]{8,120}',task_id):task_id=None
        local=project_state(root)/'local';local.mkdir(parents=True,exist_ok=True,mode=0o700)
        row={'time':int(time.time()),'tool':name,'task_id':task_id,
             'duration_ms':max(0,int(1000*duration_seconds)),
             'output_bytes':len(json.dumps(output,ensure_ascii=False).encode('utf-8')),
             'status':str(output.get('status','unknown'))[:32]}
        path=local/'mcp-tool-usage.jsonl'
        fd=os.open(path,os.O_WRONLY|os.O_APPEND|os.O_CREAT,0o600)
        with os.fdopen(fd,'a',encoding='utf8') as handle:handle.write(json.dumps(row,sort_keys=True)+'\n')
    except (OSError,TypeError,ValueError,OverflowError):
        pass  # Measurement must never prevent actual engineering work.
