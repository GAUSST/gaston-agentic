"""Recognize a moved, renamed or copied project folder during `dev init`.

Local state records the folder it belongs to, so a conversation can never be
used from an unrelated project. When the folder itself moved, the developer
confirms it once here; nothing else may change the recorded folder.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil

from project_layout import project_state

# Every local record that names its project folder, and the field that does.
RECORDS = (('sessions.json', 'root'), ('setup-status.json', 'project'),
           ('setup-progress.json', 'workspace'))


def _records(root: Path):
    import workspace_snapshot
    local = project_state(root) / 'local'
    yield from ((local / name, field) for name, field in RECORDS)
    yield workspace_snapshot.path_for(root), 'workspace'


def _read(path: Path):
    if path.is_symlink() or not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def previous_folder(root: Path) -> str | None:
    """Return the other folder this project's local state still names, if any."""
    root = Path(root).resolve()
    for path, field in _records(root):
        saved = (_read(path) or {}).get(field)
        if isinstance(saved, str) and saved and saved != str(root):
            return saved
    return None


def is_copy(root: Path, previous: str) -> bool:
    """The original project still exists separately and keeps its conversations."""
    old = Path(previous)
    try:
        if not old.is_dir() or os.path.samefile(old, root):
            return False
    except OSError:
        return True  # An unreadable original is not proof that the project moved.
    registry = _read(project_state(old) / 'local/sessions.json')
    return bool(registry) and registry.get('root') == previous


def rebind(root: Path, previous: str, *, keep_sessions: bool) -> None:
    """Point local state at this folder. Live owners are still checked afterwards."""
    from orchestration import put
    from session_store import PROVIDERS, ROLES, Store
    root = Path(root).resolve()
    store = Store(root)
    with store.registry_write():
        for path, field in _records(root):
            data = _read(path)
            if not data or not isinstance(data.get(field), str) or data[field] == str(root):
                continue
            if path == store.registry and not keep_sessions:
                # Keep the old identities as history, never as usable sessions.
                data.setdefault('archive', []).append(
                    {'copied_from': previous, 'sessions': data.get('sessions') or data.get('roles')})
                data.pop('roles', None)
                data['sessions'] = {p: {r: None for r in ROLES} for p in PROVIDERS}
            put(path, {**data, field: str(root)})
    for provider in PROVIDERS:
        for role in ROLES:
            marker = store.marker(provider, role)
            if keep_sessions:
                data = _read(marker)
                if data and data.get('root') != str(root):
                    put(marker, {**data, 'root': str(root)})
            else:
                # These records describe processes of the original project.
                lock = store.locks / f'{provider}-{role}'
                if not marker.is_symlink():marker.unlink(missing_ok=True)
                if lock.is_dir() and not lock.is_symlink():shutil.rmtree(lock)


def reconcile(root: Path, *, interactive: bool, lang: str = 'en') -> None:
    """Ask once whether this folder continues the recorded project."""
    from setup_wizard import tr, yesno
    root = Path(root).resolve()
    previous = previous_folder(root)
    if previous is None:
        return
    copied = is_copy(root, previous)
    if not interactive:
        raise RuntimeError(f'This project was set up in {previous}. Run dev init in an interactive terminal to use it in {root}.')
    print(tr(lang, f'  This project was set up in: {previous}', f'  Ce projet a été configuré dans : {previous}'))
    print(tr(lang, f'  It is now in: {root}', f'  Il se trouve maintenant dans : {root}'))
    if copied:
        question = tr(lang, 'The original still exists and keeps its conversations. Set up this copy with new ones?',
                            'L’original existe toujours et garde ses conversations. Configurer cette copie avec de nouvelles ?')
    else:
        question = tr(lang, 'Continue the same project here, with its saved conversations?',
                            'Continuer le même projet ici, avec ses conversations enregistrées ?')
    if not yesno(question, default=True, interactive=True, lang=lang):
        raise RuntimeError('Setup stopped; no saved project state was changed.')
    rebind(root, previous, keep_sessions=not copied)
