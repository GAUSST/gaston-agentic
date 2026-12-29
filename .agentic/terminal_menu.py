"""Choose with the arrow keys and Enter, wherever Gaston offers a fixed set of answers.

Every caller keeps its typed question for input that is not a real terminal, such
as a pipe, and for terminals that cannot move the cursor. available() decides.
Digits and first letters only move the marker: Enter always confirms. Someone
who still types "2" and Enter gets what they always got, and a fast second key
never answers the next question.
"""
from __future__ import annotations
import os
import re
import shutil
import sys
import textwrap
import unicodedata
from contextlib import contextmanager

import terminal_ui as ui
from setup_i18n import CURRENT_LANGUAGE

ANSI = re.compile(r'\x1b\[[0-9;]*m')
MOVES = {'A': 'up', 'B': 'down', 'H': 'home', 'F': 'end'}
TILDES = {'1': 'home', '7': 'home', '4': 'end', '8': 'end'}
WINDOWS_KEYS = {'H': 'up', 'P': 'down', 'G': 'home', 'O': 'end'}
MIN_LINES, MIN_COLUMNS = 10, 30


def read_key(read, *, windows=False) -> str:
    """One key press as a name ('up', 'enter', ...) or as its character.

    read(timeout) returns one character, or None when none arrived in time.
    """
    char = read(None)
    if windows and char in ('\x00', '\xe0'):
        return WINDOWS_KEYS.get(read(None), '')
    if char == '\x03':
        raise KeyboardInterrupt
    if char in ('', '\x04'):
        raise EOFError
    if char in ('\r', '\n'):
        return 'enter'
    if char != '\x1b':
        return {'\t': 'down', '\x0e': 'down', '\x10': 'up'}.get(char, char)
    # An arrow key sends Escape and more at once. Escape alone sends nothing else.
    follow = read(.1)
    if follow is None:
        return 'escape'
    if follow not in ('[', 'O'):
        return ''
    digits = ''
    while (part := read(.1)) is not None:
        if '@' <= part <= '~':
            return TILDES.get(digits, '') if part == '~' else MOVES.get(part, '')
        digits += part
    return ''


@contextmanager
def _posix_keys(fd):
    import select
    import termios
    saved = termios.tcgetattr(fd)
    mode = termios.tcgetattr(fd)
    mode[3] &= ~(termios.ICANON | termios.ECHO | termios.ISIG | termios.IEXTEN)
    mode[6][termios.VMIN], mode[6][termios.VTIME] = 1, 0

    def read(timeout):
        if timeout is not None and not select.select([fd], [], [], timeout)[0]:
            return None
        # One byte at a time: what is typed ahead belongs to the next question.
        return os.read(fd, 1).decode('latin-1')
    termios.tcsetattr(fd, termios.TCSADRAIN, mode)
    try:
        yield lambda: read_key(read)
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, saved)


@contextmanager
def _windows_keys(fd):
    import msvcrt
    import time

    def read(timeout):
        end = None if timeout is None else time.monotonic() + timeout
        while end is not None and not msvcrt.kbhit():
            if time.monotonic() >= end:
                return None
            time.sleep(.01)
        return msvcrt.getwch()
    yield lambda: read_key(read, windows=True)


@contextmanager
def _windows_cursor_codes():
    """Let the classic Windows console move the cursor. Yield whether it can."""
    import ctypes
    from ctypes import wintypes
    import msvcrt
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetConsoleMode.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.SetConsoleMode.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    keyboard, screen = (wintypes.HANDLE(msvcrt.get_osfhandle(stream.fileno())) for stream in (sys.stdin, sys.stdout))
    mode = wintypes.DWORD()
    # A pipe, as in Git Bash's own window, has no console mode and no readable keys.
    if not (kernel.GetConsoleMode(keyboard, ctypes.byref(mode)) and kernel.GetConsoleMode(screen, ctypes.byref(mode))):
        yield False
        return
    processing = 0x0004  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    if mode.value & processing:
        yield True
        return
    if not kernel.SetConsoleMode(screen, mode.value | processing):
        yield False
        return
    try:
        yield True
    finally:
        sys.stdout.flush()
        kernel.SetConsoleMode(screen, mode.value)


