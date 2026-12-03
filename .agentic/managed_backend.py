"""Run an actual project-owned Spring Boot test launcher and curl suite.

A domain-specific launcher must supply isolated database/provider fixtures. No
production credentials, arbitrary shell, or guessed application configuration.
The launch process and all its children belong to this one invocation.
"""
from __future__ import annotations
from project_layout import project_root, project_state, project_state_name, runtime_script, runtime_manifest, central_mode
import errno, json, os, re, shutil, signal, socket, subprocess, sys, tempfile, time
from pathlib import Path
import backend_runner

DESCRIPTOR='gaston-e2e.json'
# Shared by managed API and browser launches. The browser worker reserves
# 300 seconds outside the test suite for startup and teardown.
DEFAULT_STARTUP_TIMEOUT = 240

def _inside(parent, value):
    if not isinstance(value,str) or Path(value).is_absolute() or '..' in Path(value).parts:
        raise ValueError('Expected a project-relative file')
    path=(parent/value).resolve()
    if not path.is_relative_to(parent) or not path.is_file() or (parent/value).is_symlink():
        raise ValueError('Missing or unsafe project test file: '+value)
    return path

def descriptor(project):
    cfg=json.loads(_inside(project,DESCRIPTOR).read_text())
    if not isinstance(cfg,dict):raise ValueError('Invalid E2E descriptor')
    main=cfg.get('main_class','')
    if not isinstance(main,str) or not re.fullmatch(r'[A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)+',main,re.ASCII):
        raise ValueError('A fully qualified test-source main_class is required')
    _inside(project,'src/test/java/'+main.replace('.','/')+'.java')
    suite=_inside(project,cfg.get('suite'))
    cases=json.loads(suite.read_text()).get('cases',[])
    if not isinstance(cases,list) or not cases or not any(isinstance(c,dict) and (c.get('expect_json') or c.get('capture_json')) for c in cases):
        raise ValueError('A real application suite with JSON assertions is required')
    path=cfg.get('readiness_path','')
    if not isinstance(path,str) or not re.fullmatch(r'/[A-Za-z0-9_./-]+',path) or path.startswith('//'):
        raise ValueError('Invalid readiness path')
    status=cfg.get('readiness_status',200)
    if type(status) is not int or not 200<=status<300:raise ValueError('Readiness must expect a 2xx response')
    driver=None
    if cfg.get('scenario_driver') is not None:
        driver=_inside(project,cfg['scenario_driver'])
        if not driver.relative_to(project).as_posix().startswith('src/test/') or driver.suffix!='.py':
            raise ValueError('Optional scenario_driver must be a reviewed Python test under src/test/')
    return main,suite,path,status,driver

def scenario_timeout(project, default=240):
    """Optional bounded, project-owned budget for the stateful scenario driver.

    The HTTP assertion suite still uses the runner's original suite timeout.
    Only real JSON integers are permitted; booleans and unbounded values
    cannot silently disable the managed verification gate.
    """
    cfg=json.loads(_inside(project,DESCRIPTOR).read_text(encoding='utf8'))
    value=cfg.get('scenario_driver_timeout_seconds',default)
    if type(value) is not int or not 1<=value<=600:
        raise ValueError('scenario_driver_timeout_seconds must be an integer from 1 to 600')
    return value

def local_docker_environment(env):
    """Forward only a local Docker endpoint for an approved host run."""
    endpoint=os.environ.get('DOCKER_HOST')
    context=os.environ.get('DOCKER_CONTEXT')
    for key in tuple(env):
        if key.startswith('DOCKER_'):env.pop(key,None)
    docker=shutil.which('docker')
    if docker and (context or not endpoint):
        # Context inspection reads local CLI metadata, not the Docker daemon.
        try:
            checked=subprocess.run([docker,'context','inspect','--format','{{.Endpoints.docker.Host}}',*([context] if context else [])],
                                   capture_output=True,text=True,timeout=10)
        except (OSError,subprocess.TimeoutExpired) as exc:
            raise ValueError('Cannot inspect the configured Docker context') from exc
        if checked.returncode or not checked.stdout.strip():
            raise ValueError('Cannot identify the configured local Docker endpoint')
        endpoint=checked.stdout.strip()
    if endpoint:
        if not (endpoint.startswith('unix:///') or (os.name=='nt' and re.fullmatch(r'npipe:////\./pipe/[A-Za-z0-9_.-]+',endpoint))):
            raise ValueError('Native E2E requires a local Docker endpoint, not a remote Docker host')
        if any(ord(c)<32 for c in endpoint):raise ValueError('Invalid Docker endpoint')
        env['DOCKER_HOST']=endpoint
    # If no CLI or explicit endpoint exists, leave local socket discovery to the
    # project's client. Host execution is not an OS sandbox.
    return env


