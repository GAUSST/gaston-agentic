"""Run trusted project-native test commands with fresh results for each test.

Use through network_isolation.run_worker. Not a filesystem sandbox.
"""
from __future__ import annotations
import hashlib
import os
from pathlib import Path
import json
import secrets
import shutil

import result_formats

# A command can write its results here, outside the project's own files.
RESULTS='results:'
PLACEHOLDER='{results}'
PRINTED='stdout:'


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
        raise ValueError('Provide project-relative test report paths or glob patterns, or stdout:<format>')
    if any(isinstance(x,str) and x.startswith(PRINTED) for x in reports) and len(reports)!=1:
        raise ValueError('Printed results are the only report of a command')
    for pattern in reports:
        if isinstance(pattern,str) and pattern.startswith(PRINTED):
            if pattern[len(PRINTED):] not in result_formats.PRINTED:
                raise ValueError('Printed results must be one of: '+', '.join(PRINTED+x for x in result_formats.PRINTED))
            continue
        if isinstance(pattern,str) and pattern.startswith(RESULTS):
            if not any(PLACEHOLDER in x for x in argv):
                raise ValueError('A results: report needs {results} in the command')
            pattern=pattern[len(RESULTS):]
        if (not isinstance(pattern,str) or not pattern.endswith(result_formats.SUFFIXES) or Path(pattern).is_absolute()
                or '..' in Path(pattern).parts or '\\' in pattern or '\x00' in pattern
                or private.intersection(Path(pattern).parts)):
            raise ValueError('Invalid test report path')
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


def _prune(folder,keep=200):
    try:files=sorted(folder.glob('*.json'),key=lambda path:path.stat().st_mtime,reverse=True)
    except OSError:return
    for old in files[keep:]:old.unlink(missing_ok=True)


def save_outcomes(root,results):
    """Keep every test's outcome beside the private logs and return the file name.

    Thousands of names do not belong in the conversation with the Lead.
    """
    from project_layout import project_state
    from platform_compat import protect_private_path
    if not results.outcomes or len(results.outcomes)>result_formats.MAX_LISTED:return None
    folder=project_state(root)/'local/test-results'
    try:
        folder.mkdir(parents=True,exist_ok=True,mode=0o700)
        if folder.is_symlink():return None
        path=folder/(secrets.token_hex(12)+'.json')
        fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600)
        with os.fdopen(fd,'w',encoding='utf-8') as out:json.dump(results.outcomes,out,ensure_ascii=False)
        protect_private_path(path)
        _prune(folder)
        return path.name
    except (OSError,ValueError,RuntimeError):return None


def load_outcomes(root,name):
    from project_layout import project_state
    if not isinstance(name,str) or Path(name).name!=name:return None
    path=project_state(root)/'local/test-results'/name
    try:
        if path.is_symlink():return None
        data=json.loads(path.read_text(encoding='utf-8'))
    except (OSError,ValueError):return None
    return data if isinstance(data,dict) else None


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
    options_at = 1
    if executable == 'gradlew':
        command[0:1] = backend_runner.wrapper_command(folder/'gradlew') or command[:1]
        return command
    if executable not in ('mvn', 'mvn.cmd', 'mvn.bat', 'mvnw', 'mvnw.cmd') or not (folder/'pom.xml').is_file():
        return command
    cache = project_state(root)/'local/backend-dependencies'
    cache.mkdir(parents=True, exist_ok=True)
    env['MAVEN_USER_HOME'] = str(cache/'maven-user')
    repository = cache/'maven-repository'
    repository.mkdir(parents=True, exist_ok=True)
    wrapper = folder/('mvnw.cmd' if os.name == 'nt' else 'mvnw')
    launcher = backend_runner.wrapper_command(wrapper)
    wrapper_ready = launcher is not None
    bare_maven = command[0].lower() in ('mvn', 'mvn.cmd', 'mvn.bat')
    requested_wrapper = executable in ('mvnw', 'mvnw.cmd')
    if requested_wrapper or (bare_maven and wrapper_ready):
        if not wrapper_ready or not backend_runner._wrapper_distribution_cached(
                folder/'.mvn/wrapper/maven-wrapper.properties', Path(env['MAVEN_USER_HOME']), 'maven'):
            raise ValueError('Pinned Maven wrapper is unavailable or not cached; prepare dependencies separately with approval')
        command[0:1] = launcher
        options_at = len(launcher)
    elif bare_maven:
        binary = shutil.which(command[0])
        if binary:
            command[0] = binary
    if not any(a in ('-o', '--offline') for a in command[1:]):
        command.insert(options_at, '-o')
    if not any(a == 'maven.repo.local' or a.startswith(('maven.repo.local=', '-Dmaven.repo.local', '--define=maven.repo.local')) for a in command[1:]):
        command.insert(options_at, '-Dmaven.repo.local='+str(repository))
    return command


