"""Opt-in scoped Docker gateway for cached disposable TCP test fixtures.

No daemon socket is passed into the test worker. Only a narrow Docker API subset
is available, with an internal isolated bridge and owned container cleanup.
Trusted local images only; not a filesystem or malicious-code sandbox.
"""
from __future__ import annotations
from contextlib import contextmanager
from dataclasses import dataclass
import http.client
import http.server
import ipaddress
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import select
import socket
import socketserver
import stat
import tarfile
import sys
import tempfile
import threading
import time
from urllib.parse import quote, unquote, urlsplit, urlencode, parse_qsl

RELAY_IMAGE='python:3.12-alpine'
HOST='127.0.0.2'
API_PORT=2375
LABEL='io.gaston.offline-run'
MAX_BODY=4*1024*1024
MAX_RESPONSE=32*1024*1024
MAX_PORTS=2048
FIRST_VIRTUAL_PORT=30000
# Docker wait/log streams may be silent for the full bounded browser run.
# The worker's overall deadline and owned-container cleanup still apply.
API_STREAM_IDLE_SECONDS=4200
CONTAINER_BACKEND_PORT=18080
FIXTURE_DESCRIPTOR='gaston-docker-fixtures.json'
MAX_FIXTURE_BYTES=16*1024*1024
MAX_FIXTURE_ENTRIES=1024
MAX_FIXTURE_FOLDERS=8  # combined folder and file declarations
FIXTURE_FILE_ENTRY='fixture-file'
GREETING=b'GASTON-DOCKER-GATEWAY-1\n'
ID_RE=re.compile(r'[a-f0-9]{64}\Z')
ENV={'DOCKER_HOST':f'tcp://{HOST}:{API_PORT}',
     'TESTCONTAINERS_HOST_OVERRIDE':HOST,'TESTCONTAINERS_RYUK_DISABLED':'true',
     'TESTCONTAINERS_CHECKS_DISABLE':'true','TESTCONTAINERS_REUSE_ENABLE':'false'}

class GatewayError(RuntimeError):pass
class Denied(GatewayError):pass

# Fixed, non-sensitive diagnostics for actual container-create requests.
CONTRACT_ISSUES={
    'DOCKER_FIXTURE_DECLARATION_REQUIRED': 'Host mounts are forbidden; no declared Docker fixture matches. Supply reviewed read-only files/folders in the browser invocation or gaston-docker-fixtures.json.',
    'DOCKER_FIXTURE_PAIR_UNDECLARED': 'Docker fixture mount was not explicitly declared. Match the exact reviewed source and target in the browser invocation or gaston-docker-fixtures.json.',
    'DOCKER_HOST_NETWORK_FORBIDDEN': 'Host networking is forbidden. Use scoped virtual TCP ports and the private backend relay, or supply the reviewed legacy hosted compatibility contract in the browser invocation.',
    'DOCKER_FIXTURE_SOURCE_UNAVAILABLE': 'A declared generated fixture was not safely snapshotable at container creation.',
    'DOCKER_HOSTED_PORT_UNAVAILABLE': 'The hosted container did not establish exactly one unambiguous private IPv4 web listener.',
}

class ContractDenied(Denied):
    def __init__(self,codes):
        self.codes=tuple(sorted(set(codes)))
        super().__init__(' '.join(CONTRACT_ISSUES[code] for code in self.codes))


def environment(env,enabled):
    if enabled:
        for key in tuple(env):
            if key.startswith(('DOCKER_','TESTCONTAINERS_')):env.pop(key,None)
        env.update(ENV)
    return env

def local_socket():
    if sys.platform!='linux':raise GatewayError('Scoped offline Docker requires Linux')
    default=Path('/var/run/docker.sock')
    runtime=Path(os.environ.get('XDG_RUNTIME_DIR','/nonexistent'))/'docker.sock'
    supplied=os.environ.get('DOCKER_HOST')
    if supplied:
        if not supplied.startswith('unix://'):raise GatewayError('Remote Docker hosts are not supported')
        path=Path(supplied[7:])
        if not path.is_absolute() or path.resolve() not in (default.resolve(),runtime.resolve()):
            raise GatewayError('Only standard local or rootless Docker sockets are supported')
    else:
        if os.environ.get('DOCKER_CONTEXT') not in (None,'','default','rootless'):
            raise GatewayError('Select a local Docker daemon, not a remote context')
        path=runtime if runtime.is_socket() else default
    if not path.is_socket():raise GatewayError('Local Docker socket unavailable')
    return str(path.resolve())

class UnixHTTP(http.client.HTTPConnection):
    def __init__(self,path,timeout=30):
        super().__init__('localhost',timeout=timeout);self.path=str(path)
    def connect(self):
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout);self.sock.connect(self.path)

def request(path,method,target,data=None,timeout=30):
    conn=UnixHTTP(path,timeout)
    try:
        body=data if isinstance(data,bytes) else None if data is None else json.dumps(data).encode()
        headers={'Content-Type':'application/x-tar' if isinstance(data,bytes) else 'application/json'} if data is not None else {}
        conn.request(method,target,body=body,headers=headers)
        reply=conn.getresponse();raw=reply.read(MAX_RESPONSE+1)
        if len(raw)>MAX_RESPONSE:raise GatewayError('Docker response exceeds bound')
        return reply.status,dict(reply.getheaders()),raw
    finally:conn.close()

def parsed(raw):return json.loads(raw.decode('utf-8'))

def empty(v):return v is None or v is False or v=='' or v==[] or v=={} or type(v) is int and v==0

def _default_host_field(name, value):
    """Recognize exact no-op Docker CLI defaults; never forward them."""
    if value is None:
        return True
    if name == 'ConsoleSize':
        return (isinstance(value, list) and len(value) == 2
                and all(type(n) is int and n == 0 for n in value))
    if name == 'MemorySwappiness':
        return type(value) is int and value == -1
    if name == 'LogConfig':
        return (isinstance(value, dict) and not set(value) - {'Type', 'Config'}
                and value.get('Type') in (None, '')
                and value.get('Config') in (None, {}))
    if name == 'RestartPolicy':
        return (isinstance(value, dict) and not set(value) - {'Name', 'MaximumRetryCount'}
                and value.get('Name') in (None, '', 'no')
                and (value.get('MaximumRetryCount') is None
                     or type(value['MaximumRetryCount']) is int and value['MaximumRetryCount'] == 0))
    return False


def _default_endpoint_ipam(value):
    if value is None or value == {}:
        return True
    return (isinstance(value, dict) and not set(value) - {'IPv4Address', 'IPv6Address', 'LinkLocalIPs'}
            and value.get('IPv4Address') in (None, '') and value.get('IPv6Address') in (None, '')
            and value.get('LinkLocalIPs') in (None, []))


def _default_networking(value, *, names=('default','bridge')):
    """Accept only an unconfigured built-in bridge endpoint, then discard it."""
    if value is None or value == {}:
        return True
    if not isinstance(value, dict) or set(value) != {'EndpointsConfig'}:
        return False
    endpoints = value['EndpointsConfig']
    if endpoints is None or endpoints == {}:
        return True
    if not isinstance(endpoints, dict) or len(endpoints) != 1:
        return False
    name, settings = next(iter(endpoints.items()))
    if name not in names or not isinstance(settings, dict):
        return False
    strings = {'MacAddress', 'NetworkID', 'EndpointID', 'Gateway',
               'IPAddress', 'IPv6Gateway', 'GlobalIPv6Address'}
    sequences = {'Links', 'Aliases', 'DNSNames'}
    integers = {'IPPrefixLen', 'GlobalIPv6PrefixLen', 'GwPriority'}
    for key, item in settings.items():
        if key in strings and item in (None, ''):
            continue
        if key in sequences and item in (None, []):
            continue
        if key == 'IPAMConfig' and _default_endpoint_ipam(item):
            continue
        if key == 'DriverOpts' and item in (None, {}):
            continue
        if key in integers and (item is None or type(item) is int and item == 0):
            continue
        return False
    return True


def _fixture_part(part):
    return (bool(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._ -]{0,127}',part))
            and part.lower() not in {'credentials.json','secrets','id_rsa','id_ed25519','password','passwords'})


def _fixture_archive(project, parts):
    """Snapshot ordinary files by directory descriptors; never follow links."""
    if sys.platform!='linux':
        raise GatewayError('Docker fixture snapshots require Linux')
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
    current=os.open(project,flags)
    out=io.BytesIO()
    count=total=0
    try:
        for part in parts:
            child=os.open(part,flags,dir_fd=current)
            os.close(current)
            current=child
        with tarfile.open(fileobj=out,mode='w',format=tarfile.PAX_FORMAT) as archive:
            def walk(fd,prefix='',depth=0):
                nonlocal count,total
                if depth>20:raise Denied('Docker fixture directory is too deep')
                for name in sorted(os.listdir(fd)):
                    if not _fixture_part(name):raise Denied('Unsafe or private Docker fixture path')
                    count+=1
                    if count>MAX_FIXTURE_ENTRIES:raise Denied('Docker fixture has too many entries')
                    rel=prefix+name
                    info=os.stat(name,dir_fd=fd,follow_symlinks=False)
                    entry=tarfile.TarInfo(rel);entry.mtime=0
                    if stat.S_ISDIR(info.st_mode):
                        child=os.open(name,flags,dir_fd=fd)
                        try:
                            actual=os.fstat(child)
                            if (actual.st_dev,actual.st_ino)!=(info.st_dev,info.st_ino):
                                raise Denied('Docker fixture directory changed')
                            entry.type=tarfile.DIRTYPE;entry.mode=0o755
                            archive.addfile(entry)
                            walk(child,rel+'/',depth+1)
                        finally:os.close(child)
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink==1:
                        _reject_private_fixture_file(name)
                        child=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
                        with os.fdopen(child,'rb') as stream:
                            actual=os.fstat(stream.fileno())
                            if (not stat.S_ISREG(actual.st_mode) or actual.st_nlink!=1 or
                                _fixture_identity(actual)!=_fixture_identity(info)):
                                raise Denied('Docker fixture file changed')
                            total+=actual.st_size
                            if total>MAX_FIXTURE_BYTES:raise Denied('Docker fixture exceeds size limit')
                            content=stream.read(actual.st_size+1)
                            if len(content)!=actual.st_size or _fixture_identity(os.fstat(stream.fileno()))!=_fixture_identity(actual):
                                raise Denied('Docker fixture file changed during snapshot')
                            entry.size=len(content);entry.mode=0o755 if actual.st_mode&0o111 else 0o644
                            archive.addfile(entry,io.BytesIO(content))
                    else:raise Denied('Docker fixture links and special files are not supported')
            walk(current)
    finally:os.close(current)
    if out.tell()>MAX_FIXTURE_BYTES+2*1024*1024:raise Denied('Docker fixture archive exceeds size limit')
    return out.getvalue()