def _env(root,jdk,*,allow_docker=True,native_docker=False):
    # Keep only ordinary process/build/Docker settings. No inherited app,
    # database, provider, auth tokens or production environment variables.
    allowed={'PATH','HOME','USER','LOGNAME','LANG','LC_ALL','LC_CTYPE','TMPDIR','XDG_RUNTIME_DIR','DOCKER_HOST','DOCKER_CONTEXT','DOCKER_CONFIG','DOCKER_TLS_VERIFY','DOCKER_CERT_PATH','SYSTEMROOT','WINDIR','SYSTEMDRIVE','HOMEDRIVE','HOMEPATH','USERPROFILE','TEMP','TMP','APPDATA','LOCALAPPDATA','PROGRAMFILES'}
    env={k:v for k,v in os.environ.items() if k in allowed}
    # Online approved launchers may use local Testcontainers; offline workers cannot.
    if native_docker:
        local_docker_environment(env)
    else:
        if env.get('DOCKER_HOST') and not (env['DOCKER_HOST'].startswith('unix://') or (os.name=='nt' and env['DOCKER_HOST']=='npipe:////./pipe/docker_engine')):
            raise ValueError('Managed E2E requires a local Docker socket, not a remote Docker host')
        env.pop('DOCKER_CONTEXT',None)
        if not allow_docker:
            for key in tuple(env):
                if key.startswith('DOCKER_'):env.pop(key,None)
        if allow_docker and not env.get('DOCKER_HOST') and os.name!='nt':
            rootless=Path(env.get('XDG_RUNTIME_DIR','/nonexistent'))/'docker.sock'
            env['DOCKER_HOST']='unix://'+str(rootless if rootless.is_socket() else Path('/var/run/docker.sock'))
    cache=project_state(root)/'local/backend-dependencies';cache.mkdir(parents=True,exist_ok=True)
    env.update(MAVEN_USER_HOME=str(cache/'maven-user'),CI='true',SPRING_PROFILES_ACTIVE='gaston-e2e',GASTON_E2E='true')
    if jdk:
        env['JAVA_HOME']=jdk['home'];env['PATH']=str(Path(jdk['home'])/'bin')+os.pathsep+env.get('PATH','')
    return env,cache

def _launch(cmd,*,cwd,env,log):
    from platform_compat import WINDOWS,prepare_subprocess,popen_kwargs,_WindowsVerificationJob
    command,child_env,_=prepare_subprocess(cmd,env)
    kwargs=dict(cwd=cwd,env=child_env,stdout=log,stderr=subprocess.STDOUT,close_fds=True,**popen_kwargs())
    if not WINDOWS:
        return subprocess.Popen(command,stdin=subprocess.DEVNULL,**kwargs),None
    # Assign a gate to a private job before the Maven shim may create children.
    # This also retains ownership if the PowerShell/CMD parent exits early.
    job=_WindowsVerificationJob()
    proc=None;assigned=False
    gate=("import json,subprocess,sys\n"
          "if sys.stdin.buffer.read(1)!=b'1':sys.exit(125)\n"
          "try:sys.exit(subprocess.call(json.loads(sys.argv[1]),stdin=subprocess.DEVNULL))\n"
          "except OSError as exc:print(str(exc),file=sys.stderr);sys.exit(127)\n")
    try:
        proc=subprocess.Popen([sys._base_executable,'-I','-c',gate,json.dumps(command)],
                              stdin=subprocess.PIPE,**kwargs)
        job.assign(proc);assigned=True
        proc.stdin.write(b'1');proc.stdin.close()
        return proc,job
    except BaseException:
        try:
            if assigned:job.stop()
            elif proc is not None:
                if proc.stdin and not proc.stdin.closed:proc.stdin.close()
                if proc.poll() is None:proc.kill()
            if proc is not None:proc.wait(timeout=5)
        finally:job.close()
        raise


