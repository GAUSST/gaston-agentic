"""Project-owned Gaston adapter removal for centrally installed runtime.

Uninstall never touches application files, legacy .agentic state, the global
Python distribution, user Git metadata or external provider transcripts.
"""
from __future__ import annotations

import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import shutil
import sys

from .project_layout import read_project_marker


def _state(root: Path) -> Path:
    root = Path(root).resolve()
    read_project_marker(root)
    data = root / '.gaston'
    if data.is_symlink() or not data.is_dir():
        raise RuntimeError('Refusing a linked or invalid Gaston project directory')
    return data


def _use_engine_modules(root: Path) -> None:
    """Engine modules import each other by name and read this project's state."""
    engine = str(Path(__file__).resolve().parent)
    if engine not in sys.path:
        sys.path.insert(0, engine)
    os.environ['GASTON_ENGINE_PROJECT'] = str(root)
    os.environ['GASTON_ENGINE_MODE'] = 'central'


def _managed_hook(command: object, root: Path, provider: str) -> bool:
    """Recognize Gaston's hook of any engine version, present or already removed."""
    from native_hooks import _hook_command_args
    if not isinstance(command, str):
        return False
    try:
        args = _hook_command_args(command, provider)
    except ValueError:
        return False
    if len(args) != 3 or args[2] != provider:
        return False
    script = (PureWindowsPath if os.name == 'nt' else PurePosixPath)(args[1])
    return script.is_absolute() and script.parts[-2:] == ('gaston_engine', 'native_hooks.py')


def _settle_finished_work(root: Path, data: Path) -> None:
    """Clear records of processes that are proven to have ended.

    A lock file stays on disk after normal use, so its existence says nothing
    about a running worker. Ask the operating system instead.
    """
    local = data / 'local'
    worker = local / 'native-hooks' / 'feedback-worker.lock'
    if any(path.is_symlink() for path in (local, worker.parent, worker, local/'locks', worker.parent/'active')):
        raise RuntimeError('Refusing symbolic link in Gaston activity state')
    from runtime_recovery import feedback_worker_busy
    from session_store import PROVIDERS, ROLES, Store
    if (worker.exists() or (worker.parent / 'worker-lock').exists()) and feedback_worker_busy(root):
        raise RuntimeError('Managed Gaston feedback worker is active; close it before uninstalling')
    if any(path.is_dir() and any(path.iterdir()) for path in (local/'locks', worker.parent/'active')):
        store = Store(root)
        for provider in PROVIDERS:
            for role in ROLES:
                store.active(provider, role)


def _assert_no_active_workers(root: Path, data: Path) -> None:
    _settle_finished_work(root, data)
    import project_tools
    if project_tools.running(root):
        raise RuntimeError('Gaston is still installing test tools for this project; try again in a few minutes')
    local = data / 'local'
    active = local / 'native-hooks' / 'active'
    locks = local / 'locks'
    for path in (active, locks):
        if path.is_symlink():
            raise RuntimeError('Refusing symbolic link in Gaston activity state')
        if path.is_dir() and any(path.iterdir()):
            raise RuntimeError('Managed Gaston session or worker is active; close it before uninstalling')


_PLAYWRIGHT_BIN_LINKS = {
    'local/playwright-tests/node_modules/.bin/playwright-core': '../playwright-core/cli.js',
    'local/playwright-tests/node_modules/.bin/playwright': '../@playwright/test/cli.js',
}


def _assert_no_links(data: Path) -> None:
    """Permit only exact, internal npm links created by the Playwright harness.

    The walk never descends through symlinks. rmtree removes file symlinks as
    links, not their targets. All other links (including redirected targets
    and linked ancestor directories) remain blockers.
    """
    for current, dirs, files in os.walk(data, followlinks=False):
        folder = Path(current)
        for item in dirs + files:
            path = folder / item
            if not path.is_symlink():
                continue
            relative = path.relative_to(data).as_posix()
            expected = _PLAYWRIGHT_BIN_LINKS.get(relative)
            # Require a symlink-attack-resistant recursive deletion and the
            # exact relative npm target; never relax the guard on other hosts.
            if (item in files and expected is not None
                    and shutil.rmtree.avoids_symlink_attacks
                    and os.readlink(path) == expected
                    and path.resolve().is_relative_to(data.resolve())
                    and path.is_file()):
                continue
            raise RuntimeError('Full erase refused: symbolic links exist inside .gaston; '
                               'unrecognized link: .gaston/' + relative)


def uninstall_project(root: Path, *, input_fn=input, output=print) -> bool:
    """Require explicit selection and confirmation; preserve context by default."""
    root = Path(root).resolve()
    data = _state(root)
    _use_engine_modules(root)
    from uninstall import _remove_hooks
    _assert_no_active_workers(root, data)
    marker = data / 'project.json'
    output('GASTON CENTRAL — PROJECT UNINSTALL')
    output('  Keep (default): remove project adapter; retain ALL project context.')
    output('  Erase: delete local .gaston data after separate explicit approval.')
    hooks = _remove_hooks(root, apply=False, owned=_managed_hook)
    output('  Both remove the Gaston hooks from this project\'s provider settings.')
    for line in hooks:
        output('    ' + line)
    output('  Application files, legacy .agentic, external provider transcripts')
    output('  and the globally installed engine/CLI will NOT be removed.')
    from uninstall import choose_mode
    selection = choose_mode(input_fn, 'Mode [keep/erase] (default: keep; other answers cancel): ')
    if selection not in ('', 'keep', 'erase'):
        output('Cancelled. No files changed.')
        return False
    erase = selection == 'erase'
    if erase:
        _assert_no_links(data)
        output('  ERASE LOCAL DATA: ' + str(data))
        if input_fn('Type ERASE GASTON DATA: ').strip() != 'ERASE GASTON DATA':
            output('Cancelled. No files changed.')
            return False
    else:
        output('  KEEP PROJECT CONTEXT: ' + str(data))
    if input_fn('Type UNINSTALL to confirm: ').strip() != 'UNINSTALL':
        output('Cancelled. No files changed.')
        return False

    # Refuse unsafe ownership changes while the user answers prompts.
    _state(root)
    _assert_no_active_workers(root, data)
    # Hooks first: a leftover hook would call an engine this project no longer uses.
    _remove_hooks(root, apply=True, owned=_managed_hook)
    from .ui_quality import remove_owned_skills
    remove_owned_skills(Path(root), output=output)
    from .performance_engineering import remove_owned_skills as remove_performance_skills
    remove_performance_skills(Path(root), output=output)
    if erase:
        _assert_no_links(data)
        shutil.rmtree(data)
        output('Local Gaston project adapter and context erased.')
    else:
        if marker.is_symlink():
            raise RuntimeError('Refusing linked Gaston project adapter')
        marker.unlink()
        try:
            data.rmdir()
        except OSError:
            pass
        output('Gaston project adapter removed. Project context preserved.')
    from linux_userns import clean_up
    from setup_wizard import yesno
    try:
        clean_up(root, interactive=input_fn is input, ask=yesno, output=output)
    except (EOFError, KeyboardInterrupt):
        # The project itself is done. What remains is named again at the next uninstall.
        output('\nWhat Gaston set up on this machine for isolated checks stays.')
    return True
