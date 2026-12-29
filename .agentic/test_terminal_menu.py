"""Menus in a real terminal: a pseudo-terminal on Linux and macOS, a console window on Windows."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import model_menu
import setup_wizard
import terminal_menu as menu
import terminal_ui as ui
import uninstall

ENGINE = Path(__file__).resolve().parent
UP, DOWN, ENTER, ESCAPE = '\x1b[A', '\x1b[B', '\r', '\x1b'
OPTIONS = "[('a','First'),('b','Second','with a detail'),('c','Third')]"


def keys(text, *, windows=False):
    """Decode a whole string of key presses."""
    pending = list(text)

    def read(timeout):
        return pending.pop(0) if pending else None if timeout is not None else ''
    found = []
    while pending:
        found.append(menu.read_key(read, windows=windows))
    return found


class KeyTests(unittest.TestCase):
    def test_arrow_keys_of_both_terminal_modes(self):
        self.assertEqual(keys('\x1b[A\x1b[B\x1bOA\x1bOB\x1b[1;2B'), ['up', 'down', 'up', 'down', 'down'])
        self.assertEqual(keys('\x1b[H\x1b[F\x1b[1~\x1b[4~\r\n'), ['home', 'end', 'home', 'end', 'enter', 'enter'])

    def test_escape_alone_is_not_the_start_of_an_arrow(self):
        self.assertEqual(keys(ESCAPE), ['escape'])

    def test_an_unknown_key_does_nothing(self):
        self.assertEqual(keys('\x1b[5~\x1b[C2'), ['', '', '2'])

    def test_windows_reports_arrows_in_two_parts(self):
        self.assertEqual(keys('\xe0H\xe0P\x00H\xe0Kq', windows=True), ['up', 'down', 'up', '', 'q'])
        self.assertEqual(keys('\xe0', windows=False), ['\xe0'])

    def test_control_c_stops_and_a_closed_terminal_is_no_answer(self):
        with self.assertRaises(KeyboardInterrupt):
            keys('\x03')
        with self.assertRaises(EOFError):
            menu.read_key(lambda timeout: '')


@unittest.skipIf(os.name == 'nt', 'pseudo-terminals are for Linux and macOS')
class TerminalTests(unittest.TestCase):
    def play(self, code, *presses, size=(30, 90), env=None):
        """Run code in a pseudo-terminal, press keys, and return (result, everything shown)."""
        import fcntl
        import pty
        import select
        import struct
        import termios
        lead, follow = pty.openpty()
        self.addCleanup(os.close, lead)
        fcntl.ioctl(follow, termios.TIOCSWINSZ, struct.pack('HHHH', *size, 0, 0))

        def settings():
            mode = termios.tcgetattr(follow)
            if sys.platform == 'darwin':
                # PENDIN is the kernel's own note that typed keys wait to be reread, not a setting.
                mode[3] &= ~0x20000000
            return mode
        before = settings()
        script = ('import json,sys,terminal_menu as menu,setup_wizard\n'
                  'try: result=' + code + '\n'
                  'except BaseException as exc: result=type(exc).__name__\n'
                  'print("RESULT",json.dumps(sorted(result) if isinstance(result,set) else result),flush=True)\n')
        environment = {**os.environ, 'TERM': 'xterm', 'PYTHONIOENCODING': 'utf-8', 'PYTHONPATH': str(ENGINE), **(env or {})}
        for name in ('COLUMNS', 'LINES'):
            environment.pop(name, None)
        worker = subprocess.Popen([sys.executable, '-c', script], stdin=follow, stdout=follow, stderr=follow,
                                  cwd=ENGINE, env=environment, start_new_session=True)
        shown, waiting, end = '', list(presses), time.monotonic() + 60
        try:
            while 'RESULT' not in shown or not shown.rstrip(' ').endswith('\n'):
                self.assertLess(time.monotonic(), end, shown)
                if select.select([lead], [], [], .25)[0]:
                    shown += os.read(lead, 65536).decode('utf-8', 'replace')
                elif waiting and shown:
                    os.write(lead, waiting.pop(0).encode())
            worker.wait(timeout=20)
        finally:
            if worker.poll() is None:
                worker.kill()
                worker.wait()
            after = settings()
            os.close(follow)
        self.assertEqual(before, after, 'the terminal keeps its own settings')
        self.assertEqual(shown.count('\x1b[?25l'), shown.count('\x1b[?25h'), 'the cursor is visible again')
        return json.loads(shown.rsplit('RESULT', 1)[1].strip()), shown

    def test_arrows_move_and_enter_chooses(self):
        self.assertEqual(self.play(f'menu.select({OPTIONS})', DOWN, DOWN, UP, ENTER)[0], 'b')
        self.assertEqual(self.play(f'menu.select({OPTIONS})', UP, ENTER)[0], 'c')
        self.assertEqual(self.play(f'menu.select({OPTIONS},default="b")', ENTER)[0], 'b')

    def test_a_number_only_moves_so_enter_never_reaches_the_next_question(self):
        code = f'[menu.select({OPTIONS}), menu.select({OPTIONS},default="b")]'
        self.assertEqual(self.play(code, '3\r', ENTER)[0], ['c', 'b'])

    def test_keys_typed_ahead_answer_the_questions_in_order(self):
        code = f'[menu.select({OPTIONS}), menu.select({OPTIONS}), input()]'
        self.assertEqual(self.play(code, DOWN + ENTER + UP + ENTER + 'typed\n')[0], ['b', 'c', 'typed'])

    def test_escape_goes_back_only_where_that_is_possible(self):
        self.assertEqual(self.play(f'menu.select({OPTIONS},escape="back")', DOWN, ESCAPE)[0], 'back')
        self.assertEqual(self.play(f'menu.select({OPTIONS})', DOWN, ESCAPE, ENTER)[0], 'b')

    def test_control_c_restores_the_terminal(self):
        self.assertEqual(self.play(f'menu.select({OPTIONS})', DOWN, '\x03')[0], 'KeyboardInterrupt')

    def test_space_switches_and_escape_forgets(self):
        self.assertEqual(self.play(f'menu.toggle({OPTIONS},{{"a"}})', ' ', DOWN, ' ', ENTER)[0], ['b'])
        self.assertEqual(self.play(f'menu.toggle({OPTIONS},{{"a"}})', ' ', ESCAPE)[0], ['a'])

    def test_yes_and_no(self):
        ask = 'setup_wizard.yesno("Install it?",default={},lang="{}")'
        answer, shown = self.play(ask.format(True, 'en'), DOWN, ENTER)
        self.assertIs(answer, False)
        self.assertIn('Install it?', shown)
        self.assertIs(self.play(ask.format(False, 'en'), 'yes\r')[0], True)
        self.assertIs(self.play(ask.format(True, 'en'), ESCAPE)[0], False)
        answer, shown = self.play(ask.format(True, 'fr'), ENTER)
        self.assertIs(answer, True)
        self.assertIn('Oui', shown)
        self.assertIn('Entrée pour choisir', shown)

    def test_a_long_list_in_a_small_window_follows_the_marker(self):
        answer, shown = self.play('menu.select([(n,"Option %d"%n) for n in range(30)])', *[DOWN] * 3, UP, UP, UP, UP, ENTER, size=(12, 40))
        self.assertEqual(answer, 29)
        frames = shown.split('\x1b[J')
        self.assertLessEqual(max(frame.count('\n') for frame in frames[:-2]), 11)

    def test_a_terminal_without_cursor_codes_keeps_typed_answers(self):
        self.assertIs(self.play('setup_wizard.yesno("Install it?",default=True)', 'no\n', env={'TERM': 'dumb'})[0], False)
        self.assertIs(self.play('setup_wizard.yesno("Install it?",default=True)', 'no\n', size=(5, 90))[0], False)


CONSOLE = r'''
import ctypes,json,sys,traceback
from ctypes import wintypes
sys.path.insert(0,sys.argv[1])
class Key(ctypes.Structure):
    _fields_=[('down',wintypes.BOOL),('repeat',wintypes.WORD),('key',wintypes.WORD),('scan',wintypes.WORD),('char',wintypes.WCHAR),('state',wintypes.DWORD)]
class Record(ctypes.Structure):
    _fields_=[('type',wintypes.WORD),('event',Key)]
result={}
try:
    sys.stdin=open('CONIN$',encoding='utf-8');sys.stdout=open('CONOUT$','w',encoding='utf-8')
    import msvcrt
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.WriteConsoleInputW.argtypes=[wintypes.HANDLE,ctypes.POINTER(Record),wintypes.DWORD,ctypes.POINTER(wintypes.DWORD)]
    screen=wintypes.HANDLE(msvcrt.get_osfhandle(sys.stdout.fileno()))
    def mode():
        value=wintypes.DWORD();assert kernel.GetConsoleMode(screen,ctypes.byref(value));return value.value
    def press(*keys):
        with open('CONIN$','r+b',buffering=0) as console:
            for code,scan,char,state in keys:
                for down in (True,False):
                    record=Record(1,Key(down,1,code,scan,char,state));written=wintypes.DWORD()
                    if not kernel.WriteConsoleInputW(msvcrt.get_osfhandle(console.fileno()),ctypes.byref(record),1,ctypes.byref(written)):raise ctypes.WinError(ctypes.get_last_error())
    DOWN=(0x28,0x50,'\0',0x100);UP=(0x26,0x48,'\0',0x100);ENTER=(0x0D,0x1C,'\r',0);SPACE=(0x20,0x39,' ',0);ESC=(0x1B,1,'\x1b',0)
    import terminal_menu as menu
    options=[('a','First'),('b','Second'),('c','Third')]
    before=mode()
    result['available']=menu.available()
    press(DOWN,DOWN,UP,ENTER);result['select']=menu.select(options)
    press(UP,ENTER);result['wrapped']=menu.select(options)
    press(DOWN,SPACE,ENTER);result['toggle']=sorted(menu.toggle(options,{'a'}))
    press(ESC);result['escape']=menu.select(options,escape='back')
    press(DOWN,ENTER);result['confirm']=menu.confirm('Install it?',True)
    result['restored']=mode()==before
except BaseException:
    result['error']=traceback.format_exc()
open(sys.argv[2],'w').write(json.dumps(result))
'''


@unittest.skipUnless(os.name == 'nt', 'the Windows console')
class WindowsConsoleTests(unittest.TestCase):
    def test_keys_in_a_real_console_window(self):
        with tempfile.TemporaryDirectory() as folder:
            script, answer = Path(folder)/'console.py', Path(folder)/'answer.json'
            script.write_text(CONSOLE, encoding='utf-8')
            environment = {name: value for name, value in os.environ.items() if name not in ('TERM', 'COLUMNS', 'LINES')}
            subprocess.run([sys.executable, str(script), str(ENGINE), str(answer)], timeout=60, env=environment,
                           creationflags=subprocess.CREATE_NEW_CONSOLE)
            self.assertEqual(json.loads(answer.read_text()), {
                'available': True, 'select': 'b', 'wrapped': 'c', 'toggle': ['a', 'b'],
                'escape': 'back', 'confirm': False, 'restored': True})


class ScreenTests(unittest.TestCase):
    def test_a_narrower_window_erases_the_wrapped_lines_too(self):
        screen = menu._Screen()
        screen.shown = [50, 10, 0]
        with patch.object(menu.shutil, 'get_terminal_size', return_value=os.terminal_size((20, 24))):
            self.assertTrue(screen._erase().startswith('\x1b[5A'))

    def test_wide_letters_and_colors_are_measured(self):
        self.assertEqual(menu._cells('\x1b[33mab\x1b[0m'), 2)
        self.assertEqual(menu._cells('項目'), 4)

    def test_no_line_is_wider_than_the_window(self):
        options = [('a', 'A long label that needs room', ui.paint('and a detail that does not fit in one line', 'amber')), ('b', 'Short')]
        with patch.object(menu.shutil, 'get_terminal_size', return_value=os.terminal_size((40, 24))):
            for cursor in (0, 1):
                self.assertLess(max(map(menu._cells, menu._frame(options, cursor, 'Enter to choose', 2))), 40)

    def test_without_a_terminal_there_is_no_menu(self):
        with open(os.devnull) as nothing, patch.object(sys, 'stdin', nothing):
            self.assertFalse(menu.available())


class CallerTests(unittest.TestCase):
    """What each question does with the option that was chosen."""

    def setUp(self):
        for target in (patch.object(menu, 'available', return_value=True), patch('builtins.print')):
            target.start()
            self.addCleanup(target.stop)

    def choosing(self, *values):
        picker = patch.object(menu, 'select', side_effect=values)
        started = picker.start()
        self.addCleanup(picker.stop)
        return started

    def test_a_listed_model_and_a_typed_one(self):
        options = [('claude-opus-5-6', 'Opus'), ('claude-sonnet-5-6', 'Sonnet')]
        self.choosing('claude-sonnet-5-6')
        self.assertEqual(model_menu.pick_model('claude', 'reviewer', 'claude-opus-5-6', options=options), 'claude-sonnet-5-6')
        self.choosing('3')
        with patch('builtins.input', return_value='claude-haiku-5-5'):
            self.assertEqual(model_menu.pick_model('claude', 'reviewer', '', options=options), 'claude-haiku-5-5')

    def test_escape_keeps_only_a_model_that_works(self):
        options = [('claude-opus-5-6', 'Opus')]
        select = self.choosing('claude-opus-5-6', 'claude-opus-5-6')
        model_menu.pick_model('claude', 'reviewer', 'claude-opus-5-6', options=options)
        model_menu.pick_model('claude', 'reviewer', '', options=options)
        self.assertEqual([call.kwargs['escape'] for call in select.call_args_list], ['claude-opus-5-6', None])

    def test_the_level_of_reasoning(self):
        select = self.choosing('high')
        self.assertEqual(model_menu.pick_effort('claude', 'builder', 'claude-opus-5-6', 'medium', levels=('low', 'medium', 'high')), 'high')
        self.assertEqual(select.call_args.kwargs['default'], 'medium')

    def test_database_and_language(self):
        self.choosing('mysql', 'fr')
        self.assertEqual(setup_wizard.select_database_engine({}, interactive=True, change=True), 'mysql')
        self.assertEqual(setup_wizard.choose_language('en'), 'fr')

    def test_an_injected_reader_is_still_asked(self):
        """dev update passes its own reader to yesno."""
        self.choosing()
        self.assertIs(setup_wizard.yesno('Install?', read=lambda text: 'yes'), True)
        self.assertEqual(uninstall.choose_mode(lambda text: ' ERASE ', 'Mode'), 'erase')

    def test_uninstalling_starts_on_keep(self):
        select = self.choosing('cancel')
        self.assertEqual(uninstall.choose_mode(input, 'Mode'), 'cancel')
        self.assertEqual(select.call_args.args[0][0][0], 'keep')
        self.assertEqual(select.call_args.kwargs['escape'], 'cancel')


if __name__ == '__main__':
    unittest.main()
