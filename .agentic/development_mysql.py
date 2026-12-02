"""Optional workspace-owned MySQL, separate from persistent PostgreSQL and tests."""
from __future__ import annotations
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import tempfile
import time
import host_setup as hs
from development_db import inspect

LABEL='com.gaston.mysql-development-db'
DB='gastondev'
DEVELOPER='gaston_dev'
READONLY='gaston_readonly'
PORT='3306/tcp'
DATA='/var/lib/mysql'


def identity(root):
    key=hashlib.sha256(str(Path(root).resolve()).encode()).hexdigest()[:20]
    return key,'gaston-mysql-dev-'+key,'gaston-mysql-data-'+key


def private_dir(root):
    folder=Path(root).resolve()/'.gaston'/'local'/'mysql-dev-db'
    if any(p.is_symlink() for p in (folder,folder.parent,folder.parent.parent)):
        raise ValueError('Linked MySQL credential directory refused')
    return folder


def _private(path, *, directory=False):
    if path.is_symlink() or (not path.is_dir() if directory else not path.is_file()):
        raise ValueError('Unsafe MySQL credential path')
    if os.name=='nt':
        from platform_compat import protect_private_path
        protect_private_path(path)
    elif path.stat().st_uid!=os.getuid() or path.stat().st_mode&0o077:
        raise ValueError('MySQL credentials must remain private')


def credentials(root, *, create=False):
    folder=private_dir(root)
    if create:folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    if not folder.exists():return None
    _private(folder,directory=True)
    path=folder/'credentials.json'
    if path.is_symlink():raise ValueError('Linked MySQL credential file refused')
    if not path.exists():
        if not create:return None
        payload={'workspace':identity(root)[0],
                 **{k:secrets.token_hex(24) for k in ('admin_password','development_password','readonly_password')}}
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'w',encoding='utf-8') as f:
            json.dump(payload,f);f.flush();os.fsync(f.fileno())
    _private(path)
    data=json.loads(path.read_text(encoding='utf-8'))
    if (not isinstance(data,dict) or data.get('workspace')!=identity(root)[0] or
            any(not re.fullmatch('[a-f0-9]{48}',str(data.get(k,''))) for k in
                ('admin_password','development_password','readonly_password'))):
        raise ValueError('Invalid MySQL credentials; preserve original data')
    return data


def owned_container(obj,key,volume):
    if not obj or obj.get('Config',{}).get('Labels',{}).get(LABEL)!=key:
        raise ValueError('MySQL container ownership is uncertain')
    if obj.get('Config',{}).get('Image')!=hs.MYSQL_IMAGE:
        raise ValueError('Unexpected MySQL image; preserve data')
    mounts=obj.get('Mounts') or []
    if len(mounts)!=1 or any(m.get('Type')!='volume' or m.get('Name')!=volume or
                              m.get('Destination')!=DATA for m in mounts):
        raise ValueError('Unexpected MySQL data mount')
    hc=obj.get('HostConfig') or {}
    bindings=hc.get('PortBindings') or {}
    if (set(bindings)!={PORT} or len(bindings[PORT])!=1 or
            bindings[PORT][0].get('HostIp')!='127.0.0.1' or
            hc.get('NetworkMode') not in ('default','bridge') or
            hc.get('Privileged') or hc.get('CapAdd')):
        raise ValueError('MySQL development container is not strictly loopback-bound')


def owned_volume(obj,key):
    if (not obj or (obj.get('Labels') or {}).get(LABEL)!=key or
            obj.get('Driver')!='local' or obj.get('Options') not in (None,{})):
        raise ValueError('MySQL data volume ownership is uncertain')


def details(root,obj):
    bindings=(obj.get('NetworkSettings',{}).get('Ports') or {})
    values=bindings.get(PORT) or []
    if (len(values)!=1 or values[0].get('HostIp')!='127.0.0.1' or
            any(v for k,v in bindings.items() if k!=PORT)):
        raise ValueError('Unsafe MySQL published ports')
    port=int(values[0]['HostPort'])
    if not 1<=port<=65535:raise ValueError('Invalid MySQL port')
    return {'status':'ready','engine':'mysql','host':'127.0.0.1','port':port,'database':DB,
            'development_user':DEVELOPER,'readonly_user':READONLY,
            'credentials_file':str(private_dir(root)/'credentials.json'),
            'note':'Development only; tests must use separate disposable fixtures.'}


def host_query(port,user,password,sql,*,database=DB,host='127.0.0.1'):
    """Explicit local TCP route, no inherited MySQL options or CLI password."""
    if host not in ('127.0.0.1','::1') or not 1<=port<=65535:
        raise ValueError('Only explicit loopback MySQL connections')
    if not all(re.fullmatch(r'[A-Za-z0-9_.-]{1,64}',v) for v in (user,database)):
        raise ValueError('Invalid MySQL user or database')
    if not isinstance(password,str) or '\0' in password:
        raise ValueError('Invalid MySQL password')
    env={k:v for k,v in os.environ.items() if not k.upper().startswith(('MYSQL','MARIADB'))
         and k not in ('GASTON_READONLY_DATABASE_URL','GASTON_DATABASE_ALLOW_FIXTURE_DATA')}
    env.update(MYSQL_PWD=password,MYSQL_TEST_LOGIN_FILE=os.devnull)
    return hs.run(['mysql','--no-defaults','--protocol=TCP','--host='+host,
        '--port='+str(port),'--user='+user,'--database='+database,'--batch',
        '--skip-column-names','--connect-timeout=3','--local-infile=0','--skip-reconnect'],
        timeout=10,env=env,input_text=sql+'\n')