def run(root,project,argv,reports,timeout_seconds=600,*,database_env=None,scoped_docker=False):
    from web_acceptance import execute_owned
    from project_layout import project_state
    import offline_postgres
    private=None
    try:
        folder=validate(root,project,argv,reports,timeout_seconds)
        printed=reports[0][len(PRINTED):] if reports[0].startswith(PRINTED) else None
        own=[x for x in reports if not x.startswith((PRINTED,RESULTS))]
        before=_reports(folder,own)
        if any(PLACEHOLDER in x for x in argv):
            private=project_state(root)/'local/test-output'/secrets.token_hex(12)
            private.mkdir(parents=True,mode=0o700)
            private=private.resolve()
            argv=[x.replace(PLACEHOLDER,str(private)) for x in argv]
        keep={'PATH','HOME','USER','LOGNAME','LANG','LC_ALL','TZ','JAVA_HOME','JDK_HOME',
              'MAVEN_USER_HOME','GRADLE_USER_HOME','ANDROID_HOME','ANDROID_SDK_ROOT',
              'FLUTTER_ROOT','PUB_CACHE','CARGO_HOME','RUSTUP_HOME','GOROOT','GOPATH','GOCACHE','GOMODCACHE',
              'DOTNET_ROOT','NUGET_PACKAGES','GEM_HOME','GEM_PATH','BUNDLE_PATH','VIRTUAL_ENV','XDG_CACHE_HOME','SYSTEMROOT','TMPDIR'}
        env=offline_postgres.clean_environment({k:v for k,v in os.environ.items() if k in keep},database_env)
        env['CI']='true'
        from network_isolation import worker_environment
        worker_environment(env)
        if scoped_docker:
            import docker_gateway
            docker_gateway.environment(env,True)
        argv=_native_maven_command(root,folder,argv,env)
        from platform_compat import prepare_subprocess
        argv,env,_=prepare_subprocess(argv,env)
        result=execute_owned(argv,cwd=folder,env=env,timeout=timeout_seconds,
                             log_dir=project_state(root)/'local/verification-logs')
        if result.get('exit_code') is None:
            return {'status':'blocked','project':project,'reason':'Native test command did not complete','evidence':result}
        printed_text=_full_output(result) if printed else None
        # A test cannot write into this folder's name before the run; everything in it is fresh.
        after={**_reports(folder,own),
               **({RESULTS+name:row for name,row in _reports(private,[x[len(RESULTS):] for x in reports if x.startswith(RESULTS)]).items()} if private else {})}
        stale=[name for name,row in after.items() if name in before and before[name][0]==row[0]]
        # A stopped run still says which tests failed. It only never passes.
        results=result_formats.Results()
        try:
            for name,row in after.items():
                if name not in stale:results.merge(result_formats.read_report(row[1]))
        except ValueError:
            if result['exit_code']==0:raise
            results.broken+=1
        if printed:results.merge(result_formats.read_printed(printed,printed_text))
        counted={'native_tests':True,'tests':results.total,'failures':results.failures,'skipped':results.skipped,
                 'broken_outside_tests':results.broken,'outcomes_file':save_outcomes(root,results)}
        if result['exit_code']!=0:
            return {'status':'fail','project':project,'reason':'Native test command exited unsuccessfully',**counted,'evidence':result}
        if printed and not results.total:
            return {'status':'blocked','project':project,'reason':'The command ran no tests. Add tests for this change, or correct the command','evidence':result}
        if stale or not after and not printed:
            return {'status':'blocked','project':project,'reason':'Missing or stale test results; run the actual tests','evidence':result}
        status='fail' if results.failures else 'pass' if results.total>results.skipped else 'blocked'
        return {'status':status,'project':project,**counted,
                'reports':[{'path':name,'sha256':row[0][3]} for name,row in sorted(after.items())],
                'evidence':result}
    except (OSError,ValueError,TypeError,RuntimeError) as exc:
        return {'status':'blocked','project':project,'reason':str(exc)}
    finally:
        if private:shutil.rmtree(private,ignore_errors=True)


def _full_output(result):
    """The result keeps only the end of the output; the private log has all of it."""
    try:
        path=Path(result['log_path'])
        if path.stat().st_size>64_000_000:raise ValueError('Test output is too large to read results from')
        text=path.read_text(encoding='utf-8',errors='replace')
    except (KeyError,OSError) as exc:
        raise ValueError('Test output is unavailable') from exc
    return text.removeprefix('STDOUT\n').rpartition('\nSTDERR\n')[0]
