"""Decide which Builders may work at the same time, and tell their changes apart.

Builders share one folder. Separate files are not enough to keep them out of
each other's way: two of them in one application break each other's builds,
tests and installed packages. So each application takes one Builder at a time.
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path, PurePosixPath

import orchestration as orch
from project_layout import project_state
from session_store import BUILDER_SLOTS, Store
from stack_inventory import is_mobile_app, read_manifest, read_text
from task_runtime import read_record

MAX_BUILDERS = len(BUILDER_SLOTS)
RECORD = 'concurrent-builders.json'

# Files that make a folder something with its own build, by the tool that reads them.
BUILD_FILES = {
    'package.json': 'js', 'pnpm-workspace.yaml': 'js', 'lerna.json': 'js', 'nx.json': 'js', 'turbo.json': 'js',
    'rush.json': 'js', 'deno.json': 'js', 'pom.xml': 'jvm', 'build.gradle': 'jvm', 'build.gradle.kts': 'jvm',
    'settings.gradle': 'jvm', 'settings.gradle.kts': 'jvm', 'pubspec.yaml': 'dart', 'pyproject.toml': 'python',
    'requirements.txt': 'python', 'setup.py': 'python', 'setup.cfg': 'python', 'Pipfile': 'python',
    'manage.py': 'python', 'composer.json': 'php', 'artisan': 'php', 'go.mod': 'go', 'go.work': 'go',
    'Cargo.toml': 'rust', 'Gemfile': 'ruby', 'mix.exs': 'elixir', 'CMakeLists.txt': 'cmake',
    'meson.build': 'meson', 'Package.swift': 'swift'}
BUILD_SUFFIXES = {'.sln': 'dotnet', '.slnx': 'dotnet', '.csproj': 'dotnet', '.fsproj': 'dotnet', '.vbproj': 'dotnet',
                  '.xcodeproj': 'swift', '.xcworkspace': 'swift'}
JS_WORKSPACE = ('pnpm-workspace.yaml', 'lerna.json', 'nx.json', 'turbo.json', 'rush.json')
# Before a new project has build files, only folder names tell its applications apart.
CONTAINERS = {'apps', 'packages', 'services', 'projects', 'modules', 'libs', 'clients', 'servers'}
SOURCE_FOLDERS = {'src', 'app', 'lib', 'test', 'tests', 'e2e', 'public', 'static', 'assets', 'styles', 'pages',
                  'components', 'routes', 'views', 'config', 'scripts', 'cmd', 'internal', 'pkg'}
RELATIVE_REFERENCE = re.compile(r'\.\.?(?:[/\\][\w.@+-]+)+')


def _kind(name):
    return BUILD_FILES.get(name) or BUILD_SUFFIXES.get(PurePosixPath(name).suffix)


def _only_tooling(folder, names):
    """A package.json that only starts or formats the applications below it."""
    data = read_manifest(folder/'package.json')
    return not (data.get('workspaces') or data.get('dependencies') or names & {*JS_WORKSPACE, 'src', 'app', 'pages', 'tsconfig.json'})


def _build_kinds(folder):
    try:
        names = {child.name for child in folder.iterdir()}
    except OSError:
        return set()
    kinds = {_kind(name) for name in names} - {None}
    if 'package.json' in names and 'js' in kinds and _only_tooling(folder, names):
        kinds.discard('js')
    return kinds


def application(root, name):
    """The folder whose build this path takes part in, relative to the project.

    Modules, workspace members and generated native folders belong to the
    outermost application or workspace that builds them together.
    """
    root = Path(root).resolve()
    path = PurePosixPath(name)
    stated = _kind(path.name)
    found, kinds = (path.parent, {stated}) if stated else (None, set())
    for folder in (path, *path.parents):
        here = _build_kinds(root/folder)
        if found is None:
            if here:
                found, kinds = folder, here
        elif here & kinds or here and is_mobile_app(root/folder):
            found, kinds = folder, kinds | here
    if found is not None:
        return found.as_posix()
    first = path.parts[0]
    if len(path.parts) == 1:
        return first if (root/first).is_file() or path.suffix else '.' if first.lower() in SOURCE_FOLDERS else first
    if first.lower() in SOURCE_FOLDERS:
        return '.'
    return '/'.join(path.parts[:2]) if first.lower() in CONTAINERS else first


def _references(root, app):
    """Applications that this one builds from, by relative path in its build files."""
    folder = Path(root).resolve()/app
    try:
        files = [child for child in folder.iterdir() if _kind(child.name) or child.name == 'tsconfig.json']
    except OSError:
        return set()
    found = set()
    for file in files:
        for value in RELATIVE_REFERENCE.findall(read_text(file)):
            target = os.path.relpath(os.path.normpath(folder/value.replace('\\', '/')), Path(root).resolve())
            if target != os.curdir and not target.startswith(os.pardir) and not os.path.isabs(target):
                found.add(application(root, Path(target).as_posix()))
    return found - {app}


def collision(root, left, right):
    """Why two write scopes cannot be worked on at the same time, or None."""
    if not left or not right:
        return 'unknown_scope', 'its files are not declared'
    if orch.overlaps(left, right):
        return 'overlapping_builder_scope', 'both would change the same files'
    ours, theirs = ({application(root, name) for name in scope} for scope in (left, right))
    shared = sorted(ours & theirs)
    if shared:
        place = 'the application in the project folder' if shared[0] == '.' else shared[0]
        return 'same_application', f'both work in {place}, where one would break the builds and tests of the other'
    for users, used in ((ours, theirs), (theirs, ours)):
        for app in sorted(users):
            linked = sorted(_references(root, app) & used)
            if linked:
                return 'linked_application', f'{app} is built from {linked[0]}'
    return None


def refusal(root, paths, *, exclude=None, running=None):
    """Why a Builder cannot start on these files now, or None."""
    running = orch.active_builders(root, exclude=exclude) if running is None else running
    for worker in running:
        found = collision(root, paths, worker.get('scope'))
        if found:
            return {'blocker': found[0], 'reason': f'Wait for Builder task {worker["task_id"]}: {found[1]}. Continue independent work.',
                    'active_builder_tasks': running}
    if len(running) >= MAX_BUILDERS:
        return {'blocker': 'builder_limit', 'reason': f'{MAX_BUILDERS} Builders are already working. Collect one result first.',
                'active_builder_tasks': running}
    return None


def start_together(root, items, running):
    """The items, in plan order, that can all be given to Builders now."""
    chosen, busy = [], list(running)
    for item in items:
        if not refusal(root, item['paths'], running=busy):
            chosen.append(item['id'])
            busy.append({'task_id': item['id'], 'scope': item['paths']})
    return chosen


def slot(folder):
    """The Builder conversation that this task's current attempt runs in."""
    value = read_record(Path(folder)/'worker-launch.json').get('slot')
    return value if value in BUILDER_SLOTS else BUILDER_SLOTS[0]