def _application_running(proc,job=None):
    code=proc.poll()
    if code is None:return True
    # A successful command shim can return while its server still runs.
    # The private Windows job is the authoritative owned descendant set.
    # Never accept a failed launcher or a server outside the owned job.
    return code==0 and job is not None and job.active_processes()>0


def _wait_for_readiness(proc, job, *, curl, base, ready_path, ready_status, env, startup_timeout):
    """Preserve pre-cleanup readiness facts, independently of final teardown."""
    started=time.monotonic()
    deadline=started+startup_timeout
    probes=0
    probe_timeouts=0
    last_code=last_status=None
    outcome='STARTUP_DEADLINE_EXCEEDED'
    while True:
        if not _application_running(proc,job):
            outcome='STARTUP_LAUNCHER_EXITED'
            break
        remaining=deadline-time.monotonic()
        if remaining<=0:
            break
        probes+=1
        try:
            check=subprocess.run([curl,'--disable','--silent','--noproxy','*','--max-time',
                str(min(2,remaining)),'--output',os.devnull,'--write-out','%{http_code}',base+ready_path],
                capture_output=True,text=True,timeout=min(4,remaining),env=env)
        except subprocess.TimeoutExpired:
            probe_timeouts+=1
            last_code=last_status=None
        else:
            status=check.stdout.strip()
            last_code=check.returncode
            last_status=int(status) if re.fullmatch(r'[0-9]{3}',status) else None
            if check.returncode==0 and last_status==ready_status and _application_running(proc,job):
                outcome='READY'
                break
        remaining=deadline-time.monotonic()
        if remaining>0:
            time.sleep(min(.5,remaining))
    return {'startup_outcome':outcome,'startup_timeout_seconds':startup_timeout,
            'startup_elapsed_seconds':round(time.monotonic()-started,3),
            'startup_exit_code':proc.poll(),'readiness_curl_exit_code':last_code,
            'readiness_last_http_status':last_status,'readiness_probe_count':probes,
            'readiness_probe_timeouts':probe_timeouts,
            'owned_application_processes':job.active_processes() if job is not None else None}


def _stop(proc,job=None):
    # Never signal a PID taken from an untrusted file.
    from platform_compat import stop_owned
    if job is None:
        stop_owned(proc, isolated_group=True, grace_seconds=10)
        return
    try:
        job.stop()
        proc.wait(timeout=5)
    finally:job.close()

def _windows_listener_present(port):
    """Read the OS TCP listener table; never signal a PID found by port."""
    import psutil
    try:
        return any(entry.status==psutil.CONN_LISTEN and entry.laddr
                   and entry.laddr.port==port
                   and entry.laddr.ip.split('%',1)[0] in
                       ('127.0.0.1','0.0.0.0','::','::ffff:127.0.0.1','::ffff:7f00:1')
                   for entry in psutil.net_connections(kind='tcp'))
    except (psutil.Error,OSError) as exc:
        raise RuntimeError('Windows listener table unavailable: '+type(exc).__name__) from exc


