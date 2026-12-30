"""Project-native checks for every language without a managed runner of its own.

Test commands are project-owned. Discovery never executes them or installs tools.
A declared integration suite is separate from unit and device acceptance.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess

import native_test_runner
import stack_inventory

BACKENDS={'Node.js backend','Django','FastAPI','Flask','PHP','Laravel','Symfony','Python'}
MOBILE={'React Native','Expo'}
# Files whose change can alter how the project behaves, for languages where
# Gaston only runs the command that the project declares.
LANGUAGES={'JavaScript / TypeScript package':{'.js','.mjs','.cjs','.jsx','.ts','.mts','.cts','.tsx','.vue','.svelte'},
           'Go':{'.go','.mod','.sum'},'Rust':{'.rs','.toml'},'Ruby':{'.rb','.gemspec','.rake','.erb'},
           '.NET':{'.cs','.fs','.vb','.csproj','.fsproj','.vbproj','.sln','.slnx','.razor','.cshtml','.props','.targets'},
           'Swift / Apple':{'.swift','.m','.mm','.h','.storyboard','.xib','.pbxproj'},'Dart':{'.dart'},
           'Elixir':{'.ex','.exs','.eex','.heex'},'C / C++':{'.c','.cc','.cpp','.cxx','.h','.hh','.hpp','.cmake'},
           'Android':{'.kt','.kts','.java','.xml','.gradle','.toml','.pro'}}
DEVICE={*MOBILE,'Android','Swift / Apple'}
KINDS={'native_unit','native_integration'}
DESCRIPTOR=stack_inventory.TEST_CONTRACT


def components(root):
    return [row for row in stack_inventory.discover(root)
            if set(row['technologies']) & (BACKENDS|MOBILE)]


def tested_components(root):
    """Every project that is tested by its own command, in any language."""
    rows=[]
    for row in stack_inventory.discover(root):
        labels=set(row['technologies'])
        if labels & (BACKENDS|MOBILE|set(LANGUAGES)):rows.append(row)
        # Java and Flutter have managed runners; anything else can declare a command.
        elif not labels & {'Java / JVM','Flutter'} and (Path(root)/row['path']/DESCRIPTOR).is_file():rows.append(row)
    return rows


def managed(labels):
    """Stacks whose server or device behavior Gaston already knows how to ask for."""
    return bool(set(labels) & (BACKENDS|MOBILE))


def relevant(labels, path):
    suffixes=set().union(*(LANGUAGES[label] for label in labels if label in LANGUAGES))
    return Path(path).suffix.lower() in suffixes


def suggest(root, project, labels):
    """The command this project already uses for its tests, with results Gaston can read.

    Only what the project's own files show. None means the developer or the
    Lead has to name the command.
    """
    folder=Path(root)/project;labels=set(labels)
    def has(*names):return any((folder/name).exists() for name in names)
    def check(argv,*reports):return {'argv':argv,'reports':list(reports)}
    if 'Go' in labels:return check(['go','test','-count=1','-json','./...'],'stdout:go')
    if 'Rust' in labels:
        workspace=['--workspace'] if '[workspace]' in stack_inventory.read_text(folder/'Cargo.toml') else []
        return check(['cargo','test','--offline','--no-fail-fast',*workspace],'stdout:cargo')
    if '.NET' in labels:return check(['dotnet','test','--logger','trx','--results-directory','{results}'],'results:**/*.trx')
    if 'Android' in labels:
        runner='./gradlew' if has('gradlew') else 'gradle'
        return check([runner,'--offline','--no-build-cache','cleanTestDebugUnitTest','testDebugUnitTest','--continue'],
                     '**/build/test-results/testDebugUnitTest/*.xml')
    if 'Swift / Apple' in labels:
        return check(['swift','test','--parallel','--xunit-output','{results}/tests.xml'],'results:*.xml') if has('Package.swift') else None
    if labels & {'Python','Django','FastAPI','Flask'}:
        text=' '.join(stack_inventory.read_text(folder/name) for name in ('pyproject.toml','requirements.txt','requirements-dev.txt','Pipfile','setup.cfg','tox.ini'))
        if 'pytest' in text or has('pytest.ini','conftest.py','tests/conftest.py'):
            local=next((name for name in ('.venv/Scripts/python.exe','.venv/bin/python','venv/Scripts/python.exe','venv/bin/python') if has(name)),None)
            return check([local or ('python' if os.name=='nt' else 'python3'),'-m','pytest','--junitxml={results}/tests.xml'],'results:tests.xml')
        return None
    if labels & {'PHP','Laravel','Symfony'}:
        for tool in ('pest','phpunit'):
            if has('vendor/bin/'+tool):return check(['vendor/bin/'+tool,'--log-junit','{results}/tests.xml'],'results:tests.xml')
        return None
    if 'Ruby' in labels:
        if has('.rspec','spec'):return check(['bundle','exec','rspec','--format','json','--out','{results}/tests.json'],'results:tests.json')
        if has('bin/rails'):return check(['bin/rails','test','-v'],'stdout:minitest')
        return check(['bundle','exec','rake','test','TESTOPTS=-v'],'stdout:minitest') if has('Rakefile') and has('test') else None
    words=_single_test_command(stack_inventory.package(folder/'package.json')[1]) if has('package.json') else []
    local=['npm','exec','--offline','--']
    runner,given=(words[0],words[1:]) if words else (None,[])
    if any(x.split('=')[0] in ('--reporter','--outputFile','--json','--test-reporter','--test-reporter-destination','--watch','--watchAll') for x in given):
        return None  # These decide where the results go, or never finish.
    if runner=='vitest':
        return check([*local,'vitest','run','--reporter=junit','--outputFile={results}/tests.xml',*given[given[:1]==['run']:]],'results:tests.xml')
    if runner=='jest':
        return check([*local,'jest','--ci','--json','--outputFile={results}/tests.json',*given],'results:tests.json')
    if runner=='node' and given[:1]==['--test']:
        return check(['node','--test','--test-reporter=tap',*given[1:]],'stdout:tap')
    return None


def _single_test_command(scripts):
    """The words of the test script, or nothing when it does more than run one tool.

    Preparation and extra checks belong to the project's tests. A command that
    leaves them out would call itself complete, so the project declares its own.
    """
    script=scripts.get('test','')
    if not isinstance(script,str) or 'pretest' in scripts or 'posttest' in scripts:return []
    unquoted=re.sub(r'"[^"$`\\\\]*"|\'[^\']*\'','',script)
    if re.search(r'[&|;<>()$`*?\[\]{}~\\\\"\'\n%]',unquoted):return []
    words=shlex.split(script)
    return words[1:] if words[:1]==['npx'] else words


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


FORMAT=('{"version":1,"checks":{"native_unit":{"argv":["npm","run","test:unit"],"reports":["reports/unit.xml"],"timeout_seconds":120}}}; '
        'native_integration has the same fields. Reports in a private folder: use {results}/unit.xml in argv and results:unit.xml in reports')


def problem(root, project):
    """Why the project's own declaration does not count, or None."""
    try:
        descriptor(root,project)
    except (OSError,ValueError,TypeError) as exc:
        return f'{(Path(project)/DESCRIPTOR).as_posix()} exists but is ignored: {exc}. Expected: {FORMAT}'
    return None


