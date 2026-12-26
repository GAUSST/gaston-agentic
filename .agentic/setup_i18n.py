"""Small built-in English/French dictionary for the Gaston Agentic setup UI.

This is display text only; program state/status codes remain language-neutral.
"""
from __future__ import annotations
from contextvars import ContextVar

CURRENT_LANGUAGE: ContextVar[str] = ContextVar('gaston_language', default='en')

FRENCH = {
    'Git installed': 'Git installé',
    'Python >= 3.10': 'Python >= 3.10',
    'Java >= 17': 'Java >= 17',
    'Flutter SDK': 'SDK Flutter',
    'Maestro CLI': 'CLI Maestro',
    'Linux isolation requires util-linux unshare/setpriv and iproute2': 'Il manque les paquets util-linux et iproute2.',
    'This Linux system refuses private user namespaces: ': 'Ce système Linux refuse les espaces de noms privés : ',
    'Linux isolation could not start: ': 'L’isolation Linux n’a pas démarré : ',
    'The database test did not run.': 'La base de données n’a pas été testée.',
}


def translate(message: str, language: str | None = None) -> str:
    lang = language or CURRENT_LANGUAGE.get()
    if lang != 'fr':
        return message
    if message in FRENCH:
        return FRENCH[message]
    for prefix, translation in FRENCH.items():
        if prefix.endswith(' ') and message.startswith(prefix):
            return translation + message[len(prefix):]
    if message.endswith(' CLI'):
        return f'CLI {message[:-4]}'
    if message.endswith(' authentication'):
        return f'Authentification {message[:-15]}'
    if message.endswith(' Maestro MCP'):
        return f'MCP Maestro pour {message[:-12]}'
    if message.endswith(' project'):
        return f'Projet {message[:-8]}'
    return message