def _fixture_identity(st):
    return (st.st_dev,st.st_ino,st.st_mode,st.st_nlink,st.st_size,st.st_mtime_ns,st.st_ctime_ns)


def _reject_private_fixture_file(name):
    if Path(name).suffix.lower() in ('.key','.pem','.p12','.pfx','.jks','.kdbx'):
        raise Denied('Private credential files are not Docker fixtures')


def _single_fixture_archive(project, parts):
    """Snapshot just one ordinary file, with no ancestor or file symlinks."""
    if sys.platform!='linux':
        raise GatewayError('Docker fixture snapshots require Linux')
    _reject_private_fixture_file(parts[-1])
    flags=os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW
    current=os.open(project,flags)
    try:
        for part in parts[:-1]:
            child=os.open(part,flags,dir_fd=current)
            os.close(current);current=child
        name=parts[-1]
        before=os.stat(name,dir_fd=current,follow_symlinks=False)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1:
            raise Denied('Docker file fixture must be an ordinary unlinked file')
        if before.st_size>MAX_FIXTURE_BYTES:
            raise Denied('Docker fixture exceeds size limit')
        fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=current)
        with os.fdopen(fd,'rb') as stream:
            actual=os.fstat(stream.fileno())
            if _fixture_identity(actual)!=_fixture_identity(before):
                raise Denied('Docker fixture file changed')
            content=stream.read(actual.st_size+1)
            if len(content)!=actual.st_size or _fixture_identity(os.fstat(stream.fileno()))!=_fixture_identity(before):
                raise Denied('Docker fixture file changed during snapshot')
    finally:
        os.close(current)
    out=io.BytesIO()
    with tarfile.open(fileobj=out,mode='w',format=tarfile.PAX_FORMAT) as archive:
        entry=tarfile.TarInfo(FIXTURE_FILE_ENTRY)
        entry.mtime=0;entry.mode=0o755 if before.st_mode&0o111 else 0o644
        entry.size=len(content)
        archive.addfile(entry,io.BytesIO(content))
    return out.getvalue()


def _fixture_target(target, *, single_file):
    dest=PurePosixPath(target)
    if (not dest.is_absolute() or dest.parts[0]!='/' or len(dest.parts)<2 or str(dest)!=target
            or any(not _fixture_part(x) for x in dest.parts[1:])
            or dest.parts[1] in {'dev','proc','sys','run'}
            or target=='/var/run' or target.startswith('/var/run/')):
        raise Denied('Invalid Docker fixture container target')
    if dest.parts[1]=='etc':
        # Distinguish file and directory destinations. Never let a directory
        # snapshot replace a configuration file or the entire Nginx tree.
        if single_file:
            nginx=(target=='/etc/nginx/nginx.conf' or
                   bool(re.fullmatch(r'/etc/nginx/(?:conf\.d|snippets)/[A-Za-z0-9][A-Za-z0-9._-]*\.conf',target)) or
                   bool(re.fullmatch(r'/etc/nginx/templates/[A-Za-z0-9][A-Za-z0-9._-]*\.template',target)))
        else:
            nginx=target in ('/etc/nginx/conf.d','/etc/nginx/templates')
        if not nginx:
            raise Denied('Only declared Nginx configuration fixtures may target /etc')
    return dest


@dataclass(frozen=True)
class DeferredFixture:
    """An exact reviewed source whose generated contents appear during startup."""
    root: Path
    parts: tuple
    single_file: bool

    def snapshot(self):
        archive=_single_fixture_archive if self.single_file else _fixture_archive
        return archive(self.root,self.parts)


def _validate_fixture_descriptor(cfg):
    if (not isinstance(cfg,dict) or not cfg or set(cfg)-{'folders','files','hosted_compatibility'}
            or any(not isinstance(cfg[k],list) for k in ('folders','files') if k in cfg)
            or len(json.dumps(cfg,ensure_ascii=True).encode('utf-8'))>65536):
        raise Denied('Invalid Docker fixture contract: expected folders, files or hosted_compatibility')
    return cfg


def _fixture_descriptor(folder, invocation=None):
    """Use the same reviewed contract without requiring an application file."""
    descriptor=folder/FIXTURE_DESCRIPTOR
    if descriptor.is_symlink():raise Denied('Linked Docker fixture descriptor forbidden')
    cfg={}
    if descriptor.exists():
        if not descriptor.is_file() or descriptor.stat().st_size>65536:
            raise Denied('Invalid Docker fixture descriptor')
        cfg=_validate_fixture_descriptor(json.loads(descriptor.read_text(encoding='utf-8')))
    if invocation is None:return cfg
    supplied=_validate_fixture_descriptor(invocation)
    if cfg and cfg!=supplied:
        raise Denied('Invocation and existing project Docker fixture contracts differ')
    return supplied


def requested_hosted_compatibility(root, project, operation, *, invocation=None):
    """Explicit, selected frontend-only contract for one legacy launcher."""
    if operation!='web_browser' or not isinstance(project,str) or Path(project).is_absolute() or '..' in Path(project).parts:
        return None
    root=Path(root).resolve();folder=(root/project).resolve()
    if not folder.is_relative_to(root) or not folder.is_dir():return None
    cfg=_fixture_descriptor(folder,invocation)
    if 'hosted_compatibility' not in cfg:return None
    value=cfg['hosted_compatibility']
    if (not isinstance(value,dict) or set(value)-{'image','web_port','backend_port'} or
            not {'image','web_port'}<=set(value)):
        raise Denied('Hosted compatibility requires exact image and web_port, optional backend_port (integer or auto)')
    image=value['image'];web=value['web_port'];backend=value.get('backend_port')
    if (not isinstance(image,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/@-]{0,511}',image)
            or (web!='auto' and (type(web) is not int or not 1024<=web<=65535 or web==CONTAINER_BACKEND_PORT))
            or backend not in (None,'auto') and (type(backend) is not int or not 1024<=backend<=65535 or backend==web)):
        raise Denied('Invalid hosted compatibility image or distinct unprivileged TCP ports (web_port may be auto)')
    import web_acceptance
    selected=web_acceptance._backend_for(root,folder)
    if 'backend_port' not in value and selected is not None:
        # A legacy host-mode launcher can use the managed backend URL whose
        # ephemeral port is allocated only after the broker has started.
        backend='auto'
    if backend is not None and selected is None:
        raise Denied('Hosted compatibility backend_port requires a selected managed backend')
    return {'image':image,'web_port':web,'backend_port':backend}


def requested_fixtures(root, project, operation, *, invocation=None):
    """Read only explicit selected-project fixture declarations before isolation."""
    if invocation is not None and operation!='web_browser':
        raise Denied('Invocation Docker fixture contracts are for browser verification only')
    if not isinstance(project,str) or Path(project).is_absolute() or '..' in Path(project).parts:
        return ()
    root=Path(root).resolve();folder=(root/project).resolve()
    if not folder.is_relative_to(root) or not folder.is_dir():return ()
    folders=[folder]
    if operation=='web_browser':
        import web_acceptance
        backend=web_acceptance._backend_for(root,folder)
        if backend is not None:
            other=(root/backend).resolve()
            if other not in folders:folders.append(other)
    specs=[];seen=set();total=0
    selected=folders[0]
    for folder in folders:
        cfg=_fixture_descriptor(folder,invocation if folder==selected else None)
        if not cfg:continue
        declarations=[(item,kind=='files') for kind in ('folders','files') for item in cfg.get(kind,[])]
        for item,single_file in declarations:
            if len(specs)>=MAX_FIXTURE_FOLDERS:raise Denied('Too many declared Docker fixtures')
            if (not isinstance(item,dict) or not {'source','target'}<=set(item)
                    or set(item)-{'source','target','source_root','snapshot_at'}):
                raise Denied('Docker fixture requires source and target')
            # Only an explicit selected browser invocation can extend a
            # gate's source root or defer its snapshot to container creation.
            # Persistent and associated backend descriptors keep their scope.
            invocation_item=invocation is not None and operation=='web_browser' and folder==selected
            source_root=folder
            if 'source_root' in item:
                if not invocation_item or item['source_root']!='workspace':
                    raise Denied('Workspace fixture sources require an explicit selected browser invocation')
                source_root=root
            deferred='snapshot_at' in item
            if deferred and (not invocation_item or item['snapshot_at']!='container_create'):
                raise Denied('Generated fixture snapshots require an explicit selected browser invocation')
            source,target=item['source'],item['target']
            if not isinstance(source,str) or not isinstance(target,str):raise Denied('Invalid Docker fixture paths')
            rel=PurePosixPath(source)
            if rel.is_absolute() or not rel.parts or str(rel)!=source or any(not _fixture_part(x) for x in rel.parts):
                raise Denied('Docker fixture source must be a safe project-relative path')
            _fixture_target(target,single_file=single_file)
            absolute=str(source_root.joinpath(*rel.parts))
            if (absolute,target) in seen:raise Denied('Duplicate Docker fixture declaration')
            if single_file:_reject_private_fixture_file(rel.parts[-1])
            source_spec=DeferredFixture(source_root,rel.parts,single_file)
            archive=source_spec if deferred else source_spec.snapshot()
            if not deferred:
                total+=len(archive)
                if total>MAX_FIXTURE_BYTES+2*1024*1024:raise Denied('Combined Docker fixture archive limit exceeded')
            seen.add((absolute,target))
            spec=(absolute,target,archive)
            specs.append((*spec,FIXTURE_FILE_ENTRY) if single_file else spec)
    return tuple(specs)