def gates(root, project):
    try:
        return descriptor(root,project)
    except (OSError,ValueError,TypeError):
        # Planner represents missing/invalid required configuration as a coverage gap.
        return {}


def contracts(root, project, labels=None):
    """What to run for this project: its own declaration, or the command its files show.

    A declaration that cannot be read counts as nothing. Guessing around it
    would test something other than what the project asked for.
    """
    try:
        declared=descriptor(root,project)
    except (OSError,ValueError,TypeError):
        return {}
    if 'native_unit' in declared:return declared
    if labels is None:
        labels=next((row['technologies'] for row in tested_components(root) if row['path']==project),())
    command=suggest(root,project,labels) if labels else None
    return {**declared,**({'native_unit':{**command,'timeout_seconds':600}} if command else {})}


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


def missing_commands(root):
    """Return (project path, exact commands) for dependencies a project declares but lacks."""
    found=[]
    for row in components(root):
        try:commands=dependency_plan(Path(root)/row['path'],set(row['technologies']))
        except (OSError,ValueError,TypeError):commands=[]
        if commands:found.append((row['path'],commands))
    return found


def missing_system_tools(root):
    """Interpreters and package managers a detected project needs from the system."""
    missing=[]
    for row in components(root):
        ready=prerequisites(Path(root)/row['path'],set(row['technologies']))
        if ready.get('Node.js') is False:missing.extend(['node','npm'])
        if ready.get('PHP') is False:missing.append('php')
        if ready.get('Composer') is False:missing.append('composer')
    return list(dict.fromkeys(missing))


def install_dependencies(folder, commands):
    """Run commands the developer approved. Return None, or why they did not finish."""
    from platform_compat import prepare_subprocess
    from terminal_ui import command_output
    folder=Path(folder)
    pending=folder/'.venv/.gaston-setup-pending'
    python_install=any('-m' in argv and 'pip' in argv for argv in commands)
    for argv in commands:
        shown=' '.join(argv)
        try:
            if python_install and '-m' in argv and 'pip' in argv:
                pending.write_text('Project requirements installation incomplete\n',encoding='utf-8')
            argv,env,_=prepare_subprocess(argv,dict(os.environ))
            if subprocess.run(argv,cwd=folder,env=env,timeout=900,**command_output()).returncode:
                return shown+' failed'
        except (OSError,ValueError,subprocess.TimeoutExpired) as exc:
            return shown+': '+str(exc)
    if python_install:pending.unlink(missing_ok=True)
    return None
