"""Project-local web checks and isolated browser application lifecycle."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
from urllib.parse import urlparse

import workspace_checks

MAX_BROWSER_TIMEOUT_SECONDS = 3600


def _environment(*, allow_docker=False, isolated_display_name=None):
    allowed = {'PATH','HOME','USER','LOGNAME','LANG','LC_ALL','LC_CTYPE',
               'TMPDIR','SYSTEMROOT','WINDIR','SYSTEMDRIVE','HOMEDRIVE','HOMEPATH',
               'USERPROFILE','TEMP','TMP','APPDATA','LOCALAPPDATA','PROGRAMFILES',
               'PLAYWRIGHT_BROWSERS_PATH'}
    env = {k:v for k,v in os.environ.items() if k in allowed}
    env.update(CI='true', GSETTINGS_BACKEND='memory', GASTON_E2E='true')
    from network_isolation import worker_environment
    worker_environment(env)
    if isolated_display_name is not None:env['DISPLAY']=isolated_display_name
    if allow_docker:
        # Never inherit the host's Docker endpoint. Only the scoped in-namespace
        # gateway is forwarded to the Playwright webServer and its descendants.
        import docker_gateway
        docker_gateway.environment(env, True)
    return env


def _project(root, project):
    root = Path(root).resolve()
    if project not in workspace_checks.browser_test_folders(root):
        raise ValueError('Select an existing discovered web project')
    folder = (root / project).resolve()
    if not folder.is_relative_to(root):
        raise ValueError('Web project escapes workspace')
    return folder


def _unit_script(folder):
    """The script with the unit tests; never a substitute for browser tests."""
    scripts=json.loads((folder/'package.json').read_text(encoding='utf-8')).get('scripts') or {}
    if not isinstance(scripts,dict):return None,''
    name=next((n for n in ('test:unit','test:ci','test') if isinstance(scripts.get(n),str) and scripts[n].strip()
               and not re.search(r'\b(?:playwright|cypress|maestro)\b|no test specified',scripts[n])),None)
    return name,scripts.get(name,'')


def local_scripts(folder):
    """What a web project checks by itself, in the order it runs."""
    import project_checks
    checks=list(project_checks.commands(folder.parent,folder.name)) if (folder/'package.json').is_file() else []
    test=_unit_script(folder)[0] if (folder/'package.json').is_file() else None
    return [n for n in checks if n!='build']+([test] if test else [])+[n for n in checks if n=='build']


def run_local(root, project, *, execute, local_check=None, timeout=600):
    """Lint, types, unit tests and build of one project.

    All of them run also after one failed, so that one round shows all that is wrong.
    """
    import project_checks
    root=Path(root).resolve();unit,script=None,''
    try:
        if not isinstance(project,str) or Path(project).is_absolute() or '..' in Path(project).parts:raise ValueError('Select an existing project')
        web=project in workspace_checks.browser_test_folders(root)
        folder=(root/project).resolve()
        if not web and not project_checks.applies(root,project):raise ValueError('Select an existing web project, or one with its own lint, type or build check')
        if not folder.is_relative_to(root):raise ValueError('Project escapes workspace')
        chosen=project_checks.commands(root,project)
        if web and (folder/'package.json').is_file():unit,script=_unit_script(folder)
        npm=shutil.which('npm')
        if web:names=local_scripts(folder)
        else:names=list(chosen)
        if not names:raise ValueError('This project has no unit test, lint, type or build script')
        if any(chosen.get(n,['npm'])[0]=='npm' for n in names):
            if not npm:raise ValueError('Require installed npm')
            if workspace_checks.installed_package(root, folder, '') is None and (web or _needs_packages(folder)):
                raise ValueError('Project dependencies are missing; prepare them explicitly')
        if local_check is not None:
            if not isinstance(local_check,str) or local_check not in names:
                raise ValueError('Select an exact discovered project-local check: '+', '.join(names))
            names=[local_check]
    except (OSError, ValueError, TypeError) as exc:
        return {'status':'blocked','project':project,'reason':str(exc)}
    results={};outcomes={};empty=None
    for name in names:
        args=[npm,'run',name] if name==unit or chosen[name][0]=='npm' else chosen[name]
        if name==unit and re.fullmatch(r'vitest(?:\s+watch)?', script.strip()):
            args += ['--','run']
        results[name]=result=execute(args, cwd=folder, env=_environment(), timeout=timeout)
        if result.get('exit_code') is not None:project_checks.add(outcomes,root,name,result)
        if name==unit and result.get('exit_code')==0 and re.search(r'no tests (?:found|to run)|(?<![\d.,])0 tests passed',result.get('stdout','')+'\n'+result.get('stderr',''),re.I):
            empty=name
    if empty:
        return {'status':'blocked','project':project,'checks':results,'reason':'No actual unit tests executed'}
    done=project_checks.finished(root,project,results,outcomes)
    return {**done,**({'note':'Executed selected current project scripts; not browser acceptance'} if done['status']=='pass' else {})}


def _needs_packages(folder):
    from stack_inventory import package
    return bool(package(folder/'package.json')[0])


def _backend_for(root, folder):
    # Explicit association for separate frontend and backend repositories.
    descriptor = folder/'gaston-web-e2e.json'
    if descriptor.is_file():
        if descriptor.is_symlink():
            raise ValueError('Linked web E2E descriptor')
        cfg = json.loads(descriptor.read_text(encoding='utf-8'))
        rel = cfg.get('backend_project')
        if rel is None and isinstance(cfg,dict) and cfg.get('frontend') is None:return None  # Other settings only.
        if not isinstance(rel,str) or Path(rel).is_absolute() or '..' in Path(rel).parts:
            raise ValueError('backend_project must be workspace-relative')
        candidate = (root/rel).resolve()
        if not candidate.is_relative_to(root) or not (candidate/'gaston-e2e.json').is_file():
            raise ValueError('Select a backend with an existing isolated gaston-e2e.json launcher')
        return candidate.relative_to(root).as_posix()
    # Legacy embedded suites belong to their enclosing backend only. Never
    # guess that an unrelated backend is the target of a sibling frontend.
    for parent in (folder, *folder.parents):
        if not parent.is_relative_to(root):
            break
        if (parent/'pom.xml').is_file() and (parent/'gaston-e2e.json').is_file():
            return parent.relative_to(root).as_posix()
    return None


def run_browser(root, project, *, execute, external_url=None, visible=False, managed_run=None,test_filter=None,browser_project=None,timeout_seconds=600,allow_docker=False,container_backend=None,isolated_display_name=None,docker_fixture_contract=None):
    root = Path(root).resolve()
    try:
        if type(timeout_seconds) is not int or not 1<=timeout_seconds<=MAX_BROWSER_TIMEOUT_SECONDS:
            raise ValueError(f'Browser timeout must be between 1 and {MAX_BROWSER_TIMEOUT_SECONDS} seconds')
        for label,value in (('test filter',test_filter),('Playwright project',browser_project)):
            if value is not None and (not isinstance(value,str) or not value.strip() or len(value)>1000 or value.startswith('-') or any(ord(c)<32 for c in value)):
                raise ValueError('Invalid '+label)
        if test_filter is not None and test_filter.startswith('title:') and not test_filter[6:].strip():
            raise ValueError('Provide a nonempty Playwright title regex after title:')
        folder = _project(root, project)
        configs = [folder/name for name in workspace_checks.CONFIGS if (folder/name).is_file()]
        runner = workspace_checks.installed_package(root, folder, '@playwright/test/cli.js')
        node = shutil.which('node')
        if len(configs) != 1 or runner is None or not node or not workspace_checks.has_browser_tests(root,project):
            raise ValueError('Require one Playwright config, installed local runner and real browser specs')
        config = configs[0]
        source = config.read_text(encoding='utf-8')
        backend = _backend_for(root, folder)
        descriptor=folder/'gaston-web-e2e.json'
        split=False
        container_backend_enabled=False
        if descriptor.is_file():
            data=json.loads(descriptor.read_text(encoding='utf-8'))
            split=data.get('frontend')=='playwright_webServer'
            container_backend_enabled=data.get('container_backend',False)
            if type(container_backend_enabled) is not bool:
                raise ValueError('container_backend must be a boolean')
            if container_backend_enabled and (not backend or not allow_docker or container_backend is None):
                raise ValueError('Container backend relay requires a managed backend and an available scoped Docker bridge')
            if data.get('frontend') not in (None,'playwright_webServer'):
                raise ValueError('Unsupported frontend lifecycle; use playwright_webServer')
        if docker_fixture_contract is not None and not allow_docker:
            raise ValueError('Invocation Docker fixture contract requires scoped Docker')
        if allow_docker:
            import docker_gateway
            declaration={'invocation':docker_fixture_contract} if docker_fixture_contract is not None else {}
            try:hosted=docker_gateway.requested_hosted_compatibility(root,project,'web_browser',**declaration)
            except docker_gateway.GatewayError as exc:raise ValueError(str(exc)) from exc
            if hosted and hosted['backend_port'] is not None:
                if not backend or container_backend is None:
                    raise ValueError('Hosted compatibility requires the ready private managed backend relay')
                container_backend_enabled=True
        if split and (not backend or not re.search(r"""(?:\bwebServer|'webServer'|"webServer")\s*:""",source)):
            raise ValueError('Split app requires managed backend and project-owned Playwright webServer config')
        if visible and __import__('sys').platform=='linux' and not (isinstance(isolated_display_name,str) and re.fullmatch(r':[0-9]{1,5}',isolated_display_name)):
            raise ValueError('Visible Chromium requires the private isolated display; use headless if unavailable')
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        return {'status':'blocked','project':project,'reason':str(exc)}
    def run(url=None):
        env = _environment(allow_docker=allow_docker,isolated_display_name=isolated_display_name if visible else None)
        if url:
            env['AGENTIC_TEST_API_BASE_URL']=url
            if split:
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
                env.update(PLAYWRIGHT_BASE_URL=f'http://127.0.0.1:{port}', GASTON_WEB_PORT=str(port), GASTON_API_BASE_URL=url)
            else:env['PLAYWRIGHT_BASE_URL']=url
        argv=[node,str(runner),'test','--config',str(config)]
        if visible:argv.append('--headed')
        if browser_project is not None:argv.extend(['--project',browser_project])
        if test_filter is not None:
            if test_filter.startswith('title:'):argv.append('--grep='+test_filter[6:])
            else:argv.append(test_filter)
        try:
            if url and container_backend_enabled:
                with container_backend(url) as container_url:
                    env['GASTON_CONTAINER_API_BASE_URL']=container_url
                    result = execute(argv,cwd=folder,env=env,timeout=timeout_seconds)
            else:
                result = execute(argv,cwd=folder,env=env,timeout=timeout_seconds)
        except (OSError,ValueError,RuntimeError) as exc:
            return {'status':'blocked','project':project,'reason':str(exc),'backend_url':url}
        return {'status':'pass' if result.get('exit_code')==0 else 'blocked' if result.get('exit_code') is None else 'fail',
                'project':project,'evidence':result,'visible':visible,'frontend_url':env.get('PLAYWRIGHT_BASE_URL'),'backend_url':url,
                **({'container_backend_url':env['GASTON_CONTAINER_API_BASE_URL']} if 'GASTON_CONTAINER_API_BASE_URL' in env else {})}
    # Prefer Playwright's own lifecycle for a self-contained test config.
    # Config and tests are trusted project code, not arbitrary remote URLs.
    if re.search(r"""(?:\bwebServer|'webServer'|"webServer")\s*:""", source) and backend is None:
        result = run()
        return {**result,'lifecycle':'playwright_webServer'}
    if backend is not None:
        import managed_backend
        launcher = managed_backend.run if managed_run is None else managed_run
        result = launcher(root,backend,browser_check=run)
        return {**result,'project':project,'backend_project':backend,'lifecycle':'managed_backend_and_playwright_webServer' if split else 'managed_backend'}
    if external_url:
        try:
            parsed=urlparse(external_url)
            if parsed.scheme not in ('http','https') or parsed.hostname not in ('127.0.0.1','localhost','::1') or parsed.username or parsed.password:
                raise ValueError('Only a loopback external test app is supported')
        except ValueError as exc:
            return {'status':'blocked','project':project,'reason':str(exc)}
        return {**run(external_url),'lifecycle':'external_loopback'}
    return {'status':'blocked','project':project,
            'reason':'No isolated startup contract: configure Playwright webServer or gaston-web-e2e.json with backend_project. Do not restart Lead or export variables to repair this.'}


def execute_with_diagnostics(argv, *, cwd, env, timeout, local, run=None):
    """Retain failure traces privately without changing app or test source.

    `run` replaces the owned runner for a check that is not in an isolated worker.
    """
    import tempfile
    from platform_compat import protect_private_path
    local=Path(local)
    artifact_dir=None
    try:
        parent=local/'browser-traces'
        parent.mkdir(mode=0o700,parents=True,exist_ok=True)
        if parent.is_symlink():raise OSError('Linked browser trace directory')
        if os.name!='nt':parent.chmod(0o700)
        protect_private_path(parent)
        artifact_dir=Path(tempfile.mkdtemp(prefix='run-',dir=parent))
        protect_private_path(artifact_dir)
    except (OSError,ValueError,RuntimeError):
        artifact_dir=None
    command=[*argv,'--trace','retain-on-failure','--output',str(artifact_dir)] if artifact_dir else argv
    started=__import__('time').monotonic()
    if run is not None:result=run(command,cwd=cwd,env=env,timeout=timeout)
    else:result=execute_owned(command,cwd=cwd,env=env,timeout=timeout,log_dir=local/'verification-logs')
    info={'elapsed_ms':round((__import__('time').monotonic()-started)*1000),
          'trace_mode':'retain-on-failure' if artifact_dir else 'unavailable',
          'exit_code':result.get('exit_code')}
    if artifact_dir:
        # Return only the directory and count; traces can contain sensitive
        # test screenshots or request data and are never uploaded by Gaston.
        try:info['trace_count']=sum(1 for p in artifact_dir.rglob('trace.zip') if p.is_file() and not p.is_symlink())
        except OSError:info['trace_count']=None
        info['artifact_dir']=str(artifact_dir)
        import housekeeping
        housekeeping.plain_names(artifact_dir)
    result['browser_diagnostics']=info
    return result


def execute_owned(argv, *, cwd, env, timeout, log_dir=None):
    """Playwright webServer and browser processes belong to this invocation."""
    from platform_compat import communicate_owned, popen_kwargs, stop_owned
    proc=None
    result={'exit_code':None}
    try:
        proc=subprocess.Popen(argv,cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True,**popen_kwargs())
        out,err=communicate_owned(proc,timeout)
        from platform_compat import persist_verification_log
        log_path=persist_verification_log(log_dir,out,err)
        result.update(exit_code=proc.returncode,stdout=out[-9000:],stderr=err[-9000:])
        if log_path:result['log_path']=log_path
    except (OSError,subprocess.TimeoutExpired) as exc:
        if isinstance(exc,subprocess.TimeoutExpired):
            from platform_compat import persist_verification_log
            log_path=persist_verification_log(log_dir,exc.stdout or '',exc.stderr or '')
            if log_path:result['log_path']=log_path
        result['reason']=type(exc).__name__
    finally:
        if proc:
            try:stop_owned(proc,isolated_group=True)
            except (OSError,RuntimeError,subprocess.TimeoutExpired):
                result.update(exit_code=None,reason='Owned browser process cleanup failed')
    return result
