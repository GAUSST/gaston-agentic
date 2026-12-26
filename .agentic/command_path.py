"""Offer `dev` on Windows without offering Gaston's private Python with it.

A Windows environment keeps python.exe, pip.exe and dev.exe in one Scripts
folder. Installers up to v2.7.0 put that whole folder first in the user's PATH,
so typing `python` or `pip` could run Gaston's copies. The PATH entry is now a
folder that holds nothing but dev.exe. macOS and Linux never had this problem:
there only a `dev` link is created, in ~/.local/bin.

The original dev.exe stays where it is. Terminals that are already open still
have the old PATH and find `dev` there.
"""
from __future__ import annotations

import os
from pathlib import Path
import tempfile

OWNER = 'gaston-agentic-bootstrap-v1'
USER_ENVIRONMENT = 'Environment'  # Below HKEY_CURRENT_USER.


def _same_folder(entry: str, folder: Path) -> bool:
    return entry.strip().strip('"').rstrip('\\/').casefold() == str(folder).rstrip('\\/').casefold()


def corrected(value: str, private: Path, public: Path, *, register: bool = False) -> str:
    """Put the public folder where Gaston's private folder was; keep every other entry as written."""
    entries = value.split(';') if value else []
    if not any(_same_folder(entry, private) for entry in entries):
        if register and not any(_same_folder(entry, public) for entry in entries):
            entries.insert(0, str(public))
        return ';'.join(entries)
    kept, placed = [], any(_same_folder(entry, public) for entry in entries)
    for entry in entries:
        if not _same_folder(entry, private):
            kept.append(entry)
        elif not placed:
            kept.append(str(public))
            placed = True
    return ';'.join(kept)


def publish(base: Path) -> tuple[Path, Path]:
    """Provide dev.exe alone in its own folder; return the private and that public folder.

    The launcher that pip creates names its Python by absolute path, so a copy
    runs the same installation from any folder.
    """
    private, public = base/'bootstrap/Scripts', base/'bin'
    target = public/'dev.exe'
    if public.is_symlink() or target.is_symlink():
        raise OSError('Refusing linked Gaston command folder: ' + str(public))
    data = (private/'dev.exe').read_bytes()
    if target.is_file() and target.read_bytes() == data:
        return private, public
    public.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix='.dev-', dir=public)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        os.replace(temporary, target)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return private, public


def _update_user_path(change) -> bool:
    """Apply change to the user's own PATH value, keeping its registry type."""
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, USER_ENVIRONMENT, 0,
                            winreg.KEY_QUERY_VALUE | winreg.KEY_SET_VALUE) as key:
        try:
            old, kind = winreg.QueryValueEx(key, 'Path')
        except FileNotFoundError:
            old, kind = '', winreg.REG_EXPAND_SZ
        new = change(old)
        if new == old:
            return False
        winreg.SetValueEx(key, 'Path', 0, kind, new)
    # Tell Explorer, so that new terminals start with the changed value.
    import ctypes
    ctypes.windll.user32.SendMessageTimeoutW(0xffff, 0x001A, 0, 'Environment', 2, 1000, None)
    return True


def register(base: Path) -> None:
    """Make `dev` available in new terminals of this Windows user."""
    private, public = publish(base)
    _update_user_path(lambda value: corrected(value, private, public, register=True))


def correct_existing(*, output=print) -> bool:
    """Replace the PATH entry of an older installer. Does nothing on a corrected machine."""
    if os.name != 'nt':
        return False
    from central_update import home
    base = home()
    owner = base/'bootstrap/.gaston-owner'
    try:
        if (owner.is_symlink() or not owner.is_file() or owner.read_text(encoding='utf-8').strip() != OWNER
                or not (base/'bootstrap/Scripts/dev.exe').is_file()):
            return False
        private, public = publish(base)
        # The agents that this command starts must not inherit the old entry.
        os.environ['PATH'] = corrected(os.environ.get('PATH', ''), private, public)
        changed = _update_user_path(lambda value: corrected(value, private, public))
    except OSError as exc:
        output('Gaston could not take its private Python off your PATH: ' + str(exc))
        return False
    if changed:
        output('Your PATH now offers only dev from Gaston, no longer its private python and pip. '
               'Open a new terminal to use the change.')
    return changed
