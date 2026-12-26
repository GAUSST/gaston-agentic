"""Gaston opens next to unrelated Claude and Codex sessions, never next to its own conversation."""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest.mock import patch

import eng
import native_conversations as conversations
import session_store as ss

OWN = '0dd4a92e-6a0a-4a43-9f0e-0a4a3f6b8a01'
OTHER = '7c1b6f0e-54d1-4a7e-8f5a-2b9f0c6d7e02'


class Workspace(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='Gaston chats ')
        self.addCleanup(folder.cleanup)
        self.base = Path(folder.name).resolve()
        self.root = self.base/'project'
        self.claude_home = self.base/'claude'
        for path in (self.root/'web', self.base/'elsewhere', self.claude_home/'sessions'):
            path.mkdir(parents=True)
        environment = patch.dict(os.environ, {'CLAUDE_CONFIG_DIR':str(self.claude_home),
                                              'CODEX_HOME':str(self.base/'codex-home')})
        environment.start(); self.addCleanup(environment.stop)
        ss._ACCEPTED_CHATS.clear(); self.addCleanup(ss._ACCEPTED_CHATS.clear)
        self.store = ss.Store(self.root)

    def record(self, pid, session_id, **fields):
        (self.claude_home/'sessions'/f'{pid}.json').write_text(json.dumps(
            {'pid':pid,'sessionId':session_id,'startedAt':time.time()*1000, **fields}))

    def relations(self):
        return {row['pid']:row['relation'] for row in self.store.open_chats()}