def _admin(prefix,name,sql):
    # Fixed program; credentials are never interpolated into the host command.
    return hs.docker_run(prefix,['exec','-i',name,'sh','-c',
        'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mysql --no-defaults --protocol=socket --user=root --batch --skip-column-names'],
        timeout=15,input_text=sql+'\n')


def _verify_accounts(state,data):
    for user,key in ((DEVELOPER,'development_password'),(READONLY,'readonly_password')):
        query=host_query(state['port'],user,data[key],'SELECT DATABASE(),CURRENT_USER();')
        if not query or query.returncode or query.stdout.strip()!=DB+'\t'+user+'@%':
            raise ValueError('MySQL local account verification failed; persistent data preserved')
    result=host_query(state['port'],READONLY,data['readonly_password'],'SHOW GRANTS;')
    if not result or result.returncode:
        raise ValueError('MySQL read-only grants could not be verified')
    grants={line.lower().replace('\x60','').replace("'",'').strip() for line in result.stdout.splitlines()}
    if grants!={'grant usage on *.* to gaston_readonly@%',
                'grant select on gastondev.* to gaston_readonly@%'}:
        raise ValueError('Unexpected MySQL read-only grants')


def probe(root):
    """Discovery only. Never starts, repairs, creates or deletes a database."""
    try:
        data=credentials(root)
        if data is None:return {'status':'not_configured','engine':'mysql'}
        prefix=hs.local_docker()
        if not prefix or not hs.daemon_id(prefix):return {'status':'blocked','reason':'Local Docker unavailable'}
        key,name,volume=identity(root)
        obj=inspect(prefix,'container',name)
        if obj is None:return {'status':'blocked','reason':'MySQL container missing; rerun dev init'}
        owned_container(obj,key,volume);owned_volume(inspect(prefix,'volume',volume),key)
        if not obj.get('State',{}).get('Running'):
            return {'status':'stopped','reason':'MySQL development container stopped'}
        state=details(root,obj)
        _verify_accounts(state,data)
        return state
    except (OSError,ValueError,TypeError,KeyError):
        return {'status':'blocked','reason':'MySQL development ownership or readiness unverified'}


def readonly_url(root):
    state=probe(root)
    if state.get('status')!='ready':return ''
    data=credentials(root)
    return f"mysql://{READONLY}:{data['readonly_password']}@127.0.0.1:{state['port']}/{DB}"


def provision(root,prefix,*,poll_seconds=150):
    """Only explicit interactive setup may call this. Never erase data."""
    root=Path(root).resolve();key,name,volume=identity(root)
    try:
        if not prefix or not hs.daemon_id(prefix) or not hs.mysql_ready():
            return {'status':'blocked','reason':'Local Docker and MySQL client are required'}
        obj=inspect(prefix,'container',name);vol=inspect(prefix,'volume',volume)
        if vol:owned_volume(vol,key)
        if obj:
            owned_container(obj,key,volume)
            if not vol:raise ValueError('Original MySQL volume missing; no replacement created')
        data=credentials(root,create=not (obj or vol))
        if not data:raise ValueError('Original MySQL credentials missing; no replacement created')
        if not vol:
            made=hs.docker_run(prefix,['volume','create','--label',f'{LABEL}={key}',volume],timeout=20)
            if not made or made.returncode:raise ValueError('MySQL volume creation failed')
            owned_volume(inspect(prefix,'volume',volume),key)
        if not obj:
            fd,filename=tempfile.mkstemp(prefix='.mysql-env-',dir=private_dir(root))
            try:
                with os.fdopen(fd,'w',encoding='utf-8') as f:
                    f.write(f"MYSQL_ROOT_PASSWORD={data['admin_password']}\nMYSQL_ROOT_HOST=localhost\n"
                            f"MYSQL_DATABASE={DB}\nMYSQL_USER={DEVELOPER}\nMYSQL_PASSWORD={data['development_password']}\n")
                if os.name=='nt':
                    from platform_compat import protect_private_path
                    protect_private_path(Path(filename))
                made=hs.docker_run(prefix,['run','--detach','--pull=missing','--name',name,
                    '--label',f'{LABEL}={key}','--publish','127.0.0.1::3306',
                    '--mount',f'type=volume,source={volume},target={DATA}',
                    '--env-file',filename,hs.MYSQL_IMAGE],timeout=300)
            finally:Path(filename).unlink(missing_ok=True)
            if not made or made.returncode:raise ValueError('MySQL container creation failed; data and credentials preserved')
        elif not obj.get('State',{}).get('Running'):
            started=hs.docker_run(prefix,['start',name],timeout=60)
            if not started or started.returncode:raise ValueError('MySQL restart failed; data preserved')
        obj=inspect(prefix,'container',name);owned_container(obj,key,volume)
        state=details(root,obj)
        deadline=time.monotonic()+poll_seconds
        while time.monotonic()<deadline:
            check=host_query(state['port'],DEVELOPER,data['development_password'],'SELECT 1;')
            if check and check.returncode==0 and check.stdout.strip()=='1':break
            time.sleep(1)
        else:raise ValueError('MySQL TCP readiness deadline exceeded')
        sql=(f"CREATE USER IF NOT EXISTS '{READONLY}'@'%' IDENTIFIED BY '{data['readonly_password']}';\n"
             f"GRANT SELECT ON {DB}.* TO '{READONLY}'@'%';")
        result=_admin(prefix,name,sql)
        if not result or result.returncode:raise ValueError('MySQL read-only role setup failed')
        _verify_accounts(state,data)
        return state
    except (OSError,ValueError,TypeError,KeyError) as exc:
        return {'status':'blocked','reason':str(exc) if type(exc) is ValueError else 'MySQL setup failed; all persistent resources preserved'}
