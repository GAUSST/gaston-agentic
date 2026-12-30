"""Isolated checks on Linux systems that restrict private spaces.

Ubuntu 24.04 and later stop ordinary programs from getting administrator powers
inside an unprivileged user namespace, because attackers have used them to
exploit kernel bugs. Gaston leaves that protection on. bubblewrap builds the
private space instead of Gaston, and an AppArmor permission lets it do so:

- Recent Ubuntu versions ship that permission for bubblewrap itself.
- Elsewhere Gaston adds its own, which applies to one small launcher.

Either way the checks run inside without any of those powers. Gaston v2.8.0 and
v2.9.0 offered to turn the protection off for the whole machine; offer() also
turns it back on there.

Detection reads the setting itself, never the distribution name or version.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import time

import terminal_ui as ui

SETTING = 'kernel.apparmor_restrict_unprivileged_userns'
SETTING_FILE = Path('/proc/sys')/SETTING.replace('.', '/')
# Written by v2.8.0 and v2.9.0 to turn the protection off.
OLD_CONFIG_FILE = Path('/etc/sysctl.d/60-gaston-userns.conf')
GUIDE = 'https://github.com/GAUSST/gaston-agentic/blob/main/docs/GUIDE.md#allow-the-checks-on-ubuntu-2404'

BUBBLEWRAP = Path('/usr/bin/bwrap')
SYSTEM_PROFILE = Path('/etc/apparmor.d/bwrap-userns-restrict')
PROFILE_FILE = Path('/etc/apparmor.d/gaston-isolation')
LAUNCHER = Path('/usr/local/libexec/gaston-isolation')

# Both files belong to root: whoever can edit them decides what is allowed.
LAUNCHER_TEXT = '''#!/bin/sh
# Started by Gaston. /etc/apparmor.d/gaston-isolation applies to this path only.
exec /usr/bin/bwrap "$@"
'''
PROFILE_TEXT = '''# Lets Gaston run isolated checks while Ubuntu's protection stays on.
#
# Ubuntu stops programs from getting administrator powers inside a private
# space of their own (kernel.apparmor_restrict_unprivileged_userns). Only
# bubblewrap, started by the launcher below, gets them here, to build the space.
# Everything it starts, the checks included, has none and cannot get any.

abi <abi/4.0>,

include <tunables/global>

profile gaston-isolation /usr/local/libexec/gaston-isolation flags=(attach_disconnected) {
  # The launcher itself may only start bubblewrap. The uppercase C removes
  # LD_PRELOAD and similar, so a caller cannot load code into bubblewrap.
  file rwkm /{**,},
  unix,
  signal,
  /usr/bin/bwrap Cx -> bwrap,

  profile bwrap flags=(attach_disconnected) {
    capability,
    userns,
    mount,
    umount,
    pivot_root,

    # bubblewrap sets no_new_privs, so the checks run under both profiles.
    # This one must therefore also allow what the checks do.
    file rwlkm /{**,},
    network,
    unix,
    signal,
    mqueue,
    io_uring,
    dbus,
    # bubblewrap looks up its own processes. The checks may debug each other,
    # never bubblewrap itself.
    ptrace (read, readby) peer=gaston-isolation//bwrap,
    ptrace peer=gaston-isolation//bwrap//&gaston-isolation//checks,

    px /** -> gaston-isolation//bwrap//&gaston-isolation//checks,
  }

  profile checks flags=(attach_disconnected) {
    # Deliberately no capability, userns, mount, umount or pivot_root.
    file rwlkm /{**,},
    network,
    unix,
    signal,
    mqueue,
    io_uring,
    dbus,
    ptrace peer=gaston-isolation//bwrap//&gaston-isolation//checks,

    pix /** -> &gaston-isolation//checks,
  }
}
'''

INSTALL_BUBBLEWRAP = (('apt-get', 'update'), ('apt-get', 'install', '--no-remove', '-y', 'bubblewrap'))
REMOVE_PERMISSION = (('apparmor_parser', '-R', str(PROFILE_FILE)), ('rm', '-f', str(PROFILE_FILE), str(LAUNCHER)))


def _setting() -> str:
    if sys.platform != 'linux' or os.geteuid() == 0:
        return ''  # The setting does not restrict an administrator.
    try:
        return SETTING_FILE.read_text(encoding='ascii').strip()
    except OSError:
        return ''  # Kernels without this setting do not apply it.


def restricted() -> bool:
    """Whether the setting currently refuses this account's private namespaces."""
    return _setting() not in ('', '0')