@unittest.skipUnless(sys.platform == 'linux', 'Uses real processes and /proc')
class LinuxTests(Workspace):
    def run_as(self, name, *args, cwd=None, hold=()):
        """A real process that carries the CLI's name and keeps the given files open."""
        program = self.base/'bin'/name
        program.parent.mkdir(exist_ok=True)
        if not program.exists(): shutil.copy2('/bin/bash', program)
        opened = ''.join(f'exec {fd}>>"{path}"; ' for fd, path in enumerate(hold, 5))
        child = subprocess.Popen([str(program), '-c', opened+'echo ready; read line', name, *args], cwd=cwd or self.root,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
        self.addCleanup(child.stdout.close); self.addCleanup(child.stdin.close)
        self.addCleanup(child.wait); self.addCleanup(child.kill)
        self.assertEqual(child.stdout.readline(), b'ready\n')
        return child.pid

    def claude(self, session_id=None, **options):
        pid = self.run_as('claude', **options)
        if session_id: self.record(pid, session_id, procStart=ss.process_identity(pid)['start_ticks'])
        return pid

    def rollout(self, session_id):
        return self.base/f'rollout-2026-12-26T05-55-41-{session_id}.jsonl'

    def assert_opens(self):
        with self.store.locked('claude', 'reviewer'): pass

    def test_reported_case_claude_beside_a_codex_only_project(self):
        self.store.bind('codex', OWN, role='reviewer')
        pid = self.claude()
        self.assertEqual(self.relations(), {pid:'other'})
        with self.store.locked('codex', 'reviewer'): pass
        shown = io.StringIO()
        with patch.object(eng, 'SESSIONS', self.store), contextlib.redirect_stdout(shown): eng.settle_open_chats()
        self.assertEqual(shown.getvalue(), f'Another Claude Code session (PID {pid}) is open in this folder. '
                         'Gaston keeps its own conversation, but both can edit the same files.\n')

    def test_separate_claude_conversation_does_not_block_and_the_same_one_does(self):
        self.store.bind('claude', OWN, role='reviewer')
        other = self.claude(OTHER, cwd=self.root/'web')
        self.assertEqual(self.relations(), {other:'other'})
        self.assert_opens()
        same = self.claude(OWN)
        with self.assertRaisesRegex(RuntimeError, rf'PID {same}\) already has this project'):
            self.assert_opens()

    def test_same_conversation_is_found_in_another_folder(self):
        self.store.bind('claude', OWN, role='reviewer')
        self.claude(OTHER, cwd=self.base/'elsewhere')
        same = self.claude(OWN, cwd=self.base/'elsewhere')
        self.assertEqual(self.relations(), {same:'same'})

    def test_session_without_a_record_is_uncertain_and_can_be_confirmed_once(self):
        self.store.bind('claude', OWN, role='reviewer')
        pid = self.claude()
        # A record left by an earlier process with this PID proves nothing.
        self.record(pid, OTHER, procStart='1')
        self.assertEqual(self.relations(), {pid:'unknown'})
        with self.assertRaisesRegex(RuntimeError, 'cannot tell whether it is its own conversation'):
            self.assert_opens()
        with patch.object(eng, 'SESSIONS', self.store), patch.object(sys, 'stdin') as terminal, \
                contextlib.redirect_stdout(io.StringIO()):
            terminal.isatty.return_value = False
            with self.assertRaisesRegex(SystemExit, 'cannot tell'): eng.settle_open_chats()
            terminal.isatty.return_value = True
            with patch('setup_wizard.yesno', return_value=False), \
                    self.assertRaisesRegex(SystemExit, 'did not stop anything'): eng.settle_open_chats()
            with patch('setup_wizard.yesno', return_value=True) as ask:
                eng.settle_open_chats(); eng.settle_open_chats()
            self.assertEqual(ask.call_count, 1)
        self.assert_opens()

    def test_background_workers_are_not_chats_until_they_take_a_conversation(self):
        self.store.bind('claude', OWN, role='reviewer')
        with patch.object(conversations, 'claude_service', return_value=True):
            worker = self.claude()
            self.assertEqual(self.relations(), {})
            self.record(worker, OWN, procStart=ss.process_identity(worker)['start_ticks'])
            self.assertEqual(self.relations(), {worker:'same'})

    def test_codex_is_recognized_by_the_conversations_it_holds_open(self):
        self.store.bind('codex', OWN, role='builder')
        state = self.base/'state_5.sqlite'
        idle = self.run_as('codex', hold=[state])
        other = self.run_as('codex', hold=[state, self.rollout(OTHER)])
        self.assertEqual(self.relations(), {idle:'other', other:'other'})
        unclear = self.run_as('codex')
        same = self.run_as('codex', hold=[state, self.rollout(OTHER), self.rollout(OWN)], cwd=self.base/'elsewhere')
        self.assertEqual(self.relations(), {idle:'other', other:'other', unclear:'unknown', same:'same'})

    def test_codex_terminal_on_the_shared_service(self):
        self.store.bind('codex', OWN, role='builder')
        service = self.run_as('codex', hold=[self.base/'state_5.sqlite', self.rollout(OTHER)], cwd=self.base/'elsewhere')
        terminal = self.run_as('codex')
        kind = lambda row, root: 'codex-app-server' if row['pid'] == service else None
        with patch.object(ss, '_service_kind', side_effect=kind):
            self.assertEqual(self.relations(), {terminal:'other'})
            holder = self.run_as('codex', hold=[self.rollout(OWN)], cwd=self.base/'elsewhere')
            kind = lambda row, root: 'codex-app-server' if row['pid'] in (service, holder) else None
        with patch.object(ss, '_service_kind', side_effect=kind):
            # It may be left from a closed terminal, so this is uncertain, not proven.
            self.assertEqual(self.relations(), {terminal:'unknown'})

    def test_leftover_records_are_cleared_beside_a_separate_conversation(self):
        self.store.bind('claude', OWN, role='reviewer')
        marker = self.store.marker('claude', 'reviewer')
        marker.parent.mkdir(parents=True)
        marker.write_text(json.dumps({'root':str(self.root),'session_id':OWN,'started_at':'2000-01-01T00:00:00+00:00'}))
        self.claude(OTHER)
        same = self.claude(OWN)
        with self.assertRaisesRegex(RuntimeError, f'may still be active: Claude Code \\(PID {same}\\)'):
            self.store.reconcile('claude', 'reviewer')
        os.kill(same, 9)
        while ss.process_state({'pid':same}) != 'dead': time.sleep(.01)
        self.assertEqual(self.store.reconcile('claude', 'reviewer'), 'cleared stale activity')

    def test_deleted_or_unreadable_folder_elsewhere_does_not_hold_old_records(self):
        self.store.bind('claude', OWN, role='reviewer')
        gone = self.base/'gone'; gone.mkdir()
        self.claude(cwd=gone); gone.rmdir()
        self.assertIsNone(ss.possible_native_chat(self.root, 'claude', OWN))
        with patch.object(ss, '_process_folder', return_value=None):
            self.assertIsNone(ss.possible_native_chat(self.root, 'claude', OWN, ended=True))
            self.assertTrue(ss.possible_native_chat(self.root, 'claude', OWN))

    def test_a_file_name_does_not_make_a_program_claude_or_codex(self):
        for argv, provider in ((['vim','claude-notes.md'],None), (['bash','-c','pwd > /tmp/claude-1a2b-cwd'],None),
                               (['tail','-f','codex-run.log'],None), (['node','/opt/bin/codex','resume'],'codex'),
                               (['node','--max-old-space-size=4096','/opt/bin/claude'],'claude'),
                               (['/opt/claude-code/bin/claude'],'claude'), (['codex-x86_64-unknown-linux-musl'],'codex')):
            with self.subTest(argv=argv):
                self.assertEqual(ss._process_provider(Path(argv[0]).name[:15], argv), provider)

    def test_owner_message_names_the_window_to_use(self):
        with self.store.locked('claude', 'reviewer'):
            with self.assertRaisesRegex(RuntimeError, rf'already open for this project \(PID {os.getpid()}, since .*Use that window'):
                ss.Store(self.root).reconcile('claude', 'reviewer')


class MacTests(Workspace):
    """The macOS code paths with recorded ps and lsof answers."""

    def setUp(self):
        super().setUp()
        self.store.bind('claude', OWN, role='reviewer'); self.store.bind('codex', OTHER, role='builder')
        self.started = time.strftime('%a %b %d %H:%M:%S %Y')
        self.rows = {}; self.folders = {}; self.files = {}; self.terminals = {}
        real = Path.is_dir
        def ps(*args):
            pid = int(args[1])
            return self.started if args[3] == 'lstart=' else self.terminals.get(pid, 'ttys001')
        def lsof(command, **_):
            names = self.files.get(int(command[3]), [])
            return subprocess.CompletedProcess(command, 0, ''.join(f'n{name}\n' for name in names), '')
        for change in (patch.object(ss.platform, 'system', return_value='Darwin'), patch.object(ss, 'WINDOWS', False),
                       patch.object(Path, 'is_dir', autospec=True, side_effect=lambda p: p.as_posix() != '/proc' and real(p)),
                       patch.object(ss, '_mac_processes', side_effect=lambda: self.rows),
                       patch.object(ss, '_mac_cwd', side_effect=self.folders.get), patch.object(ss, '_ps', side_effect=ps),
                       patch.object(conversations.subprocess, 'run', side_effect=lsof),
                       patch.object(self.store, '_live_children', return_value=[])):
            change.start(); self.addCleanup(change.stop)

    def add(self, pid, args, folder=None, files=()):
        self.rows[pid] = (1, [Path(args.split()[0]).name], args)
        self.folders[pid] = folder; self.files[pid] = files

    def test_relations(self):
        self.add(9001, 'claude', self.root); self.record(9001, OTHER)
        self.add(9002, '/opt/homebrew/bin/claude', self.base/'elsewhere'); self.record(9002, OWN)
        self.add(9003, 'claude', self.root); self.record(9003, OTHER, startedAt=1000)
        self.add(9004, 'codex', self.root, ['/x/.codex/state_5.sqlite'])
        self.add(9005, 'codex', self.root, [f'/x/rollout-2026-12-26T05-55-41-{OTHER}.jsonl'])
        self.add(9006, 'claude', None); self.record(9006, OTHER)
        self.assertEqual(self.relations(), {9001:'other',9002:'same',9003:'unknown',9004:'other',9005:'same'})

    def test_codex_service_started_from_the_project_is_not_a_chat(self):
        service = self.base/'codex-home/packages/app-server-daemon/releases/0.180.0-aarch64-apple-darwin/bin/codex'
        service.parent.mkdir(parents=True); service.write_text('')
        with patch.object(ss.shlex, 'split', side_effect=lambda text: [str(service), *text.split()[-3:]]):
            self.add(9010, 'codex app-server --listen unix://', self.root)
            self.terminals[9010] = '??'
            self.assertEqual(self.relations(), {})


class WindowsTests(Workspace):
    """The Windows code paths with a stand-in process list."""

    def test_relations(self):
        self.store.bind('claude', OWN, role='reviewer'); self.store.bind('codex', OTHER, role='builder')
        class Gone(Exception): pass
        table = {1:('explorer.exe',[],None), 21:('claude.exe',['claude.exe'],self.root), 22:('claude.exe',['claude.exe'],self.base/'elsewhere'),
                 23:('node.exe',['node.exe','C:/npm/codex.js'],self.root), 24:('claude.exe',['claude.exe'],'denied'),
                 25:('claude.exe',['claude.exe'],self.root)}
        born = time.time() - 60
        class Process:
            def __init__(self, pid=1):
                if pid not in table: raise Gone(pid)
                self.pid = pid; self.info = {'name':table[pid][0],'cmdline':table[pid][1],'username':'dev'}
            def username(self): return 'dev'
            def ppid(self): return 0
            def cwd(self):
                if table[self.pid][2] == 'denied': raise Gone()
                return str(table[self.pid][2])
        fake = types.SimpleNamespace(Process=Process, Error=Gone, process_iter=lambda attrs: [Process(pid) for pid in table])
        self.record(21, OTHER); self.record(22, OWN); self.record(24, OTHER)
        with patch.object(ss, 'WINDOWS', True), patch.dict(sys.modules, {'psutil':fake}), \
                patch.object(ss.platform, 'system', return_value='Windows'), \
                patch.object(self.store, '_live_children', return_value=[]), \
                patch.object(ss, 'process_identity', return_value={'start_ticks':str(int(born*1_000_000))}):
            self.assertEqual(self.relations(), {21:'other',22:'same',23:'unknown',25:'unknown'})


class ServiceTests(unittest.TestCase):
    def test_real_claude_command_lines(self):
        for argv, service in ((['/opt/claude-code/bin/claude','daemon','run','--origin','transient'],True),
                              (['claude bg-pty-host','--bg-pty-host','/tmp/a.sock','200','50'],True),
                              (['claude bg-spare','--bg-spare','/tmp/a.claim.sock'],True), (['claude','mcp','serve'],True),
                              (['claude'],False), (['claude','--resume',OWN],False), (['claude','fix the daemon run'],False)):
            with self.subTest(argv=argv):
                self.assertEqual(conversations.claude_service(argv), service)


if __name__ == '__main__':
    unittest.main()