def _fixture_mounts(hc,fixtures):
    binds=hc.get('Binds') or [];mounts=hc.get('Mounts') or []
    if not isinstance(binds,list) or not isinstance(mounts,list):
        raise Denied('Invalid Docker fixture mount declarations')
    if not binds and not mounts:return []
    if not fixtures:raise ContractDenied(('DOCKER_FIXTURE_DECLARATION_REQUIRED',))
    requested=[]
    for bind in binds:
        if not isinstance(bind,str) or len(bind.split(':'))!=3:
            raise Denied('Only declared read-only Docker fixture bindings are supported')
        source,target,mode=bind.split(':')
        if mode!='ro':raise Denied('Docker fixture mounts must be read-only')
        requested.append((source,target))
    for mount in mounts:
        if (not isinstance(mount,dict) or set(mount)-{'Type','Source','Target','ReadOnly','BindOptions','Consistency'} or
                mount.get('Type')!='bind' or mount.get('ReadOnly') is not True or
                mount.get('Consistency') not in (None,'')):
            raise Denied('Only declared read-only Docker fixture bindings are supported')
        options=mount.get('BindOptions') or {}
        if (not isinstance(options,dict) or set(options)-{'Propagation','NonRecursive','CreateMountpoint','ReadOnlyNonRecursive','ReadOnlyForceRecursive'} or
                options.get('Propagation') not in (None,'','private','rprivate') or
                any(options.get(k) not in (None,False) for k in options if k!='Propagation')):
            raise Denied('Custom Docker fixture bind options forbidden')
        requested.append((mount.get('Source'),mount.get('Target')))
    targets=[];result=[]
    for source,target in requested:
        if not isinstance(source,str) or not isinstance(target,str) or (source,target) not in fixtures:
            raise ContractDenied(('DOCKER_FIXTURE_PAIR_UNDECLARED',))
        dest=PurePosixPath(target)
        if any(dest==x or dest.is_relative_to(x) or x.is_relative_to(dest) for x in targets):
            raise Denied('Overlapping Docker fixture mounts forbidden')
        targets.append(dest)
        staged=fixtures[(source,target)]
        options={'NoCopy':True}
        if isinstance(staged,tuple):
            volume,subpath=staged
            if subpath!=FIXTURE_FILE_ENTRY:raise Denied('Invalid staged file fixture')
            # The daemon resolves only the engine-owned volume subpath.
            # NoCopy prevents image seed data from overwriting the snapshot.
            options['Subpath']=subpath
        else:volume=staged
        result.append({'Type':'volume','Source':volume,'Target':target,
                       'ReadOnly':True,'VolumeOptions':options})
    return result


def sanitized_create(data,network,image,token,*,fixtures=None):
    if not isinstance(data,dict):raise Denied('Expected container configuration object')
    allowed={'Image','Cmd','Entrypoint','Env','Labels','ExposedPorts','WorkingDir','User',
             'Hostname','Domainname','Tty','AttachStdout','AttachStderr','AttachStdin',
             'OpenStdin','StdinOnce','Healthcheck','StopSignal','StopTimeout','ArgsEscaped',
             'Shell','HostConfig','NetworkingConfig'}
    if any(k not in allowed and not empty(v) for k,v in data.items()):
        raise Denied('Unsupported container configuration fields: '+', '.join(sorted(k for k,v in data.items() if k not in allowed and not empty(v))))
    hc=data.get('HostConfig') or {}
    if not isinstance(hc,dict):raise Denied('Invalid HostConfig')
    # Report both independently observed configuration blockers in one request.
    # No mount or network request is granted or rewritten on denial.
    codes=['DOCKER_HOST_NETWORK_FORBIDDEN'] if hc.get('NetworkMode')=='host' else []
    try:
        fixture_mounts=_fixture_mounts(hc,fixtures)
    except ContractDenied as exc:
        codes.extend(exc.codes)
        fixture_mounts=[]
    if codes:raise ContractDenied(codes)
    hc={k:v for k,v in hc.items() if k not in ('Binds','Mounts')}
    safe={'PortBindings','NetworkMode','PublishAllPorts','AutoRemove','ShmSize','Memory',
          'MemorySwap','NanoCpus','CpuShares','CpuPeriod','CpuQuota','PidsLimit','ReadonlyRootfs','Init'}
    defaults = {'ConsoleSize', 'LogConfig', 'MemorySwappiness', 'RestartPolicy'}
    unsupported = [k for k, v in hc.items() if k not in safe and
                   (not _default_host_field(k, v) if k in defaults else not empty(v))]
    if unsupported:
        raise Denied('Unsupported host configuration fields: '+', '.join(sorted(unsupported)))
    if hc.get('NetworkMode') not in (None,'','default','bridge') or hc.get('PublishAllPorts'):
        raise Denied('Only explicit TCP test ports on the private network are supported; for hosted tests use the scoped port and GASTON_CONTAINER_API_BASE_URL instead of host networking')
    if not _default_networking(data.get('NetworkingConfig')):
        raise Denied('Custom Docker networks are not supported')
    ports=hc.get('PortBindings') or {}
    if not isinstance(ports,dict) or len(ports)>32:raise Denied('Invalid test port mappings')
    mappings=[]
    for key,bindings in ports.items():
        match=re.fullmatch(r'([1-9][0-9]{0,4})/tcp',key) if isinstance(key,str) else None
        if not match or int(match[1])>65535:raise Denied('Only explicit TCP test ports supported')
        if not isinstance(bindings,list) or len(bindings)!=1 or not isinstance(bindings[0],dict):
            raise Denied('One binding per test TCP port required')
        binding=bindings[0]
        if set(binding)-{'HostIp','HostPort'}:
            raise Denied('Unsupported test port binding fields')
        requested=binding.get('HostPort')
        if requested in (None,'','0',0):
            if binding.get('HostIp') not in (None,'','0.0.0.0','127.0.0.1','::'):
                raise Denied('Non-local port binding forbidden')
            mappings.append((key,int(match[1]),None))
        else:
            # A known readiness URL is needed for a container-hosted webServer.
            # Fixed ports are only names in the private worker namespace;
            # the real Docker daemon never receives a host port binding.
            if (binding.get('HostIp') != HOST or not isinstance(requested,str)
                    or not re.fullmatch(r'[0-9]{5}',requested)
                    or not FIRST_VIRTUAL_PORT <= int(requested) < FIRST_VIRTUAL_PORT+MAX_PORTS):
                raise Denied('Fixed test ports require the scoped gateway address and virtual port range')
            mappings.append((key,int(match[1]),int(requested)))
    labels=data.get('Labels') or {}
    if not isinstance(labels,dict):raise Denied('Invalid labels')
    result={k:v for k,v in data.items() if k in allowed-{'HostConfig','NetworkingConfig','Image','Labels'} and v is not None}
    result.update(Image=image,Labels={**labels,LABEL:token})
    result['HostConfig']={k:v for k,v in hc.items() if k in safe-{'PortBindings','NetworkMode','PublishAllPorts','AutoRemove'} and not empty(v)}
    result['HostConfig'].update(NetworkMode=network,AutoRemove=False,PublishAllPorts=False,
        CapDrop=['NET_RAW','NET_ADMIN'],SecurityOpt=['no-new-privileges'],DNS=['127.0.0.1'])
    if fixture_mounts:result['HostConfig']['Mounts']=fixture_mounts
    return result,mappings

def sanitized_exec(data,cid):
    if not isinstance(data,dict):raise Denied('Expected exec configuration object')
    allowed={'AttachStdin','AttachStdout','AttachStderr','Tty','Cmd','Env','User','WorkingDir','Privileged','DetachKeys'}
    # docker-java serializes the path ID in its command object. Check it
    # matches the already-authorized container, then discard it.
    metadata={'containerId','ContainerId','ContainerID'}
    if any(k in data and not empty(data[k]) and data[k]!=cid for k in metadata):
        raise Denied('Exec container identity mismatch')
    unknown=[k for k,v in data.items() if k not in allowed|metadata and not empty(v)]
    if unknown:raise Denied('Unsupported exec configuration fields: '+', '.join(sorted(unknown)))
    if data.get('Privileged') or data.get('AttachStdin') or data.get('Tty') or not isinstance(data.get('Cmd'),list):
        raise Denied('Only nonprivileged noninteractive exec in an owned container is supported')
    result={k:v for k,v in data.items() if k in allowed and k not in ('DetachKeys','Privileged')}
    result['Privileged']=False
    return result

