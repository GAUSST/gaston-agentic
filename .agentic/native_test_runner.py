"""Run trusted project-native test commands with fresh JUnit evidence.

Default to network_isolation.run_worker; native host execution requires verified scoped consent. Not a filesystem sandbox.
"""
from __future__ import annotations
import hashlib
import os
from pathlib import Path
import xml.etree.ElementTree as ET


def validate(root, project, argv, reports, timeout_seconds):
    root=Path(root).resolve()
    if not isinstance(project,str) or not project or Path(project).is_absolute() or '..' in Path(project).parts:
        raise ValueError('Choose a workspace-relative test project')
    folder=root/project
    if folder.resolve()!=folder or not folder.is_dir() or not folder.is_relative_to(root):
        raise ValueError('Invalid or linked test project')
    private={'.agentic','.gaston','.git','.claude','.codex'}
    if private.intersection(Path(project).parts):raise ValueError('Private test project')
    if not isinstance(argv,list) or not 1<=len(argv)<=100 or any(not isinstance(x,str) or not x or '\x00' in x or len(x)>4096 for x in argv):
        raise ValueError('Supply the actual test command as an argv list')
    if not isinstance(reports,list) or not 1<=len(reports)<=20:
        raise ValueError('Provide project-relative JUnit XML report paths or glob patterns')
    for pattern in reports:
        if (not isinstance(pattern,str) or not pattern.endswith('.xml') or Path(pattern).is_absolute()
                or '..' in Path(pattern).parts or '\\' in pattern or '\x00' in pattern
                or private.intersection(Path(pattern).parts)):
            raise ValueError('Invalid JUnit report path')
    if type(timeout_seconds) is not int or not 1<=timeout_seconds<=1200:
        raise ValueError('Timeout must be between 1 and 1200 seconds')
    return folder


def _reports(folder, patterns):
    found={};total=0
    for pattern in patterns:
        for path in folder.glob(pattern):
            if path.resolve()!=path or not path.is_file() or path.stat().st_nlink!=1:
                raise ValueError('Unsafe JUnit report path')
            name=path.relative_to(folder).as_posix()
            if name in found:continue
            stat=path.stat();total+=stat.st_size
            if stat.st_size>16_000_000 or len(found)>=1000 or total>64_000_000:
                raise ValueError('JUnit report limit exceeded')
            data=path.read_bytes()
            found[name]=((stat.st_ino,stat.st_mtime_ns,stat.st_size,hashlib.sha256(data).hexdigest()),data)
    return found


def _counts(data):
    if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise ValueError('JUnit report must not contain a DTD or entity')
    try:root=ET.fromstring(data)
    except ET.ParseError as exc:raise ValueError('Invalid JUnit XML report') from exc
    if root.tag.split('}')[-1] not in ('testsuites','testsuite'):
        raise ValueError('Expected JUnit testsuite XML')
    cases=[x for x in root.iter() if x.tag.split('}')[-1]=='testcase']
    failed=skipped=0
    for case in cases:
        tags={x.tag.split('}')[-1] for x in case}
        if tags & {'error','failure'}:failed+=1
        elif 'skipped' in tags:skipped+=1
    # Some runners report suite-level setup errors without a testcase.
    for suite in root.iter():
        if suite.tag.split('}')[-1] in ('testsuite','testsuites'):
            for key in ('failures','errors'):
                if int(suite.get(key,'0'))>0:failed=max(failed,1)
    return len(cases),failed,skipped