def turned_off_by_gaston() -> bool:
    """Whether an earlier Gaston release turned the protection off for the machine."""
    return _setting() == '0' and OLD_CONFIG_FILE.exists()


def builder() -> str | None:
    """The program allowed to build the private space while the protection is on."""
    if not BUBBLEWRAP.exists():
        return None
    return str(LAUNCHER if LAUNCHER.exists() and PROFILE_FILE.exists() else BUBBLEWRAP)


def needs_permission(probe) -> bool:
    """probe() returns why isolation is unavailable, or None when it works."""
    return turned_off_by_gaston() or (restricted() and probe() is not None)


def blocked_hint() -> str:
    """Name the cause and the fix wherever a check reports it cannot run."""
    return (f'Cause: {SETTING} is on, the default since Ubuntu 24.04, and Gaston has no permission yet to create '
            'its private space. The developer can add one for Gaston only, which keeps the protection on: '
            f'run `dev init` in a terminal, or see {GUIDE}')


def offer(*, interactive: bool, ask, probe, lang: str = 'en') -> str:
    """Explain the permission and add it only after a yes.

    probe() returns why isolation is unavailable, or None when it works. A
    permission that does not make the checks work is removed again.
    """
    if not interactive or not sys.stdin.isatty():
        return 'not_attempted'
    french = lang == 'fr'
    restore = turned_off_by_gaston()
    package = not BUBBLEWRAP.exists()
    # Ubuntu's own permission is enough, unless bubblewrap is there and still refused.
    permission = not SYSTEM_PROFILE.exists() or not (package or restore)
    if restore:
        ui.note('Une version précédente de Gaston a désactivé une protection d’Ubuntu pour toute cette machine, avec '
                f'votre accord ({SETTING}). Ce n’est plus nécessaire : Gaston peut la réactiver et garder ses '
                'vérifications isolées.' if french else
                'An earlier Gaston version turned off an Ubuntu protection for this whole machine, with your '
                f'agreement ({SETTING}). That is no longer needed: Gaston can turn it back on and keep its '
                'isolated checks.', indent=6)
    else:
        ui.note('Ubuntu empêche les programmes de créer l’espace privé, sans accès Internet, dans lequel Gaston '
                'exécute les vérifications backend, API et navigateur. Gaston peut ajouter une autorisation pour '
                'lui seul. La protection d’Ubuntu reste active.' if french else
                'Ubuntu stops programs from creating the private space, without Internet access, that Gaston runs '
                'backend, API and browser checks in. Gaston can add a permission for itself only. Ubuntu’s '
                'protection stays on.', indent=6)
    changes = []
    if package:
        changes.append('Installer bubblewrap, un paquet standard d’Ubuntu' if french else
                       'Install bubblewrap, a standard Ubuntu package')
    if permission:
        changes.append((f'Créer {PROFILE_FILE} et {LAUNCHER}') if french else f'Create {PROFILE_FILE} and {LAUNCHER}')
    if restore:
        changes.append(f'Supprimer {OLD_CONFIG_FILE} et réactiver la protection' if french else
                       f'Remove {OLD_CONFIG_FILE} and turn the protection back on')
    for change in changes:
        ui.note('- ' + change, indent=6)
    ui.note(('Contenu exact et annulation : ' if french else 'Exact contents and how to undo it: ') + GUIDE, indent=6)
    if not shutil.which('sudo'):
        ui.note('sudo est introuvable : un administrateur doit suivre ce guide.' if french else
                'sudo was not found, so an administrator has to follow that guide.', indent=6)
        return 'manual'
    if not ask('Le faire maintenant ? (sudo peut demander votre mot de passe)' if french else
               'Do this now? (sudo may ask for your password)', default=True, interactive=True, lang=lang):
        return 'declined'
    if _apply(package, permission, restore, probe):
        ui.note('Les vérifications isolées fonctionnent, et la protection d’Ubuntu est active.' if french else
                'Isolated checks work, and Ubuntu’s protection is on.', indent=6)
        return 'applied'
    ui.note('Cela n’a pas fonctionné. L’autorisation a été retirée et le réglage d’Ubuntu n’a pas changé.' if french else
            'That did not work. The permission was removed and the Ubuntu setting is as it was.', indent=6)
    return 'failed'