def _confirm_endpoint_closed(port, *, timeout=10):
    """Confirm endpoint closure separately from owned process termination.

    Windows can time out a connection to an unused port before returning
    WSAECONNREFUSED. Require an empty OS listener table as well as a failed
    connection there. On POSIX, require actual connection refusal. Never
    consider a timeout alone proof of closure.
    """
    from platform_compat import WINDOWS
    refused={errno.ECONNREFUSED,10061}
    pending={errno.ETIMEDOUT,errno.EWOULDBLOCK,errno.EINPROGRESS,10035,10060}
    deadline=time.monotonic()+timeout
    while True:
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as probe:
            probe.settimeout(2 if WINDOWS else .25)
            try:
                result=probe.connect_ex(('127.0.0.1',port))
            except OSError as exc:
                result=exc.errno
                if isinstance(exc,TimeoutError):result=errno.ETIMEDOUT
        listening=_windows_listener_present(port) if WINDOWS else None
        if ((not WINDOWS and result in refused) or
                (WINDOWS and not listening and result in refused | pending)):
            return
        if time.monotonic()>=deadline:
            raise RuntimeError(f'Managed loopback endpoint closure could not be confirmed (socket={result}, listener={listening})')
        time.sleep(.05)


def run(root,relative_path,*,startup_timeout=DEFAULT_STARTUP_TIMEOUT,suite_timeout=240,browser_check=None,
        allow_network=False,explicit_developer_approval=False,approval_quote='',allow_docker=False):
    """Keep app, readiness requests and scenario driver in one boundary."""
    options = dict(startup_timeout=startup_timeout, suite_timeout=suite_timeout,
                   allow_network=allow_network, explicit_developer_approval=explicit_developer_approval,
                   approval_quote=approval_quote)
    if allow_network and allow_docker:
        return {'status':'blocked','reason':'Network and scoped Docker approvals are mutually exclusive'}
    if allow_network:
        return _run(root, relative_path, browser_check=browser_check, **options)
    import network_isolation
    if browser_check is not None:
        return network_isolation.blocked('Managed browser callback requires a shared isolated browser lifecycle')
    return network_isolation.run_worker('api', root, relative_path, options=options,
                                        timeout=startup_timeout + suite_timeout + 660,
                                        **({'allow_docker':True} if allow_docker else {}))