def _native_maven_command(root, folder, argv, env):
    """Reuse managed Java cache and a pinned wrapper for native Maven tests.

    Keep the original goals, test selectors and explicit repository settings.
    Do not rewrite non-Maven commands or explicit alternative executables.
    No dependency installation or online fallback is performed.
    """
    import backend_runner
    from project_layout import project_state
    import shutil

    command = list(argv)
    executable = Path(command[0]).name.lower()
    if executable not in ('mvn', 'mvn.cmd', 'mvn.bat', 'mvnw', 'mvnw.cmd') or not (folder/'pom.xml').is_file():
        return command
    cache = project_state(root)/'local/backend-dependencies'
    cache.mkdir(parents=True, exist_ok=True)
    env['MAVEN_USER_HOME'] = str(cache/'maven-user')
    repository = cache/'maven-repository'
    repository.mkdir(parents=True, exist_ok=True)
    wrapper = folder/('mvnw.cmd' if os.name == 'nt' else 'mvnw')
    wrapper_ready = wrapper.is_file() and (os.name == 'nt' or os.access(wrapper, os.X_OK))
    bare_maven = command[0].lower() in ('mvn', 'mvn.cmd', 'mvn.bat')
    requested_wrapper = executable in ('mvnw', 'mvnw.cmd')
    if requested_wrapper or (bare_maven and wrapper_ready):
        if not wrapper_ready or not backend_runner._wrapper_distribution_cached(
                folder/'.mvn/wrapper/maven-wrapper.properties', Path(env['MAVEN_USER_HOME']), 'maven'):
            raise ValueError('Pinned Maven wrapper is unavailable or not cached; prepare dependencies separately with approval')
        command[0] = str(wrapper)
    elif bare_maven:
        binary = shutil.which(command[0])
        if binary:
            command[0] = binary
    if not any(a in ('-o', '--offline') for a in command[1:]):
        command.insert(1, '-o')
    if not any(a == 'maven.repo.local' or a.startswith(('maven.repo.local=', '-Dmaven.repo.local', '--define=maven.repo.local')) for a in command[1:]):
        command.insert(1, '-Dmaven.repo.local='+str(repository))
    return command


def run(root,project,argv,reports,timeout_seconds=600,*,database_env=None,scoped_docker=False,native_host=False,native_docker=False,execute=None):
    from web_acceptance import execute_owned
    from project_layout import project_state
    import offline_postgres
    try:
        folder=validate(root,project,argv,reports,timeout_seconds)
        before=_reports(folder,reports)
        keep={'PATH','HOME','USER','LOGNAME','LANG','LC_ALL','TZ','JAVA_HOME','JDK_HOME',
              'MAVEN_USER_HOME','GRADLE_USER_HOME','ANDROID_HOME','ANDROID_SDK_ROOT',
              'FLUTTER_ROOT','PUB_CACHE','VIRTUAL_ENV','XDG_CACHE_HOME','SYSTEMROOT','TMPDIR'}
        if native_host:
            keep.update({'USERPROFILE','HOMEDRIVE','HOMEPATH','APPDATA','LOCALAPPDATA','TEMP','TMP','WINDIR','SYSTEMDRIVE','PROGRAMFILES','PLAYWRIGHT_BROWSERS_PATH'})
        if native_docker and (not native_host or scoped_docker):raise ValueError('Native Docker requires approved native host execution')
        env=offline_postgres.clean_environment({k:v for k,v in os.environ.items() if k in keep},database_env)
        env['CI']='true'
        if scoped_docker:
            import docker_gateway
            docker_gateway.environment(env,True)
        if native_docker:
            from managed_backend import local_docker_environment
            local_docker_environment(env)
        if not native_host:
            argv=_native_maven_command(root,folder,argv,env)
        if execute is not None:
            result=execute(argv,cwd=folder,env=env,timeout=timeout_seconds)
        else:
            from platform_compat import prepare_subprocess
            argv,env,_=prepare_subprocess(argv,env)
            result=execute_owned(argv,cwd=folder,env=env,timeout=timeout_seconds,
                                 log_dir=project_state(root)/'local/verification-logs')
        if result.get('exit_code') is None:
            return {'status':'blocked','project':project,'reason':'Native test command did not complete','evidence':result}
        if result['exit_code']!=0:
            return {'status':'fail','project':project,'reason':'Native test command exited unsuccessfully','evidence':result}
        after=_reports(folder,reports)
        if not after or any(name in before and before[name][0]==row[0] for name,row in after.items()):
            return {'status':'blocked','project':project,'reason':'Missing or stale JUnit results; run the actual tests','evidence':result}
        totals=[0,0,0]
        for _,data in after.values():
            totals=[a+b for a,b in zip(totals,_counts(data))]
        tests,failures,skipped=totals
        status='fail' if failures else 'pass' if tests>skipped else 'blocked'
        return {'status':status,'project':project,'native_tests':True,'tests':tests,
                'failures':failures,'skipped':skipped,'reports':[{'path':name,'sha256':row[0][3]} for name,row in sorted(after.items())],
                'evidence':result}
    except (OSError,ValueError,TypeError,RuntimeError) as exc:
        return {'status':'blocked','project':project,'reason':str(exc)}