SIDECAR=r'''
import socket,socketserver,select,os,threading,json,stat
def listening_ipv4_ports():
    # /proc/net/tcp is scoped to this disposable network namespace, never
    # the real host. Only listeners reachable on its IPv4 loopback count.
    ports=set()
    with open('/proc/net/tcp',encoding='ascii') as rows:
        next(rows,None)
        for row in rows:
            fields=row.split()
            address,port=fields[1].split(':')
            if fields[3]=='0A' and address in ('00000000','0100007F'):
                ports.add(int(port,16))
    return sorted(ports)
class Handler(socketserver.BaseRequestHandler):
    def handle(self):
        self.request.sendall(b'GASTON-DOCKER-GATEWAY-1\n')
        line=b''
        while not line.endswith(b'\n') and len(line)<128:
            b=self.request.recv(1)
            if not b:return
            line+=b
        if line==b'LISTEN\n':
            self.request.sendall((json.dumps(listening_ipv4_ports())+'\n').encode())
            return
        if line==b'BACKEND_PORT\n':
            with alias_lock:
                self.request.sendall((json.dumps(alias or None)+'\n').encode())
            return
        if line.startswith(b'BACKEND '):
            with alias_lock:
                try:
                    port=int(line[8:].strip())
                    if alias_mode!='auto' or not 1024<=port<=65535 or (alias and alias!=port) or not stat.S_ISSOCK(os.stat('/relay/backend.sock').st_mode):
                        raise ValueError('invalid alias')
                    bind_alias(port)
                    result=alias
                except (OSError,ValueError):
                    result=None
                self.request.sendall((json.dumps(result)+'\n').encode())
            return
        host,port=line.decode().strip().split()
        try:
            with socket.create_connection((host,int(port)),timeout=5) as remote:
                remote.settimeout(None)
                while True:
                    ready,_,_=select.select([self.request,remote],[],[],120)
                    if not ready:return
                    for src in ready:
                        data=src.recv(65536)
                        if not data:return
                        (remote if src is self.request else self.request).sendall(data)
        except OSError:pass
class Server(socketserver.ThreadingUnixStreamServer):
    daemon_threads=True
class ReverseHandler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as remote:
                remote.settimeout(5)
                remote.connect('/relay/backend.sock')
                remote.settimeout(None)
                while True:
                    ready,_,_=select.select([self.request,remote],[],[],120)
                    if not ready:return
                    for src in ready:
                        data=src.recv(65536)
                        if not data:return
                        (remote if src is self.request else self.request).sendall(data)
        except OSError:pass
class ReverseServer(socketserver.ThreadingTCPServer):
    daemon_threads=True
    allow_reuse_address=True
from contextlib import ExitStack
alias_mode=os.environ.get('GASTON_HOSTED_BACKEND_PORT','0')
alias=0
alias_lock=threading.Lock()
def bind_alias(port):
    global alias
    if alias==port:return
    if alias:raise ValueError('backend alias already registered')
    if port!=18080:
        # Never expose the alias on the actual host or any external interface.
        legacy=stack.enter_context(ReverseServer(('127.0.0.1',port),ReverseHandler))
        threading.Thread(target=legacy.serve_forever,daemon=True).start()
    alias=port
with ExitStack() as stack:
    reverse=stack.enter_context(ReverseServer(('0.0.0.0',18080),ReverseHandler))
    threading.Thread(target=reverse.serve_forever,daemon=True).start()
    if alias_mode not in ('0','auto'):
        bind_alias(int(alias_mode))
    with Server('/relay/sidecar.sock',Handler) as server:
        os.chmod('/relay/sidecar.sock',0o600)
        server.serve_forever()
'''

def greeting(sock):
    sock.settimeout(3)
    received=b''
    while len(received)<len(GREETING):
        data=sock.recv(len(GREETING)-len(received))
        if not data:raise GatewayError('Docker relay endpoint closed before greeting')
        received+=data
    if received!=GREETING:raise GatewayError('Unexpected Docker relay endpoint')


def _sidecar_command(directory,command):
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as remote:
        remote.settimeout(3)
        remote.connect(str(Path(directory)/'relay/sidecar.sock'))
        greeting(remote)
        remote.sendall(command)
        with remote.makefile('rb') as stream:
            return parsed(stream.readline(65536))


def pipe(a,b,*,idle_timeout=120,half_close=False):
    a.settimeout(None);b.settimeout(None)
    readers=[a,b]
    while readers:
        ready,_,_=select.select(readers,[],[],idle_timeout)
        if not ready:return
        for src in ready:
            dest=b if src is a else a
            data=src.recv(65536)
            if not data:
                if not half_close:return
                readers.remove(src)
                try:dest.shutdown(socket.SHUT_WR)
                except OSError:pass
                continue
            dest.sendall(data)

class UnixServer(getattr(socketserver,'ThreadingUnixStreamServer',socketserver.BaseServer)):
    daemon_threads=True
    block_on_close=False
class TCPServer(socketserver.ThreadingTCPServer):
    daemon_threads=True
    block_on_close=False
    allow_reuse_address=True
def background(server):
    threading.Thread(target=server.serve_forever,kwargs={'poll_interval':.05},daemon=True).start()
    return server

class DiagnosticTrace:
    """Bounded metadata-only timeline. Never record Docker request bodies,
    environment values, raw daemon output, paths, or credentials."""
    def __init__(self):
        from collections import deque
        self.started=time.monotonic()
        self.events=deque(maxlen=160)
        self.total=0
        self.last_failure=None
        self.lock=threading.Lock()

    def record(self,stage,*,failed=False,**fields):
        with self.lock:
            event={'sequence':self.total+1,'elapsed_ms':round((time.monotonic()-self.started)*1000),
                   'stage':stage,**fields}
            self.total+=1
            if failed:
                event['failed']=True
                self.last_failure=event.copy()
            self.events.append(event)

    def snapshot(self):
        with self.lock:
            return {'event_count':self.total,'omitted_events':self.total-len(self.events),
                    'last_failure':self.last_failure,'events':list(self.events)}


