"""The Linux setting that refuses the private space offline checks run in.

Ubuntu 24.04 and later stop ordinary programs from using unprivileged user
namespaces, because attackers have used them to exploit kernel bugs. Turning
that protection off affects every program on the machine, so it is always the
developer's decision: `dev init`, or the first `dev` after an update, explains it
and changes it only after a yes.

Detection reads the setting itself, never the distribution name or version.
"""
from __future__ import annotations

import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys

import terminal_ui as ui

SETTING = 'kernel.apparmor_restrict_unprivileged_userns'
SETTING_FILE = Path('/proc/sys')/SETTING.replace('.', '/')
CONFIG_FILE = Path('/etc/sysctl.d/60-gaston-userns.conf')
CONFIG_LINE = SETTING + ' = 0'
GUIDE = 'https://github.com/GAUSST/gaston-agentic/blob/main/docs/GUIDE.md#allow-the-checks-on-ubuntu-2404'

ALLOW_COMMANDS = (f"echo '{CONFIG_LINE}' | sudo tee {CONFIG_FILE}", f'sudo sysctl -p {CONFIG_FILE}')
RESTORE_COMMANDS = (f'sudo rm {CONFIG_FILE}', f'sudo sysctl -w {SETTING}=1')


def restricted() -> bool:
    """Whether the setting currently refuses this account's private namespaces."""
    if sys.platform != 'linux' or os.geteuid() == 0:
        return False  # The setting does not restrict an administrator.
    try:
        return SETTING_FILE.read_text(encoding='ascii').strip() not in ('', '0')
    except OSError:
        return False  # Kernels without this setting do not apply it.


def blocked_hint() -> str:
    """Name the setting and the fix wherever a check reports it cannot run."""
    return (f'Cause: {SETTING} is on, the default since Ubuntu 24.04. An administrator can turn it off, '
            'which removes a protection for every program on the machine. Only the developer decides this: '
            f'run `dev init` in a terminal, which explains the tradeoff and asks first, or see {GUIDE}')


def offer(*, interactive: bool, ask, probe, lang: str = 'en') -> str:
    """Explain the restriction and change it only after an explicit yes.

    probe() returns why isolation is unavailable, or None when it works. A
    change that does not make the checks work is undone, so the machine never
    loses a protection for nothing.
    """
    if not interactive or not sys.stdin.isatty():
        return 'not_attempted'
    french = lang == 'fr'
    ui.note('Ce système empêche les programmes ordinaires de créer l’espace privé, sans accès Internet, dans lequel '
            'Gaston exécute les vérifications backend, API et navigateur. C’est le réglage par défaut depuis '
            f'Ubuntu 24.04 ({SETTING}). Le reste de Gaston fonctionne sans changement.' if french else
            'This system stops ordinary programs from creating the private space, without Internet access, that '
            'Gaston runs backend, API and browser checks in. It is the default since Ubuntu 24.04 '
            f'({SETTING}). Everything else in Gaston works without a change.', indent=6)
    ui.note('Compromis : la désactivation s’applique à tous les programmes de cette machine, pas seulement à Gaston, '
            'et retire une protection contre les attaques du noyau. Raisonnable sur votre propre machine de '
            'développement, déconseillé sur un serveur partagé ou de production.' if french else
            'Tradeoff: turning it off applies to every program on this machine, not only Gaston, and removes a '
            'protection against kernel attacks. Reasonable on your own development machine, not on a shared or '
            'production server.', indent=6, tone=None)
    ui.note('Guide : ' + GUIDE if french else 'Guide: ' + GUIDE, indent=6)
    _show('Pour la désactiver :' if french else 'To turn it off:', ALLOW_COMMANDS)
    _show('Pour rétablir la protection :' if french else 'To restore the protection:', RESTORE_COMMANDS)
    if not shutil.which('sudo'):
        ui.note('sudo est introuvable : un administrateur doit exécuter ces commandes.' if french else
                'sudo was not found, so an administrator has to run these commands.', indent=6)
        return 'manual'
    if not ask('Désactiver cette protection Ubuntu pour toute la machine maintenant ? (sudo peut demander votre mot de passe)'
               if french else
               'Turn off this Ubuntu protection for the whole machine now? (sudo may ask for your password)',
               default=False, interactive=True, lang=lang):
        return 'declined'
    if not _sudo('tee', str(CONFIG_FILE), input_text=CONFIG_LINE + '\n'):
        ui.note('Le réglage n’a pas été modifié.' if french else 'The setting was not changed.', indent=6)
        return 'failed'
    if _sudo('sysctl', '-p', str(CONFIG_FILE)) and probe() is None:
        ui.note('Les vérifications isolées fonctionnent maintenant.' if french else
                'Isolated checks work now.', indent=6)
        return 'applied'
    if _restore():
        ui.note('Les vérifications isolées ne fonctionnent toujours pas ; la protection a été rétablie.' if french else
                'Isolated checks still do not work, so the protection was restored.', indent=6)
    else:
        _show('La protection n’a pas pu être rétablie. Exécutez :' if french else
              'The protection could not be restored. Run:', RESTORE_COMMANDS)
    return 'failed'


def uninstall_notice() -> str | None:
    """Uninstalling one project must not change a machine-wide setting silently."""
    if not CONFIG_FILE.exists():
        return None
    return (f'{CONFIG_FILE} still turns off an Ubuntu protection for this machine. When no project here uses '
            'Gaston any more, restore it with: ' + ' && '.join(RESTORE_COMMANDS))


def _show(title: str, commands) -> None:
    ui.note(title, indent=6)
    for command in commands:
        print('        ' + command)  # Never wrapped, so it can be copied.


def _sudo(*argv, input_text=None) -> bool:
    # sudo reads the password from the terminal, never from this process.
    print('      + ' + shlex.join(('sudo', *argv)))
    try:
        return subprocess.run(['sudo', *argv], input=input_text, text=True,
                              stdout=subprocess.DEVNULL, check=False).returncode == 0
    except OSError as exc:
        print(f'      {exc}')
        return False


def _restore() -> bool:
    removed = _sudo('rm', '-f', str(CONFIG_FILE))
    return _sudo('sysctl', '-w', SETTING + '=1') and removed