def _apply(package: bool, permission: bool, restore: bool, probe) -> bool:
    if package and not all(_sudo(*command) for command in INSTALL_BUBBLEWRAP):
        return False
    if permission and not (_write(LAUNCHER, LAUNCHER_TEXT, '755') and _write(PROFILE_FILE, PROFILE_TEXT, '644')
                           and _sudo('apparmor_parser', '-r', str(PROFILE_FILE))):
        _remove_permission()
        return False
    # Prove the checks work with the protection on before the old file goes.
    if restore and not _sudo('sysctl', '-w', SETTING + '=1'):
        works = False
    else:
        works = probe() is None
    if works:
        return not restore or _sudo('rm', '-f', str(OLD_CONFIG_FILE))
    if restore:
        _sudo('sysctl', '-w', SETTING + '=0')
    if permission:
        _remove_permission()
    return False


def _remove_permission() -> None:
    if PROFILE_FILE.exists() or LAUNCHER.exists():
        for command in REMOVE_PERMISSION:
            _sudo(*command)


def uninstall_notice() -> str | None:
    """Uninstalling one project must not change the machine silently."""
    notices = []
    if OLD_CONFIG_FILE.exists():
        notices.append(f'{OLD_CONFIG_FILE} still turns off an Ubuntu protection for this machine. When no project here '
                       f'uses Gaston any more, restore it with: sudo rm {OLD_CONFIG_FILE} && sudo sysctl -w {SETTING}=1')
    if PROFILE_FILE.exists() or LAUNCHER.exists():
        notices.append('Gaston’s permission for isolated checks is still installed on this machine. When no project here '
                       'uses Gaston any more, remove it with: '
                       + '; '.join(shlex.join(('sudo', *command)) for command in REMOVE_PERMISSION))
    return '\n'.join(notices) or None


def _uses_gaston(folder: Path) -> bool:
    # A checkout of Gaston's own source has a launcher too, but no configuration.
    return (folder/'.gaston/project.json').is_file() or (
        (folder/'.agentic/launcher.py').is_file() and (folder/'.agentic/config.json').is_file())


def _folders_of_assistants():
    """Folders that Claude Code and Codex were used in, wherever they are."""
    home = Path.home()
    configured = os.environ.get('CLAUDE_CONFIG_DIR')
    try:
        projects = json.loads(((Path(configured) if configured else home)/'.claude.json').read_text(encoding='utf-8')).get('projects')
        yield from projects if isinstance(projects, dict) else ()
    except (OSError, ValueError, AttributeError):
        pass
    try:
        text = (Path(os.environ.get('CODEX_HOME') or home/'.codex')/'config.toml').read_text(encoding='utf-8')
        yield from (json.loads(name) for name in re.findall(r'^\[projects\.("(?:[^"\\]|\\.)*")\]', text, re.M))
    except (OSError, ValueError):
        pass