class Broker:
    def __init__(self,docker,directory,*,fixtures=(),hosted_compatibility=None,trace=None):
        self.docker=docker;self.directory=Path(directory);self.token=secrets.token_hex(12)
        self.trace=trace if trace is not None else DiagnosticTrace()
        self.fixture_specs=tuple(fixtures);self.fixture_volumes={}
        self.fixture_staged=set();self.fixture_bytes=0;self.fixture_image=None
        self.contract_issues=set()
        self.hosted_compatibility=hosted_compatibility
        self.hosted_container=None
        self.hosted_ports={}
        self.hosted_backend_port=None
        self.network='gaston-offline-'+self.token;self.network_id=None
        self.containers={};self.port_map={};self.ready=set();self.sidecar=None;self.backend_host=None;self.execs={}
        self.lock=threading.RLock();self.servers=[]
        self.image_ids=set();self.closing=False
    def call(self,method,path,body=None,*,ok=(200,201,204),timeout=30):
        parts=path.split('?')[0].split('/')
        endpoint=parts[1]
        action=parts[-1] if parts[-1] in ('create','start','stop','kill','archive','exec','json','wait','logs') else endpoint
        try:status,_,raw=request(self.docker,method,path,body,timeout)
        except (OSError,GatewayError,http.client.HTTPException) as exc:
            self.trace.record('daemon_request_failed',failed=True,method=method,endpoint=endpoint,action=action,error_type=type(exc).__name__)
            raise
        if status not in ok:
            self.trace.record('daemon_rejected',failed=True,method=method,endpoint=endpoint,action=action,http_status=status)
            raise GatewayError(f'Local Docker {method} {endpoint} returned {status}')
        if method!='GET':
            self.trace.record('daemon_request_ok',method=method,endpoint=endpoint,action=action,http_status=status)
        return parsed(raw) if raw else None
    def cached_image(self,name):
        if not isinstance(name,str) or not name or len(name)>512 or any(c.isspace() for c in name):
            raise Denied('Invalid local image reference')
        status,_,raw=request(self.docker,'GET','/images/'+quote(name,safe='')+'/json')
        if status!=200:
            self.trace.record('cached_image_unavailable',failed=True,http_status=status)
            if status==404:raise Denied('Required image is not cached; prepare separately with approval')
            raise GatewayError('Could not inspect cached image')
        data=parsed(raw);image=data.get('Id')
        if not isinstance(image,str) or not re.fullmatch(r'sha256:[a-f0-9]{64}',image):
            raise GatewayError('Unverifiable cached image identity')
        return image
    def start(self):
        self.trace.record('broker_start')
        version=self.call('GET','/version')
        match=re.match(r'(\d+)\.',str(version.get('Version','')))
        if not match or int(match[1])<28 or version.get('Os')!='linux':
            raise GatewayError('Offline Docker requires Linux Docker Engine 28+')
        image=self.cached_image(RELAY_IMAGE)
        options={'com.docker.network.bridge.gateway_mode_ipv4':'isolated'}
        network=self.call('POST','/networks/create',{'Name':self.network,'Driver':'bridge',
            'Internal':True,'EnableIPv6':False,'Options':options,'Labels':{LABEL:self.token}})
        self.network_id=network['Id']
        self.trace.record('private_network_created')
        actual=self.call('GET','/networks/'+self.network_id)
        if (actual.get('Internal') is not True or actual.get('Driver')!='bridge' or
            actual.get('EnableIPv6') is not False or actual.get('Options',{}).get(
            'com.docker.network.bridge.gateway_mode_ipv4')!='isolated'):
            raise GatewayError('Docker did not establish required isolated internal bridge')
        info=self.call('GET','/info')
        rootless=any('rootless' in str(x) for x in info.get('SecurityOptions',[]))
        user='0:0' if rootless else f'{os.getuid()}:{os.getgid()}'
        relaydir=self.directory/'relay';relaydir.mkdir(mode=0o700)
        sidecar=self.call('POST','/containers/create?name='+self.network+'-relay',
            {'Image':image,'Cmd':['python','-u','-c',SIDECAR],'User':user,'Labels':{LABEL:self.token},
             **({'Env':['GASTON_HOSTED_BACKEND_PORT='+str(self.hosted_compatibility['backend_port'])]}
                if self.hosted_compatibility and self.hosted_compatibility['backend_port'] is not None else {}),
             'HostConfig':{'NetworkMode':self.network_id,'Binds':[str(relaydir)+':/relay:rw'],
                           'ReadonlyRootfs':True,'CapDrop':['ALL'],'SecurityOpt':['no-new-privileges'],
                           'DNS':['127.0.0.1']}})
        self.sidecar=sidecar['Id'];self.call('POST','/containers/'+self.sidecar+'/start')
        relay_state=self.call('GET','/containers/'+self.sidecar+'/json')
        networks=relay_state.get('NetworkSettings',{}).get('Networks',{})
        if len(networks)!=1 or not relay_state.get('State',{}).get('Running'):
            raise GatewayError('Disposable relay is not running on its private network')
        endpoint=next(iter(networks.values()))
        if endpoint.get('NetworkID')!=self.network_id:
            raise GatewayError('Disposable relay is not attached to its private network')
        try:self.backend_host=str(_private_relay_address(endpoint.get('IPAddress')))
        except GatewayError:self.backend_host=None  # Existing fixture paths do not need reverse connectivity.
        deadline=time.monotonic()+20
        while time.monotonic()<deadline:
            if (relaydir/'sidecar.sock').is_socket():break
            time.sleep(.1)
        else:raise GatewayError('Disposable port relay did not start')
        self.trace.record('relay_socket_ready')
        self._stage_fixtures(image)
        for path,handler in [('api.sock',APIHandler),('ports.sock',PortHandler)]:
            server=UnixServer(str(self.directory/path),handler);server.broker=self
            self.servers.append(background(server))
        self.trace.record('broker_ready',fixture_count=len(self.fixture_specs),staged_count=len(self.fixture_staged))
    def _stage_fixtures(self,image):
        self.fixture_image=image
        for index,(source,target,archive,*file_subpath) in enumerate(self.fixture_specs):
            if file_subpath and file_subpath!=[FIXTURE_FILE_ENTRY]:
                raise GatewayError('Invalid single-file fixture snapshot')
            name=f'gaston-fixture-{self.token}-{index}'
            # The mapping authorizes the exact pair, not a host bind. A
            # deferred volume is created only if the validated request uses it.
            self.fixture_volumes[(source,target)]=(name,FIXTURE_FILE_ENTRY) if file_subpath else name
            if not isinstance(archive,DeferredFixture):
                self._stage_fixture(index)

    def _stage_fixture(self,index):
        if index in self.fixture_staged:return
        _,_,archive,*_=self.fixture_specs[index]
        image=self.fixture_image
        deferred=isinstance(archive,DeferredFixture)
        self.trace.record('fixture_snapshot_started',fixture_index=index,deferred=deferred)
        if deferred:
            try:archive=archive.snapshot()
            except (OSError,GatewayError,ValueError) as exc:
                self.trace.record('fixture_snapshot_failed',failed=True,fixture_index=index,error_type=type(exc).__name__)
                raise ContractDenied(('DOCKER_FIXTURE_SOURCE_UNAVAILABLE',)) from exc
        if self.fixture_bytes+len(archive)>MAX_FIXTURE_BYTES+2*1024*1024:
            raise Denied('Combined Docker fixture archive limit exceeded')
        name=f'gaston-fixture-{self.token}-{index}'
        volume=self.call('POST','/volumes/create',{'Name':name,'Driver':'local','Labels':{LABEL:self.token}})
        if (volume.get('Name')!=name or volume.get('Driver')!='local' or
            volume.get('Labels',{}).get(LABEL)!=self.token or volume.get('Options') not in (None,{})):
            raise GatewayError('Could not establish an owned local fixture volume')
        created=self.call('POST','/containers/create',{'Image':image,'Cmd':['python','-c','import time;time.sleep(60)'],
            'Labels':{LABEL:self.token},'HostConfig':{'NetworkMode':self.network_id,
            'Mounts':[{'Type':'volume','Source':name,'Target':'/fixture','VolumeOptions':{'NoCopy':True}}],
            'CapDrop':['ALL'],'SecurityOpt':['no-new-privileges'],'DNS':['127.0.0.1']}})
        cid=created.get('Id')
        if not ID_RE.fullmatch(cid or ''):raise GatewayError('Unverifiable fixture staging container')
        try:
            self.call('POST','/containers/'+cid+'/start')
            self.call('PUT','/containers/'+cid+'/archive?'+urlencode({'path':'/fixture','noOverwriteDirNonDir':'1'}),archive,ok=(200,))
        finally:
            self.call('DELETE','/containers/'+cid+'?force=1&v=0',ok=(204,404))
        self.fixture_staged.add(index)
        self.fixture_bytes+=len(archive)
        self.trace.record('fixture_staged',fixture_index=index,archive_bytes=len(archive))

    def _stage_requested_fixtures(self,clean):
        names={mount['Source'] for mount in clean['HostConfig'].get('Mounts',[])}
        for index in range(len(self.fixture_specs)):
            if f'gaston-fixture-{self.token}-{index}' in names:
                self._stage_fixture(index)

    def owned(self,cid):
        if not isinstance(cid,str) or not ID_RE.fullmatch(cid) or cid not in self.containers:
            raise Denied('Only containers created by this verification are accessible')
        return cid
    def _hosted_request(self,data):
        """Translate a single explicitly declared legacy host-mode request.
        The real daemon never receives host mode or client-selected namespace.
        """
        if not isinstance(data,dict):return data,False
        hc=data.get('HostConfig')
        if not isinstance(hc,dict) or hc.get('NetworkMode')!='host':return data,False
        spec=self.hosted_compatibility
        if not spec or data.get('Image')!=spec['image']:return data,False
        if self.hosted_container is not None:
            raise Denied('Only one legacy hosted container per verification is supported')
        if (not ID_RE.fullmatch(self.sidecar or '') or not self.backend_host
                or hc.get('PortBindings') or hc.get('PublishAllPorts')
                or data.get('Hostname') or data.get('Domainname')):
            raise Denied('Legacy hosted compatibility requires an owned private relay and no custom host/port options')
        if spec['backend_port'] is not None:
            if not (self.directory/'relay/backend.sock').is_socket():
                raise Denied('Legacy hosted backend requires a ready managed backend relay')
            alias=spec['backend_port']
            if alias=='auto':
                alias=_sidecar_command(self.directory,b'BACKEND_PORT\n')
            if type(alias) is not int or not 1024<=alias<=65535 or alias==spec['web_port']:
                self.trace.record('hosted_backend_alias_unavailable',failed=True)
                raise Denied('Hosted backend loopback alias unavailable or conflicts with web port')
            self.hosted_backend_port=alias
            self.trace.record('hosted_backend_alias_ready',port=alias,automatic=spec['backend_port']=='auto')
        if not _default_networking(data.get('NetworkingConfig'),names=('default','bridge','host')):
            raise Denied('Custom legacy hosted network configuration is forbidden')
        return {**data,'NetworkingConfig':{},'HostConfig':{**hc,'NetworkMode':'bridge'}},True

    def create(self,data):
        with self.lock:
            if self.closing or len(self.containers)>=1024:raise Denied('Disposable container limit reached')
            # Validate before contacting the real daemon for image metadata.
            try:
                translated,hosted=self._hosted_request(data)
                clean,ports=sanitized_create(translated,self.network_id,None,self.token,fixtures=self.fixture_volumes)
            except ContractDenied as exc:
                self.contract_issues.update(exc.codes)
                self.trace.record('container_contract_denied',failed=True,contract_codes=list(exc.codes))
                raise
            self.trace.record('container_create_validated',hosted=hosted,mount_count=len(clean['HostConfig'].get('Mounts',[])))
            image=self.cached_image(data.get('Image') if isinstance(data,dict) else None)
            clean['Image']=image
            if hosted:
                # Docker container-mode networking shares only this run's
                # relay namespace, not its filesystem or host networking.
                clean['HostConfig']['NetworkMode']='container:'+self.sidecar
                clean['HostConfig'].pop('DNS',None)  # Docker rejects DNS overrides in container mode.
                port=self.hosted_compatibility['web_port']
                ports=[] if port=='auto' else [(str(port)+'/tcp',port,None)]
            if len(self.port_map)+len(ports)>MAX_PORTS:raise Denied('Disposable port limit reached')
            # Reserve all explicit ports before allocating automatic ones.
            # No port is reused during this run, even after container removal.
            fixed=[requested for _,_,requested in ports if requested is not None]
            if len(set(fixed))!=len(fixed) or set(fixed).intersection(self.port_map):
                raise Denied('Requested scoped test port is already allocated')
            occupied=set(self.port_map)|set(fixed)
            available=iter(p for p in range(FIRST_VIRTUAL_PORT,FIRST_VIRTUAL_PORT+MAX_PORTS) if p not in occupied)
            assignments=[(key,port,requested if requested is not None else next(available))
                         for key,port,requested in ports]
            try:self._stage_requested_fixtures(clean)
            except ContractDenied as exc:
                self.contract_issues.update(exc.codes)
                raise
            result=self.call('POST','/containers/create',clean);cid=result['Id']
            if not ID_RE.fullmatch(cid):raise GatewayError('Unverifiable disposable container identity')
            self.containers[cid]={};self.image_ids.add(image)
            for key,port,virtual in assignments:
                self.port_map[virtual]=(cid,port);self.containers[cid][key]=virtual
                if hosted:self.hosted_ports[virtual]=port
            if hosted:self.hosted_container=cid
            assigned=list(self.containers[cid].values())
        self.trace.record('container_created',hosted=hosted,port_count=len(assigned))
        self._wait_ports_ready(assigned)
        return result

    def _wait_ports_ready(self,assigned):
        deadline=time.monotonic()+10
        while any(port not in self.ready for port in assigned):
            if time.monotonic()>deadline:
                self.trace.record('port_registration_timeout',failed=True,port_count=len(assigned))
                raise GatewayError('Could not establish isolated test port listeners')
            time.sleep(.03)
        if assigned:self.trace.record('ports_registered',port_count=len(assigned))

    def _hosted_listener_ports(self):
        ports=_sidecar_command(self.directory,b'LISTEN\n')
        if (not isinstance(ports,list) or
                any(type(port) is not int or not 1<=port<=65535 for port in ports)):
            raise GatewayError('Invalid private listener response')
        return set(ports)

    def _discover_hosted_port(self):
        excluded={CONTAINER_BACKEND_PORT,self.hosted_backend_port,self.hosted_compatibility['backend_port']}
        candidates=set()
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            candidates={p for p in self._hosted_listener_ports() if p>=1024 and p not in excluded}
            if len(candidates)==1:return next(iter(candidates))
            if len(candidates)>1:break
            time.sleep(.05)
        self.trace.record('hosted_listener_unavailable',failed=True,candidate_count=len(candidates))
        raise ContractDenied(('DOCKER_HOSTED_PORT_UNAVAILABLE',))

    def start_container(self,cid):
        cid=self.owned(cid)
        self.trace.record('container_start_requested',hosted=cid==self.hosted_container)
        self.call('POST','/containers/'+cid+'/start',ok=(204,304))
        self.trace.record('container_start_returned',hosted=cid==self.hosted_container)
        if cid!=self.hosted_container or self.hosted_compatibility['web_port']!='auto':
            return
        with self.lock:
            if self.hosted_ports:return
            # Verify the real container is in the owned relay namespace.
            if not self.inspect(cid).get('State',{}).get('Running'):
                raise GatewayError('Hosted container exited before readiness')
            try:port=self._discover_hosted_port()
            except (OSError,GatewayError,ValueError) as exc:
                self.contract_issues.add('DOCKER_HOSTED_PORT_UNAVAILABLE')
                raise ContractDenied(('DOCKER_HOSTED_PORT_UNAVAILABLE',)) from exc
            virtual=next((p for p in range(FIRST_VIRTUAL_PORT,FIRST_VIRTUAL_PORT+MAX_PORTS)
                          if p not in self.port_map),None)
            if virtual is None:raise Denied('Disposable port limit reached')
            self.port_map[virtual]=(cid,port)
            self.containers[cid][str(port)+'/tcp']=virtual
            self.hosted_ports[virtual]=port
            self.trace.record('hosted_port_discovered',port=port,virtual_port=virtual)
        self._wait_ports_ready([virtual])

    def inspect(self,cid):
        data=self.call('GET','/containers/'+self.owned(cid)+'/json')
        ns=data.get('NetworkSettings',{});networks=ns.get('Networks',{})
        if data.get('State',{}).get('Running'):
            if cid==self.hosted_container:
                if data.get('HostConfig',{}).get('NetworkMode')!='container:'+self.sidecar:
                    raise GatewayError('Legacy hosted container is not in its owned relay namespace')
                relay=self.call('GET','/containers/'+self.sidecar+'/json')
                relay_networks=relay.get('NetworkSettings',{}).get('Networks',{})
                if (not relay.get('State',{}).get('Running') or len(relay_networks)!=1 or
                        next(iter(relay_networks.values())).get('NetworkID')!=self.network_id):
                    raise GatewayError('Legacy hosted relay lost its isolated network')
            elif len(networks)!=1 or next(iter(networks.values())).get('NetworkID')!=self.network_id:
                raise GatewayError('Disposable container not attached to required private network')
        maps={key:[{'HostIp':'127.0.0.1' if port in self.hosted_ports else HOST,
                    'HostPort':str(self.hosted_ports.get(port,port))}] for key,port in self.containers[cid].items()}
        ns['Ports']=maps;data.setdefault('HostConfig',{})['PortBindings']=maps
        return data
    def target(self,virtual):
        with self.lock:
            cid,port=self.port_map.get(virtual,(None,None))
            if cid not in self.containers:raise Denied('Unknown disposable test port')
        data=self.inspect(cid)
        if not data.get('State',{}).get('Running'):raise GatewayError('Container not running')
        if cid==self.hosted_container:return '127.0.0.1',port
        ip=next(iter(data['NetworkSettings']['Networks'].values())).get('IPAddress')
        if not ip or not isinstance(ipaddress.ip_address(ip),ipaddress.IPv4Address):
            raise GatewayError('No isolated IPv4 address')
        return ip,port
    def cleanup(self, *, timeout=120):
        deadline=time.monotonic()+timeout
        def remaining():
            left=deadline-time.monotonic()
            if left<=0:raise GatewayError('Owned Docker cleanup deadline exceeded; cleanup unconfirmed')
            return left
        def call(method,path,**kwargs):
            return self.call(method,path,timeout=min(30,remaining()),**kwargs)
        self.closing=True
        for server in self.servers:server.shutdown();server.server_close()
        if not self.network_id:return
        # Include any container created immediately before a lost API response.
        query=urlencode({'all':'1','filters':json.dumps({'label':[LABEL+'='+self.token]})})
        if not self.lock.acquire(timeout=remaining()):
            raise GatewayError('Owned Docker cleanup lock deadline exceeded; cleanup unconfirmed')
        try:
            rows=call('GET','/containers/json?'+query)
            # A container sharing the relay namespace must be removed before
            # the relay. Ownership is still checked for every deletion.
            for row in sorted(rows,key=lambda row:row.get('Id')==self.sidecar):
                cid=row.get('Id')
                if not ID_RE.fullmatch(cid or '') or row.get('Labels',{}).get(LABEL)!=self.token:
                    raise GatewayError('Unverifiable disposable cleanup target')
                call('DELETE','/containers/'+cid+'?force=1&v=1',ok=(204,404))
            if call('GET','/containers/json?'+query):raise GatewayError('Disposable containers remain')
            if self.fixture_specs:
                volume_query=urlencode({'filters':json.dumps({'label':[LABEL+'='+self.token]})})
                volume_path='/volumes?'+volume_query
                for volume in call('GET',volume_path).get('Volumes') or []:
                    name=volume.get('Name','')
                    if (not re.fullmatch('gaston-fixture-'+self.token+r'-[0-9]+',name) or
                        volume.get('Labels',{}).get(LABEL)!=self.token or volume.get('Driver')!='local'):
                        raise GatewayError('Unverifiable fixture volume cleanup target')
                    call('DELETE','/volumes/'+name,ok=(204,404))
                if call('GET',volume_path).get('Volumes'):raise GatewayError('Disposable fixture volumes remain')
            actual=call('GET','/networks/'+self.network_id)
            if actual.get('Labels',{}).get(LABEL)!=self.token:raise GatewayError('Unverifiable network ownership')
            call('DELETE','/networks/'+self.network_id,ok=(204,404))
        finally:self.lock.release()