@contextmanager
def _cursor_codes():
    if os.name == 'nt':
        with _windows_cursor_codes() as able:
            yield able
    else:
        yield True


def available() -> bool:
    """Whether this terminal can show a menu and report arrow keys."""
    if os.environ.get('TERM') == 'dumb':
        return False
    try:
        if not (os.isatty(sys.stdin.fileno()) and os.isatty(sys.stdout.fileno())):
            return False
        size = shutil.get_terminal_size(fallback=(90, 24))
        if size.lines < MIN_LINES or size.columns < MIN_COLUMNS:
            return False
        with _cursor_codes() as able:
            return able
    except (AttributeError, ImportError, OSError, ValueError):
        return False


def _cells(text: str) -> int:
    """Columns the text takes on screen; Chinese and similar letters take two."""
    return sum(0 if unicodedata.combining(char) else 2 if unicodedata.east_asian_width(char) in 'WF' else 1
               for char in ANSI.sub('', text))


class _Screen:
    """The part of the terminal that a menu redraws."""

    def __init__(self):
        self.shown: list[int] = []

    def _erase(self) -> str:
        columns = max(1, shutil.get_terminal_size(fallback=(90, 24)).columns)
        # A window made narrower since the last drawing has wrapped our lines.
        rows = sum(max(1, -(-cells // columns)) for cells in self.shown)
        return (f'\x1b[{rows}A' if rows else '') + '\r\x1b[J'

    def draw(self, lines) -> None:
        sys.stdout.write(self._erase() + ''.join(line + '\n' for line in lines))
        sys.stdout.flush()
        self.shown = [_cells(line) for line in lines]


def _mark(selected: bool) -> str:
    return ('❯' if ui._encodable('❯') else '>') if selected else ' '


def _row(selected, number, box, label, detail, label_width, indent, columns) -> list[str]:
    """One option, wrapped under its own text when the window is narrow."""
    lead = f'{" " * indent}{_mark(selected)} {number}{box}'
    text = f'{label:<{label_width}}  {detail}' if detail else label
    if _cells(lead + text) < columns:
        lines = [lead + text]
    else:
        plain = ANSI.sub('', f'{label}  {detail}' if detail else label)
        wrapped = textwrap.wrap(plain, max(10, columns - len(lead) - 1)) or ['']
        lines = [lead + wrapped[0], *(' ' * len(lead) + line for line in wrapped[1:])]
    return [ui.paint(ANSI.sub('', line), 'blue') for line in lines] if selected else lines


def _frame(options, cursor, hint, indent, chosen=None, numbers=True) -> list[str]:
    size = shutil.get_terminal_size(fallback=(90, 24))
    width = min(34, max(_cells(label) for _, label, *_ in options))
    blocks = []
    for index, (value, label, *detail) in enumerate(options):
        box = '' if chosen is None else '[x] ' if value in chosen else '[ ] '
        blocks.append(_row(index == cursor, f'{index + 1}. ' if numbers and index < 9 else '   ' if numbers else '', box, label,
                           detail[0] if detail else '', width, indent, size.columns))
    # A list taller than the window shows the part around the marker.
    footer = ['', *(ui.paint(line, 'muted') for line in textwrap.wrap(
        hint, max(20, size.columns - indent - 3), initial_indent=' ' * (indent + 2), subsequent_indent=' ' * (indent + 2)))]
    room = size.lines - len(footer) - 1
    first = last = cursor
    used = len(blocks[cursor])
    while True:
        if last + 1 < len(blocks) and used + len(blocks[last + 1]) <= room:
            last += 1
            used += len(blocks[last])
        elif first and used + len(blocks[first - 1]) <= room:
            first -= 1
            used += len(blocks[first])
        else:
            break
    return [line for block in blocks[first:last + 1] for line in block][:room] + footer


def _moved(key, cursor, count):
    if key in ('up', 'k'):
        return (cursor - 1) % count
    if key in ('down', 'j'):
        return (cursor + 1) % count
    return {'home': 0, 'end': count - 1}.get(key, cursor)


def _run(options, cursor, hint, indent, press, chosen=None, numbers=True):
    """Draw, read keys and redraw until press() returns a result as (value,)."""
    screen = _Screen()
    keys = _windows_keys if os.name == 'nt' else _posix_keys
    sys.stdout.flush()
    with _cursor_codes(), keys(sys.stdin.fileno()) as key:
        sys.stdout.write('\x1b[?25l')
        try:
            while True:
                screen.draw(_frame(options, cursor, hint, indent, chosen, numbers))
                cursor, result = press(key(), cursor)
                if result:
                    return result[0]
        finally:
            screen.draw([])
            sys.stdout.write('\x1b[?25h')
            sys.stdout.flush()


def _answer(text: str, indent: int) -> None:
    """Leave one line of a finished menu, so the conversation stays readable."""
    print(f'{" " * indent}{_mark(True)} {text}', flush=True)


def _say(english: str, french: str) -> str:
    return french if CURRENT_LANGUAGE.get() == 'fr' else english


def select(options, *, default=None, letters=None, escape=None, indent=2, numbers=True):
    """Return the value of one option. Options are (value, label[, detail]).

    letters maps a key to the value it moves to. Without numbers a digit only
    counts if letters names it. With escape, the Escape key
    returns that value at once; without it, Escape does nothing.
    """
    options = list(options)
    values = [option[0] for option in options]
    letters = {key: values.index(value) for key, value in (letters or {}).items()}
    hint = _say('Up and down to move, Enter to choose', 'Haut et bas pour naviguer, Entrée pour choisir')
    if escape is not None:
        hint += _say(', Esc to go back', ', Échap pour revenir')

    def press(key, cursor):
        if key == 'enter':
            return cursor, (values[cursor],)
        if key == 'escape' and escape is not None:
            return cursor, (escape,)
        if key.lower() in letters:
            return letters[key.lower()], None
        if numbers and len(key) == 1 and key in '123456789' and int(key) <= len(values):
            return int(key) - 1, None
        return _moved(key, cursor, len(values)), None

    value = _run(options, values.index(default) if default in values else 0, hint, indent, press, numbers=numbers)
    if value in values:
        _answer(options[values.index(value)][1], indent)
    return value


def toggle(options, chosen, *, indent=2) -> set:
    """Switch several options on and off. Return the values that are on."""
    options = list(options)
    values = [option[0] for option in options]
    now = set(chosen)
    hint = _say('Up and down to move, Space to switch, Enter when done',
                'Haut et bas pour naviguer, Espace pour basculer, Entrée pour terminer')

    def press(key, cursor):
        if key == 'enter':
            return cursor, (now,)
        if key == 'escape':
            return cursor, (set(chosen),)
        if len(key) == 1 and key in '123456789' and int(key) <= len(values):
            cursor = int(key) - 1
            key = ' '
        if key == ' ':
            now.symmetric_difference_update({values[cursor]})
        return _moved(key, cursor, len(values)), None

    result = _run(options, 0, hint, indent, press, now)
    _answer(', '.join(option[1] for option in options if option[0] in result) or _say('none', 'aucun'), indent)
    return result


def confirm(question: str, default: bool, *, lang=None, indent=4) -> bool:
    """A yes or no question. Escape means no."""
    language = CURRENT_LANGUAGE.set(lang or CURRENT_LANGUAGE.get())
    try:
        ui.note(question, indent=indent, tone='blue')
        return select([(True, _say('Yes', 'Oui')), (False, _say('No', 'Non'))], default=default,
                      letters={'y': True, 'o': True, 'n': False}, escape=False, indent=indent)
    finally:
        CURRENT_LANGUAGE.reset(language)