# Packages, caches, build output and Gaston's own state hold thousands of folders and no
# projects of their own. Other hidden folders are searched: worktrees often live in one.
SKIPPED_FOLDERS = frozenset({'node_modules', 'vendor', 'venv', 'site-packages', '__pycache__', 'build', 'dist', 'target', 'Pods',
                             '.git', '.gaston', '.agentic', '.venv', '.tox', '.cache', '.npm', '.pnpm-store', '.nvm', '.gradle', '.m2',
                             '.cargo', '.rustup', '.pub-cache', '.android', '.Trash'})


def other_projects(root: Path, *, seconds: float = 5) -> tuple[list[Path], bool]:
    """Other projects of this account that use Gaston, and whether every place was looked at.

    There is no list of projects. The assistants' own lists cover other disks;
    the home folder covers projects they have forgotten. One is enough to know.
    """
    root = Path(root).resolve()
    for name in _folders_of_assistants():
        try:
            folder = Path(name).resolve()
            if folder != root and _uses_gaston(folder):
                return [folder], True
        except (OSError, TypeError, ValueError):
            continue
    end, waiting, complete = time.monotonic() + seconds, [Path.home()], True
    while waiting:
        if time.monotonic() > end:
            return [], False
        folders, waiting = waiting, []
        for folder in folders:
            if time.monotonic() > end:
                return [], False
            try:
                if folder.resolve() != root and _uses_gaston(folder):
                    return [folder], True
                with os.scandir(folder) as entries:
                    waiting.extend(Path(entry.path) for entry in entries
                                   if entry.name not in SKIPPED_FOLDERS and entry.is_dir(follow_symlinks=False))
            except OSError:
                complete = False
    return [], complete


def clean_up(root: Path, *, interactive: bool, ask, output=print) -> str:
    """After an uninstall: undo Gaston's changes to this machine when no project needs them.

    Every project shares them, so another project keeps them. sudo runs only
    after a yes. Without a terminal or sudo the commands are printed instead.
    """
    notice = uninstall_notice()
    if not notice:
        return 'nothing'
    others, complete = other_projects(root)
    if others:
        output(f'What Gaston set up on this machine for isolated checks stays: {others[0]} still uses Gaston. '
               'Uninstalling the last project offers to remove it.')
        return 'kept'
    if not interactive or not sys.stdin.isatty() or not shutil.which('sudo'):
        output(notice)
        return 'manual'
    restore = OLD_CONFIG_FILE.exists()
    output('')
    output('No other project of your account uses Gaston.' if complete else
           'No other Gaston project was found, but not every folder could be checked.')
    output('Gaston’s changes to this machine can go too:')
    if PROFILE_FILE.exists() or LAUNCHER.exists():
        output(f'  - its permission for isolated checks ({PROFILE_FILE} and {LAUNCHER})')
    if restore:
        output(f'  - {OLD_CONFIG_FILE}, which turns off an Ubuntu protection; the protection comes back on')
    if not ask('Remove them now? (sudo may ask for your password)', default=complete, interactive=True):
        output(notice)
        return 'declined'
    # One password check first, so a refused password is not asked for by every command.
    if _sudo('-v'):
        _remove_permission()
        if restore and _sudo('sysctl', '-w', SETTING + '=1'):
            _sudo('rm', '-f', str(OLD_CONFIG_FILE))
    remaining = uninstall_notice()
    output('That did not work. ' + remaining if remaining else 'Gaston’s changes to this machine are removed.')
    return 'failed' if remaining else 'removed'


def _write(path: Path, text: str, mode: str) -> bool:
    # The contents come from memory, so no other program can swap a source file.
    return _sudo('install', '-D', '-o', 'root', '-g', 'root', '-m', mode, '/dev/stdin', str(path), input_text=text)


def _sudo(*argv, input_text=None) -> bool:
    # sudo reads the password from the terminal, never from this process.
    print('      + ' + shlex.join(('sudo', *argv)))
    try:
        return subprocess.run(['sudo', *argv], input=input_text, text=True,
                              stdout=subprocess.DEVNULL, check=False).returncode == 0
    except OSError as exc:
        print(f'      {exc}')
        return False