def _attach_flags(query):
    """Only output streaming; no interactive stdin or arbitrary query relay."""
    pairs=parse_qsl(query,keep_blank_values=True,max_num_fields=8)
    values={}
    for key,value in pairs:
        if key not in ('stdout','stderr','stdin','stream','logs','detachKeys') or key in values:
            raise Denied('Unsupported attach options')
        if key=='detachKeys':
            # CLI may send its configured escape keys. No stdin is forwarded.
            if len(value)>128:raise Denied('Invalid attach option')
            values[key]=value
        elif value in ('1','true','0','false'):
            values[key]=value in ('1','true')
        else:raise Denied('Invalid attach flag')
    if values.get('stdin') or not values.get('stream') or not (values.get('stdout') or values.get('stderr')):
        raise Denied('Only read-only stdout/stderr container attach streaming is supported')
    return urlencode({key:'1' if values.get(key) else '0'
                      for key in ('stdin','stdout','stderr','stream','logs')})


def _wait_target(target,query):
    pairs=parse_qsl(query,keep_blank_values=True,max_num_fields=2)
    if not pairs:return target+'/wait'
    if len(pairs)!=1 or pairs[0][0]!='condition' or pairs[0][1] not in ('not-running','next-exit','removed'):
        raise Denied('Unsupported container wait condition')
    # The gateway deliberately disables daemon auto-removal for owned cleanup.
    # A foreground --rm client must wait for exit, not a removal that cannot
    # happen until the worker completes. Cleanup still removes the container.
    condition='next-exit' if pairs[0][1]=='removed' else pairs[0][1]
    return target+'/wait?'+urlencode({'condition':condition})


def _diagnostic_route(method,raw_path):
    """Static route vocabulary only: never include raw URI, ID or query."""
    method=method if method in ('GET','HEAD','POST','DELETE','PUT','PATCH') else 'other'
    try:path=unquote(re.sub(r'^/v[0-9]+\.[0-9]+(?=/)','',urlsplit(raw_path).path))
    except ValueError:path=''
    parts=path.strip('/').split('/')
    endpoint=parts[0] if parts[0] in ('containers','exec','images','networks','volumes','events','version','info','_ping','__gaston_ports','__gaston_port_contract','__gaston_ready') else 'other'
    action=parts[-1] if parts[-1] in ('create','start','stop','kill','logs','wait','attach','resize','json','exec','archive','update','rename','pause','unpause','top','stats','export','prune','connect','disconnect') else ('resource' if len(parts)<=2 else 'unsupported')
    return {'method':method,'endpoint':endpoint,'action':action}