def _run(root,relative_path,*,startup_timeout=DEFAULT_STARTUP_TIMEOUT,suite_timeout=240,browser_check=None,
        allow_network=False,explicit_developer_approval=False,approval_quote='',database_env=None,scoped_docker=False,native_docker=False):
    root=Path(root).resolve()
    network_allowed=bool(allow_network)
    if network_allowed and (explicit_developer_approval is not True or not isinstance(approval_quote,str) or not approval_quote.strip()):
        return {'status':'blocked','project':relative_path,'managed_application':False,
                'reason':'Online backend verification requires explicit developer approval',
                'network_allowed':False,'network_policy':'offline','network_usage':'not_used_by_build_tool','network_attempted':False,
                'network_scope':'Maven dependency resolution only; application and test code are not OS-network-isolated'}
    try:
        if not isinstance(relative_path,str) or Path(relative_path).is_absolute() or '..' in Path(relative_path).parts:raise ValueError('Choose a workspace-relative Maven project')
        project=(root/relative_path).resolve()
        if not project.is_relative_to(root) or not (project/'pom.xml').is_file():raise ValueError('Choose an existing Maven Spring Boot project')
        main,suite,ready_path,ready_status,driver=descriptor(project)
        driver_budget=scenario_timeout(project,min(suite_timeout,600)) if driver is not None else suite_timeout
        curl=shutil.which('curl')
        if not curl:raise ValueError('curl is missing')
        jdk=backend_runner.select_jdk(backend_runner.required_java_release(project),backend_runner.installed_jdks())
        if not jdk:raise ValueError('Compatible JDK unavailable')
        import offline_postgres
        if native_docker and scoped_docker:
            raise ValueError('Native Docker and scoped Docker are mutually exclusive')
        env,cache=_env(root,jdk,allow_docker=network_allowed or native_docker,**({'native_docker':True} if native_docker else {}))
        offline_postgres.clean_environment(env, database_env)
        if scoped_docker:
            import docker_gateway
            docker_gateway.environment(env,True)
        wrapper=project/('mvnw.cmd' if os.name=='nt' else 'mvnw')
        binary=str(wrapper) if wrapper.is_file() else shutil.which('mvn')
        if not binary:raise ValueError('Maven unavailable')
        if not network_allowed and wrapper.is_file() and not backend_runner._wrapper_distribution_cached(
                project/'.mvn/wrapper/maven-wrapper.properties',Path(env['MAVEN_USER_HOME']),'maven'):
            return {'status':'blocked','project':relative_path,'managed_application':False,
                    'reason_code':'DEPENDENCY_RESOLUTION_UNAVAILABLE',
                    'reason':'Pinned Maven Wrapper distribution cannot be verified as cached; online fallback requires explicit approval',
                    'network_allowed':False,'network_policy':'offline','network_usage':'not_used_by_build_tool','network_attempted':False,
                'network_scope':'Maven dependency resolution only; application and test code are not OS-network-isolated'}
    except (ValueError,OSError,AttributeError) as exc:
        return {'status':'blocked','project':relative_path,'reason':str(exc),'managed_application':False,
                'network_allowed':network_allowed,'network_policy':'approved_online' if network_allowed else 'offline',
                'network_usage':'unknown' if network_allowed else 'not_used_by_build_tool','network_attempted':False,
                'network_scope':'Maven dependency resolution only; application and test code are not OS-network-isolated'}
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    base=f'http://127.0.0.1:{port}'
    env['AGENTIC_TEST_API_BASE_URL']=base
    cmd=[binary,'-B','-ntp',f'-Dmaven.repo.local={cache/"maven-repository"}']
    if not network_allowed:cmd.append('-o')
    cmd += ['-Dspring-boot.run.main-class='+main,'-Dspring-boot.run.profiles=gaston-e2e',
            f'-Dspring-boot.run.arguments=--server.address=127.0.0.1 --server.port={port}',
            'test-compile','spring-boot:test-run']
    local=project_state(root)/'local';local.mkdir(parents=True,exist_ok=True)
    result={'status':'blocked','project':relative_path,'managed_application':False,
            'network_allowed':network_allowed,'network_policy':'approved_online' if network_allowed else 'offline',
            'network_usage':'unknown',
            'network_attempted':None,
            'network_scope':'Maven dependency resolution only; application and test code are not OS-network-isolated'}
    proc=job=None
    captured_stdout='';captured_stderr=''
    # Private fixture logs may include test OTPs. Never send raw logs through MCP.
    with tempfile.TemporaryDirectory(prefix='gaston-e2e-',dir=local) as td:
        try:
            with open(Path(td)/'startup.log','wb') as log:
                proc,job=_launch(cmd,cwd=project,env=env,log=log)
                readiness=_wait_for_readiness(proc,job,curl=curl,base=base,ready_path=ready_path,
                    ready_status=ready_status,env=env,startup_timeout=startup_timeout)
                result.update(readiness)
                if readiness['startup_outcome']!='READY':
                    reason=('Managed backend launcher exited before HTTP readiness'
                            if readiness['startup_outcome']=='STARTUP_LAUNCHER_EXITED'
                            else 'Managed backend exceeded its HTTP readiness startup deadline')
                    result.update(reason=reason,reason_code=readiness['startup_outcome'])
                elif browser_check is not None:
                    # Fresh isolated application; do not consume one-time setup
                    # tokens with the API scenarios before the browser suite.
                    browser=browser_check(base)
                    result.update(status=browser['status'],managed_application=True,readiness_http_status=ready_status,browser=browser)
                else:
                    checked=subprocess.run([sys.executable,str(Path(__file__).with_name('api_checks.py')),str(suite)],cwd=project,env=env,capture_output=True,text=True,timeout=suite_timeout)
                    captured_stdout=checked.stdout or '';captured_stderr=checked.stderr or ''
                    # Expose only the numeric aggregate, not raw scenario output.
                    counts=re.findall(r'^API checks: (\d+)/(\d+) passed$',captured_stdout,re.M)
                    if counts:
                        passed,total=map(int,counts[-1])
                        result['summary']=f'API checks: {passed}/{total} passed'
                        result['api_test_counts']={'passed':passed,'total':total}
                    result.update(status='pass' if checked.returncode==0 else 'blocked' if checked.returncode==2 else 'fail',managed_application=True,readiness_http_status=ready_status,exit_code=checked.returncode,suite=suite.relative_to(project).as_posix())
                    if checked.returncode==0 and driver is not None:
                        # Allows real nonce signing/TOTP/other stateful protocol tests
                        # without inventing a generic authentication protocol. Only
                        # project-owned test code, reviewed by the Lead, is executed.
                        # The driver emits exit status and must never print secrets.
                        extra=subprocess.run([sys.executable,str(driver)],cwd=project,env=env,capture_output=True,text=True,timeout=driver_budget)
                        captured_stdout+='\nSCENARIO STDOUT\n'+(extra.stdout or '')
                        captured_stderr+='\nSCENARIO STDERR\n'+(extra.stderr or '')
                        result['scenario_driver_timeout_seconds']=driver_budget
                        result.update(scenario_driver=driver.relative_to(project).as_posix(),scenario_driver_exit_code=extra.returncode)
                        if extra.returncode!=0:
                            (Path(td)/'scenario.log').write_text(extra.stdout[-32000:]+'\n'+extra.stderr[-32000:],encoding='utf8')
                            result.update(status='fail',reason='Stateful application scenario driver failed')
        except (OSError,RuntimeError,subprocess.TimeoutExpired) as exc:
            result.update(status='blocked',reason='Managed backend launch/check did not complete: '+type(exc).__name__)
        finally:
            try:
                startup_text=(Path(td)/'startup.log').read_text(encoding='utf8',errors='replace')
                if not network_allowed and result['status'] != 'pass' and offline_postgres.docker_blocked(startup_text):
                    result.update(status='blocked',reason_code='LOCAL_DOCKER_UNAVAILABLE_OFFLINE',
                                  reason=offline_postgres.DOCKER_REMEDY)
                result['network_usage']=backend_runner.dependency_network_usage(startup_text,'',network_allowed)
                result['network_attempted']=backend_runner.dependency_network_attempted(result['network_usage'])
                from platform_compat import persist_verification_log
                log_path=persist_verification_log(local/'verification-logs',startup_text,captured_stdout+'\n'+captured_stderr)
                if log_path:result['log_path']=Path(log_path).resolve().relative_to(root).as_posix()
            except (OSError,ValueError):
                result['network_usage']='unknown'
                result['network_attempted']=None
            if proc:
                phase='owned_processes'
                try:
                    _stop(proc,job)
                    phase='loopback_listener'
                    _confirm_endpoint_closed(port)
                    result['process_cleanup']='complete'
                    result['endpoint_cleanup']='confirmed_closed'
                except (OSError,RuntimeError,subprocess.TimeoutExpired) as exc:
                    result.update(status='blocked',process_cleanup='failed',endpoint_cleanup='unconfirmed',
                                  cleanup_failure_phase=phase,cleanup_error=str(exc)[:300],
                                  reason='Could not confirm owned application termination and loopback endpoint closure')
            if result['status']!='pass':
                # Preserve private synthetic-test diagnostics for the Lead to
                # inspect locally; never dump raw fixture OTPs/tokens into MCP.
                try:
                    failures=local/'managed-backend-failures'
                    failures.mkdir(mode=0o700,exist_ok=True)
                    if failures.is_symlink() or not failures.resolve().is_relative_to(local.resolve()):
                        raise OSError('Unsafe log directory')
                    for name in ('startup.log','scenario.log'):
                        source=Path(td)/name
                        if not source.is_file():continue
                        with source.open('rb') as stream:
                            stream.seek(max(0,os.fstat(stream.fileno()).st_size-65536))
                            tail=stream.read(65536)
                        fd,target=tempfile.mkstemp(prefix=name.split('.')[0]+'-',suffix='.log',dir=failures)
                        with os.fdopen(fd,'wb') as dest:dest.write(tail)
                        result[name.split('.')[0]+'_diagnostic_log']=Path(target).relative_to(root).as_posix()
                except OSError:pass
    return result