def context_file(root, provider, name):
    suffix = '' if name == BUILDER_SLOTS[0] else name.removeprefix(BUILDER_SLOTS[0])
    return project_state(root)/'local'/f'builder-context-{provider}{suffix}.json'


def choose_slot(root, folder):
    """Pick a free conversation, under the launch lock.

    A task gets its own conversation back. Otherwise prefer one that no open
    task may still need for a correction.
    """
    store = Store(root)
    provider = store._configured_roles()[0]
    runs = project_state(root)/'runs'
    busy = {slot(runs/worker['task_id']) for worker in orch.active_builders(root, exclude=folder.name)}
    free = [name for name in BUILDER_SLOTS if name not in busy]
    if not free:
        raise ValueError('No free Builder conversation')
    for name in free:
        # Somebody uses it outside a Gaston task, so nobody knows which files
        # they edit. Starting there is refused with the exact explanation.
        if store.active(provider, name):
            return name

    def rank(name):
        bound = read_record(context_file(root, provider, name))
        task = bound.get('task_id')
        if task == folder.name:
            return 0, 0
        state = read_record(runs/task/'state.json') if isinstance(task, str) and orch.SAFE_TASK.fullmatch(task) else {}
        needed = state and not state.get('lead_verified') and state.get('stage') not in ('slice_reviewed', 'superseded', 'abandoned')
        return (2 if needed else 1), bound.get('recorded_at') or 0
    return min(free, key=rank)