class APIHandler(http.server.BaseHTTPRequestHandler):
    protocol_version='HTTP/1.0'
    def setup(self):
        super().setup();self.request.sendall(GREETING)
    def log_message(self,*args):pass
    def address_string(self):return 'isolated-verifier'
    def reply(self,status,data=None):
        raw=b'' if data is None else json.dumps(data).encode()
        self.send_response(status);self.send_header('Content-Type','application/json')
        self.send_header('Content-Length',str(len(raw)));self.send_header('Connection','close');self.end_headers()
        if raw and self.command!='HEAD':self.wfile.write(raw)
    def input(self):
        if self.headers.get('Transfer-Encoding'):raise Denied('Chunked request bodies unsupported')
        size=int(self.headers.get('Content-Length','0'))
        if size<0 or size>MAX_BODY:raise Denied('Docker request exceeds bound')
        return parsed(self.rfile.read(size)) if size else {}
    def upstream(self,method,target,*,stream=False,data=None):
        conn=UnixHTTP(self.server.broker.docker,timeout=API_STREAM_IDLE_SECONDS if stream else 30)
        try:
            conn.request(method,target,body=None if data is None else json.dumps(data).encode(),headers={'Content-Type':'application/json'} if data is not None else {})
            reply=conn.getresponse();self.send_response(reply.status)
            for name,value in reply.getheaders():
                if name.lower() in ('content-type','content-length','api-version','docker-experimental','ostype','swarm','builder-version'):
                    self.send_header(name,value)
            self.send_header('Connection','close');self.end_headers()
            if method!='HEAD':
                total=0
                while True:
                    data=reply.read1(65536)
                    if not data:break
                    total+=len(data)
                    if total>MAX_RESPONSE and not stream:raise GatewayError('Docker response exceeds bound')
                    self.wfile.write(data);self.wfile.flush()
        finally:conn.close()
    def attach_output(self,target):
        """Relay one validated Docker HTTP upgrade, output bytes only.

        http.client's normal response reader treats 101 as a bodyless
        response. Read the bounded handshake separately so already received
        multiplexed stdout/stderr bytes are not lost or interpreted as HTTP.
        """
        b=self.server.broker
        if (self.headers.get('Upgrade','').casefold()!='tcp' or
                'upgrade' not in [x.strip().casefold() for x in self.headers.get('Connection','').split(',')] or
                self.headers.get('Transfer-Encoding') or self.headers.get('Content-Length','0')!='0'):
            raise Denied('Expected a bodyless TCP upgrade for container attach')
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as daemon:
            daemon.settimeout(30);daemon.connect(b.docker)
            daemon.sendall(('POST '+target+' HTTP/1.1\r\nHost: localhost\r\n'
                            'Connection: Upgrade\r\nUpgrade: tcp\r\nContent-Length: 0\r\n\r\n').encode('ascii'))
            raw=b''
            while b'\r\n\r\n' not in raw:
                chunk=daemon.recv(4096)
                if not chunk:raise GatewayError('Docker attach handshake closed')
                raw+=chunk
                if len(raw)>65536:raise GatewayError('Docker attach handshake exceeds bound')
            head,initial=raw.split(b'\r\n\r\n',1)
            status_line,_,headers=head.partition(b'\r\n')
            match=re.fullmatch(rb'HTTP/1\.[01] ([0-9]{3})(?: .*)?',status_line)
            status=int(match[1]) if match else 0
            fields=http.client.parse_headers(io.BytesIO(headers+b'\r\n\r\n'))
            if (status!=101 or fields.get('Upgrade','').casefold()!='tcp' or
                    'upgrade' not in [x.strip().casefold() for x in fields.get('Connection','').split(',')]):
                b.trace.record('attach_upgrade_rejected',failed=True,method='POST',endpoint='containers',action='attach',http_status=status)
                raise GatewayError('Local Docker refused attach upgrade')
            media=fields.get('Content-Type','').split(';',1)[0].strip().casefold()
            if media not in ('application/vnd.docker.raw-stream','application/vnd.docker.multiplexed-stream'):
                raise GatewayError('Unexpected Docker attach stream type')
            self.close_connection=True
            self._upgraded=True
            self.connection.settimeout(30)
            self.connection.sendall(('HTTP/1.1 101 UPGRADED\r\nConnection: Upgrade\r\nUpgrade: tcp\r\n'
                                     'Content-Type: '+media+'\r\n\r\n').encode('ascii'))
            b.trace.record('attach_upgrade_ok',method='POST',endpoint='containers',action='attach',http_status=101)
            if initial:self.connection.sendall(initial)
            deadline=time.monotonic()+API_STREAM_IDLE_SECONDS
            while not b.closing:
                if time.monotonic()>=deadline:raise GatewayError('Docker attach stream idle timeout')
                ready,_,_=select.select([daemon],[],[],1)
                if not ready:continue
                chunk=daemon.recv(65536)
                if not chunk:break
                # Never relay client bytes (including after a half-close) to
                # the daemon. This route is strictly output-only.
                self.connection.sendall(chunk)
                deadline=time.monotonic()+API_STREAM_IDLE_SECONDS
            b.trace.record('attach_stream_closed',method='POST',endpoint='containers',action='attach')

    def dispatch(self):
        b=self.server.broker;method=self.command;url=urlsplit(self.path)
        if url.scheme or url.netloc:raise Denied('Absolute proxy requests forbidden')
        path=unquote(re.sub(r'^/v[0-9]+\.[0-9]+(?=/)','',url.path))
        if path=='/__gaston_ports' and method=='GET':
            with b.lock:return self.reply(200,sorted(b.port_map))
        if path=='/__gaston_port_contract' and method=='GET':
            with b.lock:return self.reply(200,{'ports':sorted(b.port_map),'hosted':b.hosted_ports})
        if path=='/__gaston_ready' and method=='POST':
            values=self.input()
            if not isinstance(values,list) or any(type(x) is not int or x not in b.port_map for x in values):
                raise Denied('Invalid relay readiness')
            with b.lock:b.ready.update(values)
            return self.reply(204)
        if b.closing:raise Denied('Verification is closing')
        if method in ('GET','HEAD') and path=='/_ping':return self.upstream(method,'/_ping')
        if method=='GET' and path=='/version':return self.upstream('GET','/version')
        if method=='GET' and path=='/info':
            info=b.call('GET','/info')
            fields=('ID','Name','ServerVersion','OperatingSystem','OSType','Architecture','NCPU','MemTotal','Driver','DockerRootDir','SecurityOptions','Labels')
            return self.reply(200,{k:info[k] for k in fields if k in info})
        if method=='GET' and path=='/images/json':return self.upstream('GET','/images/json')
        match=re.fullmatch(r'/images/(.+)/json',path)
        if method=='GET' and match:
            status,_,raw=request(b.docker,'GET','/images/'+quote(match[1],safe='')+'/json')
            return self.reply(status,parsed(raw))
        if method=='GET' and path=='/containers/json':
            query=urlencode({'all':'1','filters':json.dumps({'label':[LABEL+'='+b.token]})})
            rows=b.call('GET','/containers/json?'+query)
            return self.reply(200,[row for row in rows if row.get('Id') in b.containers])
        if method=='POST' and path=='/containers/create':return self.reply(201,b.create(self.input()))
        match=re.fullmatch(r'/containers/([a-f0-9]{64})/exec',path)
        if method=='POST' and match:
            cid=b.owned(match[1]);data=self.input()
            data=sanitized_exec(data,cid)
            result=b.call('POST','/containers/'+cid+'/exec',data)
            eid=result.get('Id')
            if not ID_RE.fullmatch(eid or ''):raise GatewayError('Unverifiable owned exec identity')
            with b.lock:b.execs[eid]=cid
            return self.reply(201,result)
        match=re.fullmatch(r'/exec/([a-f0-9]{64})/(start|json)',path)
        if match:
            eid,action=match.groups()
            b.owned(b.execs.get(eid))
            if method=='GET' and action=='json':return self.upstream('GET','/exec/'+eid+'/json')
            if method=='POST' and action=='start':
                data=self.input()
                if not isinstance(data,dict) or any(k not in ('Detach','Tty') and not empty(v) for k,v in data.items()) or data.get('Detach') or data.get('Tty'):
                    raise Denied('Detached or interactive exec forbidden')
                return self.upstream('POST','/exec/'+eid+'/start',stream=True,data={'Detach':False,'Tty':False})
        match=re.fullmatch(r'/containers/([a-f0-9]{64})(?:/(json|start|stop|kill|logs|wait|attach))?',path)
        if match:
            cid=b.owned(match[1]);action=match[2];target='/containers/'+cid
            if method=='GET' and action=='json':return self.reply(200,b.inspect(cid))
            if method=='POST' and action=='start':
                b.start_container(cid)
                return self.reply(204)
            if method=='POST' and action in ('stop','kill'):
                b.call('POST',target+'/'+action+('?t=2' if action=='stop' else ''),ok=(204,304))
                return self.reply(204)
            if method=='POST' and action=='attach':
                return self.attach_output(target+'/attach?'+_attach_flags(url.query))
            if method=='POST' and action=='wait':
                return self.upstream('POST',_wait_target(target,url.query),stream=True)
            if method=='GET' and action=='logs':
                flags=[(k,v) for k,v in parse_qsl(url.query) if k in ('stdout','stderr','follow','tail','timestamps','since','until')]
                return self.upstream('GET',target+'/logs?'+urlencode(flags),stream=True)
            if method=='DELETE' and action is None:
                b.call('DELETE',target+'?force=1&v=1',ok=(204,404))
                return self.reply(204)
        raise Denied('Docker operation unsupported offline: pulls, mounts, host access and custom networks forbidden')
    def handle_request(self):
        self._upgraded=False
        try:self.dispatch()
        except (BrokenPipeError,ConnectionResetError):pass
        except (GatewayError,ValueError,TypeError,KeyError,OSError,http.client.HTTPException) as exc:
            status=403 if isinstance(exc,Denied) else 503
            self.server.broker.trace.record('gateway_request_failed',failed=True,error_type=type(exc).__name__,
                **_diagnostic_route(self.command,self.path),http_status=None if self._upgraded else status,
                contract_codes=list(exc.codes) if isinstance(exc,ContractDenied) else [])
            # Once upgraded, a second HTTP response would corrupt the stream.
            if not self._upgraded:
                try:self.reply(status,{'message':str(exc)[:500]})
                except (BrokenPipeError,ConnectionResetError):pass
    do_GET=do_HEAD=do_POST=do_DELETE=do_PUT=do_PATCH=handle_request

