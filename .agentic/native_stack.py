"""Project-native checks for Node, React Native, Python and PHP.

Test commands are project-owned. Discovery never executes them or installs tools.
A declared integration suite is separate from unit and device acceptance.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import native_test_runner
import stack_inventory

BACKENDS={'Node.js backend','Django','FastAPI','Flask','PHP','Laravel','Symfony','Python'}
MOBILE={'React Native','Expo'}
KINDS={'native_unit','native_integration'}
DESCRIPTOR='gaston-native-tests.json'


def components(root):
    return [row for row in stack_inventory.discover(root)
            if set(row['technologies']) & (BACKENDS|MOBILE)]


def descriptor(root, project):
    root=Path(root).resolve()
    folder=root/project
    if Path(project).is_absolute() or '..' in Path(project).parts or folder.resolve()!=folder:
        raise ValueError('Choose a workspace-relative native project')
    path=folder/DESCRIPTOR
    if not path.exists():
        return {}
    raw=stack_inventory.read_text(path)
    if not raw:
        raise ValueError('Native test descriptor is empty, too large or linked')
    data=json.loads(raw)
    if not isinstance(data,dict) or set(data)-{'version','checks'} or data.get('version')!=1 or not isinstance(data.get('checks'),dict):
        raise ValueError('Expected native test descriptor version 1 with checks')
    result={}
    for kind,entry in data['checks'].items():
        if kind not in KINDS or not isinstance(entry,dict) or set(entry)-{'argv','reports','timeout_seconds'}:
            raise ValueError('Unsupported native test check')
        normalized={'argv':entry.get('argv'),'reports':entry.get('reports'),'timeout_seconds':entry.get('timeout_seconds',600)}
        native_test_runner.validate(root,project,**normalized)
        result[kind]=normalized
    return result


def gates(root, project):
    try:
        return descriptor(root,project)
    except (OSError,ValueError,TypeError):
        # Planner represents missing/invalid required configuration as a coverage gap.
        return {}


def python_executable(folder):
    for name in ('.venv/Scripts/python.exe','.venv/bin/python','venv/Scripts/python.exe','venv/bin/python'):
        if (folder/name).is_file(): return str(folder/name)
    return shutil.which('python3') or shutil.which('python')


def package_manager(folder):
    # Preserve the actual chosen package manager and refuse ambiguous lockfiles.
    matches=[(name,lock) for name,lock in (('npm','package-lock.json'),('pnpm','pnpm-lock.yaml'),('yarn','yarn.lock'),('bun','bun.lock'),('bun','bun.lockb')) if (folder/lock).is_file()]
    managers={x[0] for x in matches}
    if len(managers)>1: return None
    if matches: return matches[0][0]
    try: data=json.loads(stack_inventory.read_text(folder/'package.json'))
    except ValueError: data={}
    field=data.get('packageManager','') if isinstance(data,dict) else ''
    if isinstance(field,str) and '@' in field:
        manager=field.split('@',1)[0]
        return manager if manager in ('npm','pnpm','yarn','bun') else None
    return 'npm'


def javascript_dependencies_present(folder):
    """Dependencies may be installed at the root of an npm, pnpm or Yarn workspace."""
    folder=Path(folder).resolve()
    if (folder/'node_modules').is_dir(): return True
    for parent in folder.parents:
        try: data=json.loads(stack_inventory.read_text(parent/'package.json'))
        except (OSError,ValueError): data={}
        if (parent/'pnpm-workspace.yaml').is_file() or (isinstance(data,dict) and data.get('workspaces')):
            return (parent/'node_modules').is_dir()
    return False


def prerequisites(folder, labels):
    folder=Path(folder)
    labels=set(labels)
    checks={}
    if labels & (MOBILE|{'Node.js backend'}):
        pm=package_manager(folder)
        checks['Node.js']=bool(shutil.which('node'))
        checks['Package manager ('+str(pm)+')']=bool(pm and shutil.which(pm))
        # Do not treat node_modules existence as proof of usable tests.
        checks['Project JavaScript dependencies present']=javascript_dependencies_present(folder)
    if labels & {'Python','Django','FastAPI','Flask'}:
        checks['Python interpreter']=bool(python_executable(folder))
        if any((folder/name).is_file() for name in ('requirements.txt','requirements-dev.txt')):
            checks['Project Python environment present']=any((folder/name).is_file() for name in ('.venv/bin/python','.venv/Scripts/python.exe','venv/bin/python','venv/Scripts/python.exe')) and not (folder/'.venv/.gaston-setup-pending').exists()
    if labels & {'PHP','Laravel','Symfony'}:
        checks['PHP']=bool(shutil.which('php'))
        if (folder/'composer.json').is_file():
            checks['Composer']=bool(shutil.which('composer'))
            checks['Project Composer dependencies present']=(folder/'vendor/autoload.php').is_file()
    return checks


def dependency_plan(folder, labels):
    """Only known lockfile-native commands. Never silently select new dependencies."""
    folder=Path(folder); labels=set(labels)
    commands=[]
    if labels & (MOBILE|{'Node.js backend'}) and not javascript_dependencies_present(folder):
        pm=package_manager(folder)
        if pm and shutil.which(pm):
            if pm=='npm' and (folder/'package-lock.json').is_file(): commands.append(['npm','ci'])
            elif pm=='pnpm' and (folder/'pnpm-lock.yaml').is_file(): commands.append(['pnpm','install','--frozen-lockfile'])
            elif pm=='bun' and any((folder/x).is_file() for x in ('bun.lock','bun.lockb')): commands.append(['bun','install','--frozen-lockfile'])
            # Yarn classic/modern have different immutable flags; do not guess.
            elif pm=='yarn' and (folder/'yarn.lock').is_file():
                data=json.loads(stack_inventory.read_text(folder/'package.json'))
                manager=data.get('packageManager','')
                if isinstance(manager,str) and manager.startswith('yarn@'):
                    version=manager.split('@',1)[1]
                    if version.split('.')[0].isdigit():
                        commands.append(['yarn','install','--frozen-lockfile' if version.startswith('1.') else '--immutable'])
    if labels & {'Python','Django','FastAPI','Flask'}:
        # Only an explicit requirements file; never install into Gaston's own
        # interpreter or a global Python. Existing private project venvs reused.
        local=folder/('.venv/Scripts/python.exe' if os.name=='nt' else '.venv/bin/python')
        system=python_executable(folder)
        requirements=[name for name in ('requirements.txt','requirements-dev.txt') if (folder/name).is_file()]
        pending=folder/'.venv/.gaston-setup-pending'
        if system and requirements and not (folder/'.venv').is_symlink() and all(not (folder/name).is_symlink() for name in requirements) and (not local.is_file() or pending.is_file()):
            if not local.is_file():commands.append([system,'-m','venv','.venv'])
            commands.extend([[str(local),'-m','pip','install','-r',name] for name in requirements])
    if labels & {'PHP','Laravel','Symfony'} and shutil.which('composer') and (folder/'composer.lock').is_file() and not (folder/'vendor/autoload.php').is_file():
        commands.append(['composer','install','--no-interaction'])
    return commands


def prepare(root, *, interactive, ask, lang='en', output=print):
    """Offer exact commands for missing native dependencies during explicit init."""
    import host_setup
    import shlex
    results=[]
    for row in components(root):
        path=row['path'];folder=Path(root)/path;labels=set(row['technologies'])
        before=prerequisites(folder,labels)
        missing=[]
        if 'Node.js' in before and not before['Node.js']:missing.extend(['node','npm'])
        if before.get('PHP') is False:missing.append('php')
        if before.get('Composer') is False:missing.append('composer')
        if missing:host_setup.install(missing,interactive=interactive,ask=ask,lang=lang)
        try:commands=dependency_plan(folder,labels)
        except (OSError,ValueError,TypeError):commands=[]
        if commands and interactive:
            output('  '+path+': '+', '.join(sorted(labels)))
            for argv in commands:output('    '+shlex.join(argv))
            if ask('Install the displayed project dependencies? Project package scripts may execute.' if lang!='fr' else
                   'Installer les dépendances affichées ? Les scripts du projet peuvent être exécutés.',
                   default=True,interactive=True,lang=lang):
                from platform_compat import prepare_subprocess
                pending=folder/'.venv/.gaston-setup-pending'
                completed=True
                python_install=any('-m' in argv and 'pip' in argv for argv in commands)
                for argv in commands:
                    try:
                        if python_install and '-m' in argv and 'pip' in argv:
                            pending.write_text('Project requirements installation incomplete\n',encoding='utf-8')
                        argv,env,_=prepare_subprocess(argv,dict(os.environ))
                        if subprocess.run(argv,cwd=folder,env=env,timeout=900).returncode:
                            completed=False;break
                    except (OSError,ValueError,subprocess.TimeoutExpired):
                        completed=False;break
                if python_install and completed:pending.unlink(missing_ok=True)
                if not completed:output('    Dependency preparation did not finish; rerun dev init after resolving the reported error.')
        results.append({'project':path,'checks':prerequisites(folder,labels),
                        'test_contract':bool(gates(root,path))})
    return results