def record_start(root, folder):
    """Note on both sides which Builders work at the same time, under the launch lock."""
    runs = project_state(root)/'runs'
    others = [worker['task_id'] for worker in orch.active_builders(root, exclude=folder.name)]
    orch.put(folder/RECORD, {'tasks': others, 'recorded_at': time.time()})
    for other in others:
        known = read_record(runs/other/RECORD).get('tasks') or []
        if folder.name not in known:
            orch.put(runs/other/RECORD, {'tasks': [*known, folder.name], 'recorded_at': time.time()})


def _edited(folder, since=0):
    """Files the provider's own log shows this Builder editing. Shell writes are not in it."""
    from builder_activity import edited_paths
    return edited_paths(folder, since=since)


def changes_by_others(root, folder, names, reported=()):
    """Which of these changes belong to a Builder that worked at the same time.

    Never one that this Builder reported or that its own log shows it editing.
    The other Builder's result lists the change, so it is still reviewed once.
    """
    folder = Path(folder)
    others = [folder.parent/tid for tid in read_record(folder/RECORD).get('tasks') or []
              if isinstance(tid, str) and orch.SAFE_TASK.fullmatch(tid)]
    if not others or not names:
        return {}
    started = read_record(folder/'worker.json').get('started_at')
    own = set(reported) | _edited(folder, started if isinstance(started, (int, float)) else 0)
    ours = {application(root, name) for name in read_record(folder/'task.json').get('write_scope') or []}
    names = [name for name in names if name not in own]
    declared, nearby = {}, {}
    for other in others:
        scope = read_record(other/'task.json').get('write_scope') or []
        theirs = {application(root, name) for name in scope} - ours
        edited = _edited(other) | set(read_record(other/'build.json').get('changed_files') or [])
        for name in names:
            if orch.within(name, scope) or name in edited:
                declared.setdefault(name, other.name)
            elif application(root, name) in theirs:
                nearby.setdefault(name, other.name)
    return {**nearby, **declared}


def working_elsewhere(root, folder):
    """Files that other Builders are changing right now. Reads records only."""
    running = []
    for other in (project_state(root)/'runs').glob('*'):
        if other.name == Path(folder).name or other.is_symlink() or not other.is_dir():
            continue
        if read_record(other/'state.json').get('stage') in orch.RUNNING:
            task = read_record(other/'task.json')
            if task.get('owner') != 'lead' and task.get('write_scope'):
                running.append((other.name, task['write_scope']))
    return running


def assert_builder_edit(root, task_id, names):
    """Keep one Builder's direct edits out of the files another one is working on."""
    if not isinstance(task_id, str) or not orch.SAFE_TASK.fullmatch(task_id):
        return
    folder = project_state(root)/'runs'/task_id
    own = read_record(folder/'task.json').get('write_scope') or []
    for other, scope in working_elsewhere(root, folder):
        for name in names:
            if orch.within(name, scope) and not orch.within(name, own):
                raise ValueError(f'{name} is being changed by another Builder right now. Leave it; '
                                 'say in remaining_risks exactly what your work needs there.')


def prompt_facts(root, folder):
    """What a Builder must know about the others, whether or not they have started yet."""
    text = ('Other Builders may be working on other applications of this project at the same time. '
            'Changes that appear outside your paths are theirs: do not edit, revert or repair them, and do not wait for them. '
            'Stop only processes you started; if a port is taken, use another one.')
    running = working_elsewhere(root, folder)
    if running:
        text += ' Being changed by others now: ' + '; '.join(', '.join(scope[:8]) for _, scope in running) + '.'
    return text