class PortHandler(socketserver.BaseRequestHandler):
    def handle(self):
        try:
            self.request.sendall(GREETING)
            line=b'';self.request.settimeout(5)
            while not line.endswith(b'\n') and len(line)<16:
                byte=self.request.recv(1)
                if not byte:return
                line+=byte
            host,port=self.server.broker.target(int(line))
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as remote:
                remote.settimeout(5);remote.connect(str(self.server.broker.directory/'relay/sidecar.sock'))
                greeting(remote)
                remote.sendall(f'{host} {port}\n'.encode());pipe(self.request,remote)
        except (OSError,GatewayError,ValueError):return

def _private_relay_address(host):
    try:
        address=ipaddress.IPv4Address(host)
    except (ValueError,TypeError) as exc:
        raise GatewayError('Invalid private Docker relay address') from exc
    if not address.is_private or address.is_loopback or address.is_unspecified or address.is_link_local or address.is_multicast:
        raise GatewayError('Docker relay requires a private bridge address')
    return address


@contextmanager
def reverse_backend(directory, host, url, *, hosted_backend_auto=False):
    """Bridge only the ready worker-loopback HTTP service to owned containers."""
    address=_private_relay_address(host)
    parsed_url=urlsplit(url)
    if (parsed_url.scheme!='http' or parsed_url.hostname!='127.0.0.1' or
            parsed_url.username is not None or parsed_url.password is not None or
            parsed_url.path not in ('','/') or parsed_url.query or parsed_url.fragment or
            not parsed_url.port or not 1<=parsed_url.port<=65535):
        raise GatewayError('Container backend relay requires an explicit worker loopback HTTP port')
    target=('127.0.0.1',parsed_url.port)
    relay_dir=Path(directory)/'relay'
    if not relay_dir.is_dir() or relay_dir.is_symlink():
        raise GatewayError('Private Docker relay directory unavailable')
    path=relay_dir/'backend.sock'
    if os.path.lexists(path):
        raise GatewayError('Private backend relay socket already exists')
    class Forward(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                with socket.create_connection(target,timeout=5) as remote:
                    pipe(self.request,remote)
            except OSError:pass
    previous_umask=os.umask(0o177)
    try:
        server=UnixServer(str(path),Forward)
    finally:
        os.umask(previous_umask)
    try:
        background(server)
        if hosted_backend_auto:
            if not 1024<=target[1]<=65535:
                raise GatewayError('Automatic hosted backend alias requires an unprivileged port')
            alias=_sidecar_command(directory,('BACKEND '+str(target[1])+'\n').encode('ascii'))
            if type(alias) is not int or alias!=target[1]:
                raise GatewayError('Could not bind the ready managed backend loopback alias')
        yield f'http://{address}:{CONTAINER_BACKEND_PORT}'
    finally:
        server.shutdown();server.server_close()
        path.unlink(missing_ok=True)


@contextmanager
def session(directory_parent=None,*,fixtures=(),hosted_compatibility=None,trace=None):
    trace=trace if trace is not None else DiagnosticTrace()
    trace.record('docker_socket_check')
    docker=local_socket()
    if directory_parent is None:
        context=tempfile.TemporaryDirectory(prefix='gaston-dk-')
    else:
        parent=Path(directory_parent)
        if parent.is_symlink() or not parent.is_dir():
            raise GatewayError('Project-local Docker relay directory is unavailable')
        context=tempfile.TemporaryDirectory(prefix='gaston-dk-',dir=parent)
    with context as directory:
        broker=Broker(docker,directory,fixtures=fixtures,hosted_compatibility=hosted_compatibility,trace=trace)
        try:
            broker.start()
            yield broker
        except BaseException as exc:
            trace.record('session_failed',failed=True,error_type=type(exc).__name__)
            raise
        finally:
            trace.record('cleanup_started')
            try:broker.cleanup()
            except BaseException as exc:
                trace.record('cleanup_failed',failed=True,error_type=type(exc).__name__)
                raise
            else:trace.record('cleanup_complete')

def unix_proxy(path, *, stop_event=None):
    """Expose only the scoped gateway at the conventional in-namespace Docker socket path."""
    path=Path(path)
    if os.path.lexists(path):
        raise GatewayError('Private Docker socket path already exists')
    path.parent.mkdir(parents=True,exist_ok=True)
    class Proxy(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                with socket.create_connection((HOST,API_PORT),timeout=10) as remote:
                    pipe(self.request,remote,idle_timeout=API_STREAM_IDLE_SECONDS,half_close=True)
            except OSError:
                pass
    # Apply the restrictive mode before bind makes the socket path visible.
    # chmod after bind leaves a race where a client can observe the default
    # 0777-minus-umask mode and attempt to connect before chmod completes.
    previous_umask=os.umask(0o177)
    try:
        server=UnixServer(str(path),Proxy)
    finally:
        os.umask(previous_umask)
    server.timeout=.1
    os.chmod(path,0o600)
    try:
        if stop_event is None:
            server.serve_forever(poll_interval=.05)
        else:
            while not stop_event.is_set():
                server.handle_request()
    finally:
        server.server_close()
        path.unlink(missing_ok=True)


def relay(directory):
    directory=Path(directory)
    if {name for _,name in socket.if_nameindex()}!={'lo'}:raise GatewayError('Relay requires private loopback')
    # The trusted helper only connects to the broker endpoints. Verify their
    # original socket identities before each connection (trusted-code boundary).
    identities={p:(directory/p).lstat() for p in ('api.sock','ports.sock')}
    def connect(name):
        p=directory/name;st=p.lstat();old=identities[name]
        if (st.st_dev,st.st_ino)!=(old.st_dev,old.st_ino) or p.is_symlink():
            raise GatewayError('Docker relay endpoint changed')
        sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        sock.connect(str(p))
        greeting(sock)
        st=p.lstat()
        if (st.st_dev,st.st_ino)!=(old.st_dev,old.st_ino) or p.is_symlink():
            sock.close();raise GatewayError('Docker relay endpoint changed')
        return sock
    def control(method,path,data=None):
        conn=http.client.HTTPConnection('localhost',timeout=5)
        conn.sock=connect('api.sock')
        try:
            conn.request(method,path,body=None if data is None else json.dumps(data).encode(),
                         headers={'Content-Type':'application/json'} if data is not None else {})
            reply=conn.getresponse();return reply.status,dict(reply.getheaders()),reply.read(MAX_RESPONSE+1)
        finally:conn.close()
    class API(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                with connect('api.sock') as remote:pipe(self.request,remote,idle_timeout=API_STREAM_IDLE_SECONDS,half_close=True)
            except (OSError,GatewayError):pass
    server=background(TCPServer((HOST,API_PORT),API));listeners={}
    try:
        while True:
            status,_,raw=control('GET','/__gaston_port_contract')
            if status!=200:raise GatewayError('Docker relay control failed')
            contract=parsed(raw)
            if not isinstance(contract,dict) or set(contract)!={'ports','hosted'}:
                raise GatewayError('Invalid scoped port contract')
            ports,hosted=contract['ports'],contract['hosted']
            if not isinstance(hosted,dict) or len(hosted)>1:
                raise GatewayError('Invalid hosted relay mapping')
            for port in ports:
                if type(port) is not int or not FIRST_VIRTUAL_PORT<=port<FIRST_VIRTUAL_PORT+MAX_PORTS:raise GatewayError('Invalid virtual port')
                if port in listeners:continue
                class Forward(socketserver.BaseRequestHandler):
                    def handle(self):
                        try:
                            with connect('ports.sock') as remote:
                                remote.sendall(f'{self.server.virtual_port}\n'.encode());pipe(self.request,remote)
                        except (OSError,GatewayError):pass
                if str(port) in hosted:
                    local=hosted[str(port)]
                    if type(local) is not int or not 1024<=local<=65535:
                        raise GatewayError('Invalid hosted worker loopback port')
                    address=('127.0.0.1',local)
                else:address=(HOST,port)
                target=TCPServer(address,Forward);target.virtual_port=port
                listeners[port]=background(target)
            if ports:
                status,_,_=control('POST','/__gaston_ready',list(listeners))
                if status!=204:raise GatewayError('Docker relay registration failed')
            time.sleep(.05)
    finally:
        for item in [server,*listeners.values()]:item.shutdown();item.server_close()

if __name__=='__main__':
    if len(sys.argv)==3 and sys.argv[1]=='--relay':relay(sys.argv[2])
    elif len(sys.argv)==3 and sys.argv[1]=='--unix-proxy':unix_proxy(sys.argv[2])
    else:raise SystemExit('Not a standalone Docker command')
