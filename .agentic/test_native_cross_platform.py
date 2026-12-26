"""Filesystem lock and installed CLI portability, independent of providers."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import platform_compat as pc

ROOT=Path(__file__).resolve().parent.parent
sys.path.insert(0,str(ROOT))
import gaston_cli
import workspace_git
import orchestration as orch

class NativePlatformTests(unittest.TestCase):
    def test_review_auto_quit_requires_fresh_native_evidence_and_human_input(self):
        import hook_review_terminal as terminal
        approved={'status':'trust_recorded','record_digest':'new'}
        old={'status':'trust_recorded','record_digest':'old'}
        review=b'Hooks need review\r\nTrust all and continue'
        prompt='› Ask Codex to do anything\r\n? for shortcuts'.encode()
        def ready():
            state=terminal.NativeReviewExit('old')
            state.output(review)
            state.input(b'\r',1)
            state.output(prompt)
            return state
        state=ready()
        self.assertIsNone(state.next_key(2,old,True))
        self.assertIsNone(state.next_key(2,approved,False))
        self.assertIsNone(state.next_key(1.1,approved,True))
        self.assertEqual(state.next_key(2,approved,True),b'\x04')
        state.output('⌃d again to quit'.encode())
        self.assertEqual(state.next_key(2.2,approved,True),b'\x04')
        self.assertIsNone(state.next_key(2.3,approved,True))
        state=ready()
        state.input(b'user draft',1.5)
        self.assertIsNone(state.next_key(2,approved,True))
        state=ready()
        self.assertEqual(state.next_key(2,approved,True),b'\x04')
        state.output(b'Unrecognized screen')
        self.assertIsNone(state.next_key(2.3,approved,True))
        self.assertIsNone(state.next_key(4,approved,True))
        state=terminal.NativeReviewExit(None)
        state.output(prompt)
        self.assertIsNone(state.next_key(2,approved,True))
        state.output(review)
        self.assertIsNone(state.next_key(2,approved,True))

    @unittest.skipUnless(sys.platform=='linux','Real Linux private review terminal')
    def test_review_auto_return_uses_native_quit_and_restores_outer_tty(self):
        import pty,select,termios,time
        with tempfile.TemporaryDirectory(prefix='Gaston native review ') as td:
            root=Path(td)
            approval=root/'provider-approval-fixture'
            child=root/'provider_fixture.py'
            child.write_text(
                'import os,sys,tty\nfrom pathlib import Path\n'
                'tty.setraw(0)\n'
                'os.write(1,b"Hooks need review\\r\\nTrust all and continue\\r\\n")\n'
                'assert os.read(0,1)==b"\\r"\n'
                'Path(sys.argv[1]).write_text("new")\n'
                'os.write(1,"› Ask Codex to do anything\\r\\n? for shortcuts\\r\\n".encode())\n'
                'assert os.read(0,1)==b"\\x04"\n'
                'os.write(1,"⌃d again to quit\\r\\n".encode())\n'
                'assert os.read(0,1)==b"\\x04"\n'
                'os.write(1,b"normal native exit\\r\\n")\n',encoding='utf-8')
            driver=root/'driver.py'
            driver.write_text(
                'import os,sys\nfrom pathlib import Path\n'
                'from hook_review_terminal import run_native_review\n'
                'root=Path(sys.argv[1]); marker=root/"provider-approval-fixture"\n'
                'def snapshot():\n'
                '    return {"status":"trust_recorded","record_digest":"new"} if marker.exists() else {"status":"needs_provider_review","record_digest":None}\n'
                'code=run_native_review([sys.executable,str(root/"provider_fixture.py"),str(marker)],cwd=root,env=None,snapshot=snapshot,declaration_matches=lambda:True)\n'
                'sys.exit(code)\n',encoding='utf-8')
            master,slave=pty.openpty()
            saved=termios.tcgetattr(slave)
            env={**os.environ,'PYTHONPATH':str(Path(__file__).resolve().parent)}
            proc=subprocess.Popen([sys.executable,str(driver),str(root)],stdin=slave,stdout=slave,stderr=slave,env=env)
            output=b'';sent=False
            try:
                deadline=time.monotonic()+12
                while time.monotonic()<deadline:
                    ready,_,_=select.select([master],[],[],0.1)
                    if ready:
                        output+=os.read(master,65536)
                    if not sent and b'Trust all and continue' in output:
                        os.write(master,b'\r');sent=True
                    if proc.poll() is not None:
                        break
                self.assertEqual(proc.wait(timeout=2),0,output)
                self.assertTrue(sent,output)
                self.assertIn(b'normal native exit',output)
                self.assertEqual(termios.tcgetattr(slave),saved)
            finally:
                if proc.poll() is None:
                    proc.terminate();proc.wait(timeout=5)
                os.close(slave);os.close(master)

    def test_fresh_local_git_setup_with_consent_and_no_source_staging(self):
        import setup_wizard as wizard
        with tempfile.TemporaryDirectory(prefix='Gaston new local project ') as td:
            root=Path(td).resolve()/'Voice Agent Business'
            root.mkdir()
            private=root/'.gaston';private.mkdir()
            secret=private/'config.json';secret.write_text('private fixture',encoding='utf-8')
            source=root/'notes.txt';source.write_text('existing source',encoding='utf-8')
            with patch.object(wizard,'yesno',return_value=False) as ask:
                self.assertEqual(wizard.prepare_local_git(root,{},interactive=True,lang='en'),([],[]))
                ask.assert_called_once()
            self.assertFalse((root/'.git').exists())
            with patch.object(wizard,'yesno') as ask:
                self.assertEqual(wizard.prepare_local_git(root,{},interactive=False,lang='en'),([],[]))
                ask.assert_not_called()
            with patch.object(wizard,'yesno',return_value=True) as ask:
                repos,missing=wizard.prepare_local_git(root,{},interactive=True,lang='fr')
                self.assertEqual(ask.call_count,2)
            self.assertEqual(repos,[root]);self.assertEqual(missing,[])
            self.assertTrue(workspace_git.baseline_ready(repos))
            def git(*args):
                return subprocess.check_output(['git','-C',str(root),*args],text=True).strip()
            self.assertEqual(git('ls-tree','-r','--name-only','HEAD'),'')
            self.assertEqual(git('ls-files'),'')
            self.assertEqual(git('remote'),'')
            head=git('rev-parse','HEAD')
            with patch.object(wizard,'yesno') as ask:
                wizard.prepare_local_git(root,{},interactive=True,lang='en')
                ask.assert_not_called()
            self.assertEqual(git('rev-parse','HEAD'),head)
            self.assertEqual(source.read_text(encoding='utf-8'),'existing source')
            self.assertEqual(secret.read_text(encoding='utf-8'),'private fixture')

    def test_local_git_setup_preserves_staged_files_and_parent_repositories(self):
        with tempfile.TemporaryDirectory(prefix='Gaston Git safety ') as td:
            root=Path(td).resolve()
            repo=root/'repo';repo.mkdir()
            workspace_git.initialize_local_repository(root,repo)
            source=repo/'staged.txt';source.write_text('user staged data',encoding='utf-8')
            subprocess.run(['git','-C',str(repo),'add','staged.txt'],check=True)
            with self.assertRaisesRegex(ValueError,'staged files are preserved'):
                workspace_git.create_empty_baseline(root,repo)
            self.assertFalse(workspace_git.baseline_ready([repo]))
            self.assertEqual(subprocess.check_output(['git','-C',str(repo),'ls-files'],text=True).strip(),'staged.txt')
            nested=repo/'nested';nested.mkdir()
            with self.assertRaisesRegex(ValueError,'already covered'):
                workspace_git.initialize_local_repository(nested,nested)
            self.assertFalse((nested/'.git').exists())
            redirected=root/'redirected';redirected.mkdir()
            with patch.dict(os.environ,{'GIT_DIR':str(repo/'.git')}):
                with self.assertRaisesRegex(ValueError,'environment redirects'):
                    workspace_git.initialize_local_repository(root,redirected)
            self.assertFalse((redirected/'.git').exists())

    def test_filesystem_tracking_without_git_and_in_mixed_workspace(self):
        import workspace_snapshot as snapshot
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve()
            app=root/'prototype';app.mkdir()
            source=app/'main.dart';source.write_text('old source',encoding='utf-8')
            secret=app/'.env.local';secret.write_text('private fixture',encoding='utf-8')
            repo=root/'backend';repo.mkdir()
            def git(*args):
                return subprocess.check_output(['git','-C',str(repo),*args],stderr=subprocess.STDOUT)
            git('init','--template=','.')
            tracked=repo/'main.txt';tracked.write_text('original',encoding='utf-8')
            git('add','main.txt')
            git('-c','user.name=Fixture','-c','user.email=fixture@example.invalid','commit','-m','initial')
            head=git('rev-parse','HEAD')
            project={'discovered_roots':{'java':['backend'],'flutter':['prototype']}}
            self.assertEqual(workspace_git.prepare_tracking(root,project),'mixed')
            self.assertFalse((app/'.git').exists())
            self.assertEqual(git('rev-parse','HEAD'),head)
            self.assertTrue(workspace_git.clean(root,project))
            baseline=snapshot.path_for(root).read_bytes()
            self.assertNotIn(b'private fixture',baseline)
            self.assertNotIn(b'old source',baseline)
            self.assertNotIn(b'.env.local',baseline)
            fingerprint=workspace_git.fingerprint(root,project)
            scoped=workspace_git.lead_rollback_snapshot(root,['prototype'])
            source.write_text('new source',encoding='utf-8')
            (app/'added.dart').write_text('added',encoding='utf-8')
            tracked.write_text('changed tracked',encoding='utf-8')
            self.assertEqual(workspace_git.changed_paths(root,project),['backend/main.txt','prototype/added.dart','prototype/main.dart'])
            self.assertFalse(workspace_git.clean(root,project))
            self.assertNotEqual(workspace_git.fingerprint(root,project),fingerprint)
            patch,manifest=workspace_git.review_evidence(root,project)
            self.assertIn('new source',patch);self.assertIn('changed tracked',patch)
            self.assertIn('hash-only',manifest)
            self.assertNotIn('private fixture',patch+manifest)
            self.assertNotEqual(workspace_git.lead_rollback_snapshot(root,['prototype']),scoped)
            self.assertEqual(workspace_git.prepare_tracking(root,project),'mixed')
            self.assertEqual(snapshot.path_for(root).read_bytes(),baseline)
            source.write_text('old source',encoding='utf-8');(app/'added.dart').unlink()
            self.assertEqual(workspace_git.lead_rollback_snapshot(root,['prototype']),scoped)
            source.unlink()
            self.assertEqual(workspace_git.existing_changes(root,project)['prototype/main.dart'],'deleted')
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve();source=root/'index.html';source.write_text('initial',encoding='utf-8')
            self.assertEqual(workspace_git.prepare_tracking(root),'filesystem')
            self.assertFalse((root/'.git').exists())
            self.assertEqual(workspace_git.changed_paths(root),[])
            source.write_text('edited',encoding='utf-8')
            self.assertEqual(workspace_git.changed_paths(root),['index.html'])
            self.assertFalse(workspace_git.clean(root))

    def test_claude_attribution_settings_are_session_local_for_both_roles(self):
        import eng,json
        for args in (eng.claude_lead_permission_args(),eng.claude_lead_permission_args(interactive=True),
                     eng.claude_builder_permission_args(),eng.claude_builder_permission_args(planning=True)):
            self.assertEqual(args.count('--settings'),1)
            policy=json.loads(args[args.index('--settings')+1])
            self.assertEqual(policy,{'includeGitInstructions':False,
                'attribution':{'commit':'','pr':'','sessionUrl':False}})
            self.assertIn('--permission-mode',args)

    def test_optional_workbench_detection_and_install_consent(self):
        import host_setup as host
        command=['apt-get','install','--no-remove','-y','mysql-workbench-community']
        with patch.object(host,'workbench_ready',return_value=True),patch.object(host,'workbench_plan') as plan,patch.object(host.subprocess,'run') as install:
            self.assertEqual(host.offer_workbench(interactive=True,ask=lambda *a,**kwargs: self.fail('Already installed')), 'ready')
            plan.assert_not_called();install.assert_not_called()
        with patch.object(host,'workbench_ready',return_value=False),patch.object(host.sys.stdin,'isatty',return_value=True),patch.object(host,'workbench_plan',return_value=[command]),patch.object(host.subprocess,'run') as install:
            from unittest.mock import Mock
            ask=Mock(return_value=False)
            self.assertEqual(host.offer_workbench(interactive=True,ask=ask,lang='fr'),'declined')
            self.assertFalse(ask.call_args.kwargs['default']);install.assert_not_called()
            self.assertEqual(host.offer_workbench(interactive=False,ask=ask),'skipped')
            self.assertEqual(ask.call_count,1)
        with patch.object(host,'workbench_ready',side_effect=[False,True]),patch.object(host.sys.stdin,'isatty',return_value=True),patch.object(host,'workbench_plan',return_value=[command]),patch.object(host,'refresh_tool_path'),patch.object(host.subprocess,'run',return_value=subprocess.CompletedProcess(command,0)) as install:
            self.assertEqual(host.offer_workbench(interactive=True,ask=lambda *a,**kw:True),'ready')
            install.assert_called_once_with(command,check=False)
        with patch.object(host,'workbench_ready',return_value=False),patch.object(host.sys.stdin,'isatty',return_value=True),patch.object(host,'workbench_plan',return_value=[]):
            self.assertEqual(host.offer_workbench(interactive=True,ask=lambda *a,**kw:self.fail('No install plan')),'manual_install_required')

    def test_codex_foreground_capability_keeps_role_and_resume_arguments(self):
        import model_menu
        command=['codex','-c','model_reasoning_effort="high"','resume','saved-session']
        with patch.object(model_menu,'_run_codex_probe',return_value={'exit_code':0,'stdout':'Options:\n  --no-daemon\n  --help\n'}) as probe:
            self.assertEqual(model_menu.codex_foreground_command(command,cwd=ROOT),['codex','--no-daemon',*command[1:]])
            probe.assert_called_once_with(['--help'],cwd=ROOT,timeout=15)
        with patch.object(model_menu,'_run_codex_probe',return_value={'exit_code':0,'stdout':'Options:\n  --help\n'}):
            self.assertEqual(model_menu.codex_foreground_command(command,cwd=ROOT),command)
        with patch.object(model_menu,'_run_codex_probe',return_value={'exit_code':None}):
            with self.assertRaisesRegex(RuntimeError,'foreground capabilities'):
                model_menu.codex_foreground_command(command,cwd=ROOT)

    def test_codex_managed_daemon_marker_is_narrowly_scoped(self):
        import session_store
        with tempfile.TemporaryDirectory(prefix='Gaston daemon flags ') as td:
            root=Path(td).resolve()
            profile=root/'profile'
            exe=profile/'packages/app-server-daemon/releases/0.172.0-x86_64-unknown-linux-musl/bin/codex'
            prefix=[str(exe),'app-server','--listen','unix://','--analytics-default-enabled']
            with patch.dict(os.environ,{'CODEX_HOME':str(profile)}):
                def kind(args, binary=exe, tty=0):
                    return session_store._codex_service_kind(binary,args,root=root,tty_nr=tty)
                for tail in ([],['--managed-daemon'],['-c','features.example=true','--managed-daemon'],
                             ['--managed-daemon','-c','features.example=false']):
                    self.assertEqual(kind(prefix+tail),'codex-app-server',tail)
                for tail in (['--managed-daemon','--managed-daemon'],['--managed-daemon','resume'],
                             ['--managed-daemon','-c','model=unknown'],['--managed-daemon=true']):
                    self.assertIsNone(kind(prefix+tail),tail)
                self.assertIsNone(kind(prefix+['--managed-daemon'],tty=1))
                self.assertIsNone(kind(prefix+['--managed-daemon'],binary=root/'codex'))
                self.assertIsNone(kind([str(exe),'resume','--managed-daemon']))
                self.assertIsNone(kind([str(exe),'app-server','--listen','tcp://127.0.0.1:1234','--managed-daemon']))

    @unittest.skipUnless(sys.platform=='linux','Linux process identity fixture')
    def test_real_codex_daemon_processes_are_not_native_chat_clients(self):
        import shutil
        import session_store
        cc=shutil.which('cc')
        if not cc:self.skipTest('C compiler required for native-shaped process fixture')
        with tempfile.TemporaryDirectory(prefix='Gaston daemon workspace ') as td:
            base=Path(td).resolve()
            root=base/'Voice Agent Business';root.mkdir()
            profile=base/'Codex profile'
            executable=profile/'packages/app-server-daemon/releases/0.172.0-x86_64-unknown-linux-musl/bin/codex'
            executable.parent.mkdir(parents=True)
            source=base/'fixture.c'
            source.write_text('#include <unistd.h>\nint main(void) { for (;;) pause(); }\n',encoding='utf-8')
            subprocess.run([cc,str(source),'-o',str(executable)],check=True,timeout=30,capture_output=True)
            other=base/'codex';shutil.copy2(executable,other)
            commands=[
                [str(executable),'app-server','--listen','unix://','--analytics-default-enabled','--managed-daemon'],
                [str(executable),'app-server','daemon','pid-update-loop'],
                [str(executable),'resume','saved-session'],
                [str(other),'app-server','--listen','unix://'],
            ]
            children=[]
            try:
                with patch.dict(os.environ,{'CODEX_HOME':str(profile)}):
                    for command in commands:
                        children.append(subprocess.Popen(command,cwd=root,start_new_session=True,
                            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL))
                    # Popen returns while Linux is still replacing the program: for some
                    # milliseconds /proc shows no command line and the previous name.
                    deadline=time.monotonic()+10
                    for child,command in zip(children,commands):
                        expected=b'\0'.join(map(os.fsencode,command))+b'\0'
                        while Path(f'/proc/{child.pid}/cmdline').read_bytes()!=expected:
                            self.assertLess(time.monotonic(),deadline,'fixture process did not start')
                            time.sleep(.001)
                    rows=session_store.native_processes(root)
                    self.assertEqual({row['pid'] for row in rows},{children[2].pid,children[3].pid},rows)
                    rows=session_store.native_processes(root,include_services=True)
                    self.assertEqual({row['pid']:row.get('kind') for row in rows},{
                        children[0].pid:'codex-app-server',children[1].pid:'codex-daemon-updater',
                        children[2].pid:None,children[3].pid:None})
                    store=session_store.Store(root)
                    # Without a Gaston conversation there is nothing to share.
                    store.assert_no_unmanaged_native()
                    self.assertTrue(session_store.possible_native_chat(root,'codex',None))
                    # Recovery must use the same narrow service recognition as
                    # normal startup, even with an abandoned hook marker.
                    import json, uuid
                    sid=str(uuid.uuid4())
                    store.bind('codex',sid,role='reviewer')
                    with self.assertRaisesRegex(RuntimeError,'cannot tell whether it is its own conversation'):
                        store.assert_no_unmanaged_native()
                    marker=store.marker('codex','reviewer')
                    marker.parent.mkdir(parents=True,exist_ok=True)
                    marker.write_text(json.dumps({'root':str(root),'session_id':sid,
                        'started_at':'2000-01-01T00:00:00+00:00'}))
                    with self.assertRaisesRegex(RuntimeError,'A native provider chat may still be active'):
                        store.reconcile('codex','reviewer')
                    self.assertTrue(marker.exists())
                    for child in children[2:]:
                        child.terminate();child.wait(timeout=5)
                    store.assert_no_unmanaged_native()
                    self.assertTrue(all(child.poll() is None for child in children[:2]))
                    self.assertFalse(session_store.possible_native_chat(root,'codex',sid))
                    self.assertEqual(store.reconcile('codex','reviewer'),'cleared stale activity')
                    self.assertFalse(marker.exists())
                    self.assertEqual(store.get('codex','reviewer')['id'],sid)
                    with store.locked('codex','reviewer'):
                        self.assertTrue(all(child.poll() is None for child in children[:2]))
            finally:
                for child in children:
                    if child.poll() is None:child.terminate()
                    child.wait(timeout=5)

    def test_codex_hook_review_checkpoint_is_not_provider_consent(self):
        import native_hooks as hooks
        import setup_wizard as wizard
        import json
        with tempfile.TemporaryDirectory(prefix='Gaston changed declarations ') as td:
            root=Path(td).resolve()
            path=root/'.codex/hooks.json';path.parent.mkdir()
            path.write_text('{"hooks":{"Stop":[]}}',encoding='utf-8')
            trust={'status':'trust_recorded','trusted_recorded':4,'expected':4}
            progress={}
            with patch.dict(os.environ,{'CODEX_HOME':'profile one'}):
                self.assertTrue(wizard.codex_review_needed(root,progress,trust))
                first=hooks.codex_review_fingerprint(root)
                self.assertTrue(wizard.remember_codex_review(root,progress,trust,exit_code=0,presented_fingerprint=first))
                self.assertFalse(wizard.codex_review_needed(root,progress,trust))
                path.write_text('{"hooks":{"Stop":[{"hooks":[]}]}}',encoding='utf-8')
                self.assertTrue(wizard.codex_review_needed(root,progress,trust))
                self.assertFalse(wizard.remember_codex_review(root,progress,trust,exit_code=0,presented_fingerprint=first))
                second=hooks.codex_review_fingerprint(root)
                self.assertFalse(wizard.remember_codex_review(root,progress,trust,exit_code=130,presented_fingerprint=second))
                self.assertTrue(wizard.codex_review_needed(root,progress,trust))
                self.assertTrue(wizard.remember_codex_review(root,progress,trust,exit_code=0,presented_fingerprint=second))
                self.assertFalse(wizard.codex_review_needed(root,progress,trust))
                with patch.dict(os.environ,{'CODEX_HOME':'profile two'}):
                    self.assertTrue(wizard.codex_review_needed(root,progress,trust))
                self.assertTrue(wizard.codex_review_needed(root,progress,{'status':'needs_provider_review'}))
                self.assertEqual(json.loads(path.read_text(encoding='utf-8')),{'hooks':{'Stop':[{'hooks':[]}]}})
                self.assertFalse((root/'profile one').exists())

    def test_codex_trust_reads_exact_managed_positions_and_custom_profile(self):
        import json
        import native_hooks as hooks
        events={'SessionStart':'session_start','SessionEnd':'session_end',
                'PreToolUse':'pre_tool_use','Stop':'stop'}
        with tempfile.TemporaryDirectory(prefix='Gaston trust ') as td:
            root=Path(td).resolve()/'frontend with spaces'
            root.mkdir()
            path=root/'.codex/hooks.json';path.parent.mkdir()
            profile=root/'profile with spaces';profile.mkdir()
            cfg=profile/'config.toml'
            script=root/'.agentic/native_hooks.py'
            # Unrelated handler in the same file and event must not count.
            declaration={'hooks':{event:[{'hooks':[{'type':'command','command':'unrelated'}]},
                {'hooks':[hooks.hook_def('codex',event,str(script))]}] for event in events}}
            path.write_text(json.dumps(declaration),encoding='utf-8')
            digest='sha256:'+'a'*64
            def records(source,group,disabled=None):
                return '\n'.join('[hooks.state.'+json.dumps(str(source)+':'+label+':'+str(group)+':0')+']\n'
                    +'trusted_hash = '+json.dumps(digest)+'\n'
                    +('enabled = false\n' if label==disabled else '') for label in events.values())
            with patch.dict(os.environ,{'CODEX_HOME':'profile with spaces'}),patch.object(hooks,'central_mode',return_value=False):
                self.assertIsNotNone(hooks.tomllib,'TOML parser missing on supported Python')
                cfg.write_text(records(path,0),encoding='utf-8')
                self.assertEqual(hooks.codex_trust_status(root)['trusted_recorded'],0)
                cfg.write_text(records(str(path)+'.other',1),encoding='utf-8')
                self.assertEqual(hooks.codex_trust_status(root)['trusted_recorded'],0)
                cfg.write_text(records(path,1,'stop'),encoding='utf-8')
                self.assertEqual(hooks.codex_trust_status(root)['trusted_recorded'],3)
                cfg.write_text(records(path,1),encoding='utf-8')
                original=cfg.read_bytes()
                self.assertEqual(hooks.codex_trust_status(root),
                    {'status':'trust_recorded','trusted_recorded':4,'expected':4})
                self.assertEqual(cfg.read_bytes(),original)
                cfg.write_text('invalid = [',encoding='utf-8')
                self.assertEqual(hooks.codex_trust_status(root)['status'],'unknown')

    @unittest.skipIf(os.name=='nt','Real POSIX PTY child terminal lifecycle')
    def test_hook_review_restores_terminal_after_real_child_exit(self):
        import io,pty,termios
        import setup_wizard,terminal_ui
        master,slave=pty.openpty()
        original=termios.tcgetattr(slave)
        real_popen=subprocess.Popen
        try:
            with tempfile.TemporaryDirectory(prefix='Gaston actual terminal ') as td, \
                 os.fdopen(os.dup(slave),'r') as terminal, \
                 patch.object(terminal_ui.sys,'stdin',terminal), \
                 patch.object(terminal_ui.sys,'stdout',io.StringIO()), \
                 patch.object(terminal_ui.sys,'stderr',io.StringIO()):
                for code in (0,19):
                    child=[sys.executable,'-c','import tty,sys; tty.setraw(0); sys.exit('+str(code)+')']
                    def launch(command,**kwargs):
                        return real_popen(command,stdin=slave,stdout=slave,stderr=slave,**kwargs)
                    with patch('model_menu.codex_foreground_command',side_effect=lambda argv,**kw:argv), \
                         patch.object(pc,'prepare_subprocess',return_value=(child,None,False)), \
                         patch.object(setup_wizard.subprocess,'Popen',side_effect=launch):
                        self.assertEqual(setup_wizard.open_codex_hook_review(Path(td)),code)
                    saved=termios.tcgetattr(slave)
                    if sys.platform=='darwin':
                        saved[3]&=~termios.PENDIN
                        original[3]&=~termios.PENDIN
                    self.assertEqual(saved,original)
        finally:
            os.close(slave);os.close(master)

    def test_codex_hook_review_waits_for_native_exit(self):
        import setup_wizard
        import native_hooks
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory(prefix='Gaston web ') as td:
            root = Path(td)
            process = Mock()
            process.wait.side_effect = [KeyboardInterrupt(), 0]
            process.poll.return_value = None
            with patch('model_menu.codex_foreground_command',side_effect=lambda argv,**kw:argv), \
                 patch.object(pc, 'prepare_subprocess', return_value=(['codex'], {}, None)), \
                 patch.object(setup_wizard.subprocess, 'Popen', return_value=process) as launch, \
                 patch.object(native_hooks, 'codex_trust_status') as trust:
                self.assertEqual(setup_wizard.open_codex_hook_review(root), 0)
            self.assertEqual(launch.call_args.kwargs['cwd'], root)
            self.assertEqual(process.wait.call_count, 2)
            process.terminate.assert_not_called()
            process.kill.assert_not_called()
            trust.assert_not_called()

    @unittest.skipIf(os.name == 'nt', 'POSIX PTY modes')
    def test_native_terminal_modes_restored_after_exception(self):
        import io
        import pty
        import termios
        import tty
        import terminal_ui
        master, slave = pty.openpty()
        try:
            saved = termios.tcgetattr(slave)
            with os.fdopen(os.dup(slave), 'r') as stream, \
                 patch.object(terminal_ui.sys, 'stdin', stream), \
                 patch.object(terminal_ui.sys, 'stdout', io.StringIO()), \
                 patch.object(terminal_ui.sys, 'stderr', io.StringIO()):
                with self.assertRaisesRegex(RuntimeError, 'fixture'):
                    with terminal_ui.preserve_terminal_modes():
                        tty.setraw(slave)
                        self.assertNotEqual(termios.tcgetattr(slave), saved)
                        raise RuntimeError('fixture')
                restored = termios.tcgetattr(slave)
                # Darwin's line discipline may set PENDIN when canonical
                # input mode is restored; this is a transient kernel flag,
                # not a changed user setting. Compare every other bit and
                # every control character, including output translation.
                if sys.platform == 'darwin':
                    restored[3] &= ~termios.PENDIN
                    saved[3] &= ~termios.PENDIN
                self.assertEqual(restored, saved)
        finally:
            os.close(slave)
            os.close(master)

    def test_setup_gate_explains_incomplete_status_and_role_models(self):
        import eng
        import json
        with tempfile.TemporaryDirectory(prefix='Gaston web ') as td:
            root = Path(td)
            cfg = root / 'config.json'
            status = root / 'setup-status.json'
            cfg.write_text(json.dumps({'preferences': {'builder': 'codex', 'reviewer': 'codex'},
                                       'models': {'codex_builder': 'fixture'}}), encoding='utf-8')
            with patch.object(eng, 'ROOT', root), patch.object(eng, 'LOCAL', root), patch.object(eng, 'CFG_FILE', cfg):
                status.write_text(json.dumps({'ready': False, 'state': 'in_progress', 'project': str(root)}), encoding='utf-8')
                with self.assertRaisesRegex(SystemExit, 'wizard did not finish'):
                    eng.require_setup_complete()
                status.write_text(json.dumps({'ready': True, 'project': str(root)}), encoding='utf-8')
                with self.assertRaisesRegex(SystemExit, 'codex/reviewer model is missing'):
                    eng.require_setup_complete()
                cfg.write_text(json.dumps({'preferences': {'builder': 'codex', 'reviewer': 'codex'},
                                           'models': {'codex_builder': 'fixture', 'codex_reviewer': 'fixture'}}), encoding='utf-8')
                eng.require_setup_complete()

    def test_json_record_is_fsynced_before_atomic_replacement(self):
        import json
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'state.json'
            orch.put(path, {'stage': 'implementing'})
            events = []
            original_sync, original_replace = os.fsync, os.replace

            def sync(fd):
                events.append('sync')
                return original_sync(fd)

            def replace(src, dst):
                self.assertEqual(json.loads(Path(src).read_text(encoding='utf-8')),
                                 {'stage': 'awaiting_lead_review'})
                self.assertEqual(json.loads(Path(dst).read_text(encoding='utf-8')),
                                 {'stage': 'implementing'})
                events.append('replace')
                return original_replace(src, dst)

            with patch.object(os, 'fsync', side_effect=sync), patch.object(os, 'replace', side_effect=replace):
                orch.put(path, {'stage': 'awaiting_lead_review'})
            self.assertEqual(events, ['sync', 'replace'])
            self.assertEqual(json.loads(path.read_text(encoding='utf-8')),
                             {'stage': 'awaiting_lead_review'})

    def test_json_record_sync_failure_preserves_prior_record(self):
        with tempfile.TemporaryDirectory() as td:
            for name in ('state.json', 'verification-reservation.json'):
                with self.subTest(name=name):
                    path = Path(td) / name
                    orch.put(path, {'revision': 1})
                    prior = path.read_bytes()
                    with patch.object(os, 'fsync', side_effect=OSError('simulated disk sync failure')):
                        with self.assertRaises(OSError):
                            orch.put(path, {'revision': 2})
                    self.assertEqual(path.read_bytes(), prior)
                    self.assertEqual(list(Path(td).glob('.orchestration-*')), [])

    def _crash_fixture(self, root, *, finished=True):
        import time
        from project_layout import project_state
        folder = project_state(root)/'runs'/'power-loss-task'
        state = folder/'state.json'
        reservation = project_state(root)/'local/verification-reservation.json'
        source = root/'app.dart'
        source.write_text('void main() {}', encoding='utf-8')
        attempt = 'a'*32
        owner = {'pid': 999999, 'host': 'fixture'}
        orch.put(folder/'task.json', {'id':folder.name,'goal':'Preserve Flutter work','owner':'builder'})
        orch.put(folder/'build.json', {'status':'done','changed_files':['app.dart'],'questions':[]})
        orch.put(folder/'revision-request.json', {'number':2,'feedback':'prior correction'})
        orch.put(folder/'worker.json', {**owner,'attempt':attempt,'started_at':time.time()-100})
        orch.put(folder/'worker-launch.json', {'attempt':attempt,'launcher':owner})
        if finished:
            receipt = {'stage':'awaiting_lead_review','revision':2,'finished_at':time.time()-50}
            orch.put(folder/'worker-finished.json', receipt)
            orch.put(folder/'worker-attempts'/f'{attempt}-finished.json', receipt)
        orch.put(state, {'stage':'awaiting_acceptance','revision':2,'lead_verified':False})
        return folder, state, reservation, source

    def test_power_loss_recovery_preserves_existing_task_and_invalidates_evidence(self):
        import acceptance_audit
        import runtime_recovery as recovery
        import verification_coordination
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            folder, state, reservation, source = self._crash_fixture(root)
            prior = acceptance_audit.record(folder, 'flutter_tests', {'status':'pass','count':52})
            self.assertEqual(acceptance_audit.current(folder), [prior])
            # Simulate v1.7.7 records: no backups available.
            original = source.read_bytes()
            state.write_bytes(b'\x00'*48)
            reservation.parent.mkdir(parents=True, exist_ok=True)
            reservation.write_bytes(b'{"token":')
            self.assertEqual(recovery.corruption_status(root)['tasks'],
                             [{'task_id':folder.name,'status':'corrupt'}])
            with self.assertRaisesRegex(ValueError, 'restart Gaston with dev'):
                orch.read_record(state)
            with self.assertRaises(ValueError):
                verification_coordination.active(root)
            with patch.object(recovery.Store, 'assert_idle_for_setup'), patch.object(recovery, 'process_state', return_value='dead'):
                with self.assertRaises(ValueError):
                    recovery.repair_corrupted_records(root, folder.name)
                result = recovery.repair_corrupted_records(root, folder.name, developer_confirmed=True)
                repeat = recovery.repair_corrupted_records(root, folder.name, developer_confirmed=True)
            self.assertTrue(result['recovered'])
            self.assertFalse(repeat['recovered'])
            self.assertEqual(orch.read_record(state)['stage'], 'awaiting_lead_review')
            self.assertEqual(orch.read_record(state)['revision'], 2)
            self.assertFalse(orch.read_record(state)['lead_verified'])
            self.assertEqual(orch.read_record(folder/'task.json')['id'], folder.name)
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual((root/result['archive']/'state.json.original').read_bytes(), b'\x00'*48)
            self.assertEqual((root/result['archive']/'verification-reservation.json.original').read_bytes(), b'{"token":')
            self.assertIsNone(verification_coordination.active(root))
            self.assertEqual(acceptance_audit.current(folder), [])
            self.assertEqual(acceptance_audit.read(folder), [prior])
            new = acceptance_audit.record(folder, 'flutter_tests', {'status':'pass','count':52})
            self.assertEqual(acceptance_audit.current(folder), [new])

    def test_normal_dev_recovers_real_corrupt_records_before_opening_provider(self):
        import acceptance_audit
        import eng
        import runtime_recovery as recovery
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            folder, state, reservation, source = self._crash_fixture(root)
            original_source = source.read_bytes()
            prior = acceptance_audit.record(folder, 'flutter_tests', {'status':'pass','count':52})
            state.write_bytes(b'\x00' * 48)
            reservation.parent.mkdir(parents=True, exist_ok=True)
            reservation.write_bytes(b'{"token":')

            def check_before_opening(*args, **kwargs):
                self.assertEqual(orch.read_record(state)['stage'], 'awaiting_lead_review')
                self.assertFalse(orch.read_record(state)['lead_verified'])
                self.assertFalse(reservation.exists())
                self.assertEqual(acceptance_audit.current(folder), [])
                self.assertEqual(acceptance_audit.read(folder), [prior])

            with patch.object(eng, 'ROOT', root), patch.object(eng, 'require_setup_complete'), patch.object(eng, 'load_config', return_value={'preferences': {'reviewer': 'claude'}}), patch.object(eng, 'chat_command', side_effect=check_before_opening) as chat, patch.object(eng.sys.stdin, 'isatty', return_value=True), patch('builtins.input', return_value='yes'), patch.object(recovery.Store, 'assert_idle_for_setup'), patch.object(recovery, 'process_state', return_value='dead'):
                eng.main([])
            chat.assert_called_once_with('claude', role='reviewer')
            self.assertEqual(source.read_bytes(), original_source)
            archives = list((folder/'crash-recovery').glob('*/state.json.original'))
            self.assertEqual(len(archives), 1)
            self.assertEqual(archives[0].read_bytes(), b'\x00' * 48)
            self.assertEqual((archives[0].parent/'verification-reservation.json.original').read_bytes(), b'{"token":')

    def test_corrupted_state_without_completion_cannot_replay_done_build(self):
        import runtime_recovery as recovery
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            folder, state, reservation, _ = self._crash_fixture(root, finished=False)
            state.write_bytes(b'')
            with patch.object(recovery.Store, 'assert_idle_for_setup'), patch.object(recovery, 'process_state', return_value='dead'):
                result = recovery.repair_corrupted_records(root, folder.name, developer_confirmed=True)
            self.assertEqual(result['task_stage'], 'blocked')
            self.assertTrue(orch.read_record(state)['resumable'])
            self.assertTrue(orch.read_record(folder/'build.json')['interrupted'])
            self.assertEqual(orch.read_record(folder/'build.json')['status'], 'blocked')

    def test_corrupt_recovery_refuses_live_or_unknown_owners(self):
        import runtime_recovery as recovery
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            folder, state, reservation, _ = self._crash_fixture(root)
            state.write_bytes(b'[')
            for owner in ('live', 'unknown'):
                with self.subTest(owner=owner), patch.object(recovery.Store, 'assert_idle_for_setup'), patch.object(recovery, 'process_state', return_value=owner):
                    with self.assertRaisesRegex(ValueError, 'runtime owner'):
                        recovery.repair_corrupted_records(root, folder.name, developer_confirmed=True)
                    self.assertEqual(state.read_bytes(), b'[')
                    self.assertFalse((folder/'crash-recovery').exists())

    def test_critical_backup_never_overwritten_by_corrupt_primary(self):
        import json
        from project_layout import project_state
        with tempfile.TemporaryDirectory() as td:
            state = project_state(Path(td))/'runs'/'existing-task'/'state.json'
            orch.put(state, {'stage':'implementing','revision':1})
            orch.put(state, {'stage':'awaiting_lead_review','revision':1})
            backup = state.with_name('.state.json.last-good')
            prior = backup.read_bytes()
            self.assertEqual(json.loads(prior)['stage'], 'implementing')
            state.unlink()
            with self.assertRaises(ValueError):
                orch.put(state, {'stage':'awaiting_lead_review','revision':1})
            self.assertFalse(state.exists())
            self.assertEqual(backup.read_bytes(), prior)
            for raw in (b'', b'[]', b'{}', b'{"stage":', b'\x00'*8):
                with self.subTest(raw=raw):
                    state.write_bytes(raw)
                    with self.assertRaises(ValueError):
                        orch.put(state, {'stage':'awaiting_lead_review','revision':1})
                    self.assertEqual(state.read_bytes(), raw)
                    self.assertEqual(backup.read_bytes(), prior)

    def test_recovery_never_restores_stale_accepted_backup(self):
        import runtime_recovery as recovery
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            folder, state, reservation, _ = self._crash_fixture(root)
            orch.put(state, {'stage':'ready_for_human_release_review','revision':2,'lead_verified':True})
            orch.put(state, {'stage':'awaiting_acceptance','revision':2,'lead_verified':False})
            backup = state.with_name('.state.json.last-good')
            self.assertTrue(orch.read_record(backup)['lead_verified'])
            state.write_bytes(b'bad json')
            with patch.object(recovery.Store, 'assert_idle_for_setup'), patch.object(recovery, 'process_state', return_value='dead'):
                result = recovery.repair_corrupted_records(root, folder.name, developer_confirmed=True)
            self.assertEqual(result['task_stage'], 'awaiting_lead_review')
            self.assertFalse(orch.read_record(state)['lead_verified'])

    def test_corrupt_reservation_with_valid_accepted_state_requires_fresh_acceptance(self):
        import acceptance_audit
        import runtime_recovery as recovery
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            folder, state, reservation, _ = self._crash_fixture(root)
            orch.put(state, {'stage':'ready_for_human_release_review','revision':2,
                             'lead_verified':True,'acceptance':{'status':'pass'}})
            prior = acceptance_audit.record(folder, 'flutter_tests', {'status':'pass'})
            reservation.parent.mkdir(parents=True, exist_ok=True)
            reservation.write_bytes(b'\x00'*16)
            with patch.object(recovery.Store, 'assert_idle_for_setup'), patch.object(recovery, 'process_state', return_value='dead'):
                result = recovery.repair_corrupted_records(root, folder.name, developer_confirmed=True)
            self.assertEqual(result['task_stage'], 'awaiting_lead_review')
            restored = orch.read_record(state)
            self.assertFalse(restored['lead_verified'])
            self.assertNotIn('acceptance', restored)
            self.assertEqual(acceptance_audit.current(folder), [])
            self.assertEqual(acceptance_audit.read(folder), [prior])
            self.assertFalse(reservation.exists())

    def test_gaston_runtime_state_is_excluded_from_application_scope(self):
        from project_layout import project_state

        with tempfile.TemporaryDirectory(prefix='gaston scope exclusion ') as td:
            root = Path(td).resolve()
            def git(*args):
                result = subprocess.run(['git', *args], cwd=root, capture_output=True,
                                        text=True, timeout=20)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                return result.stdout.strip()

            git('init', '-q')
            git('config', 'user.name', 'Gaston scope test')
            git('config', 'user.email', 'gaston-scope@example.invalid')
            app = root / 'backend' / 'src' / 'Payment.java'
            app.parent.mkdir(parents=True)
            app.write_text('class Payment {}\n', encoding='utf-8')
            runtime = root / '.gaston'
            runtime.mkdir()
            tracked_runtime = runtime / 'tracked-state.json'
            tracked_runtime.write_text('{"state":"initial"}\n', encoding='utf-8')
            git('add', '--all')
            git('commit', '-m', 'fixture baseline')

            baseline_fingerprint = workspace_git.fingerprint(root)
            tracked_runtime.write_text('{"state":"updated"}\n', encoding='utf-8')
            task_runtime = runtime / 'runs' / 'delegated-task'
            task_runtime.mkdir(parents=True)
            for index in range(12):
                (task_runtime / f'internal-{index:02d}.json').write_text(
                    '{"internal":true}\n', encoding='utf-8')

            self.assertEqual(workspace_git.existing_changes(root), {})
            self.assertEqual(workspace_git.changed_paths(root), [])
            self.assertTrue(workspace_git.clean(root))
            self.assertEqual(workspace_git.fingerprint(root), baseline_fingerprint)
            diff, manifest = workspace_git.review_evidence(root)
            self.assertNotIn('.gaston', diff)
            self.assertNotIn('.gaston', manifest)

            app.write_text('class Payment { int amount = 1; }\n', encoding='utf-8')
            self.assertEqual(list(workspace_git.existing_changes(root)), ['backend/src/Payment.java'])
            self.assertEqual(workspace_git.changed_paths(root), ['backend/src/Payment.java'])
            self.assertFalse(workspace_git.clean(root))

            folder = project_state(root) / 'runs' / 'scope-filter-task'
            folder.mkdir(parents=True)
            orch.put(folder / 'worker.json', {'attempt': 'a' * 32, 'started_at': 1})
            internal = '.gaston/runs/delegated-task/internal-00.json'
            after = {internal: 'internal-hash', 'backend/src/Payment.java': 'app-hash'}
            observation = orch.scope_observation(
                root, folder, {}, after, ['backend/src/Payment.java'], [internal])
            self.assertEqual(observation['reported_outside_scope'], [])
            self.assertEqual(observation['observed_outside_scope'], [])
            self.assertEqual(observation['pending_paths'], [])

            after['backend/src/Other.java'] = 'genuine-outside-change'
            observation = orch.scope_observation(
                root, folder, {}, after, ['backend/src/Payment.java'], [internal])
            self.assertEqual(observation['observed_outside_scope'], ['backend/src/Other.java'])
            self.assertEqual(observation['pending_paths'], ['backend/src/Other.java'])

    def test_legacy_scope_blocker_auto_clears_only_reserved_gaston_paths(self):
        import json
        import verification_mcp as vm
        from project_layout import project_state

        with tempfile.TemporaryDirectory(prefix='gaston legacy scope repair ') as td:
            root=Path(td).resolve()
            tasks=project_state(root)/'runs'
            tasks.mkdir(parents=True)
            private=[f'.gaston/runs/old-task/internal-{i:02d}.json' for i in range(12)]
            app='backend/src/Payment.java'

            def make_task(task_id,pending):
                folder=tasks/task_id
                folder.mkdir()
                question='Scope reconciliation needed: '+', '.join(pending)
                orch.put(folder/'task.json',{'owner':'builder','write_scope':[app]})
                orch.put(folder/'worker.json',{'attempt':'a'*32,'started_at':1})
                orch.put(folder/'worker-finished.json',{'finished_at':2})
                orch.put(folder/'state.json',{'stage':'needs_lead_decision','questions':[question]})
                orch.put(folder/'build.json',{
                    'status':'blocked','questions':[question],'changed_files':[app,*private],
                    'revision_changed_files':[app,*private],
                    'scope_review_required':pending,'out_of_scope_reported':pending,
                    'scope_prior_status':'done','scope_prior_questions':[],
                    'scope_question':question})
                orch.put(folder/'scope-observation.json',{
                    'observed_outside_scope':pending,'reported_outside_scope':pending,
                    'pending_paths':pending,'matching_lead_ledger':[]})
                return folder

            old_root=vm.ROOT
            vm.ROOT=root
            try:
                folder=make_task('scope-filter-legacy',private)
                self.assertEqual(vm._task_folder('scope-filter-legacy'),folder)
                build=orch.read_record(folder/'build.json')
                state=orch.read_record(folder/'state.json')
                self.assertEqual(build['scope_review_required'],[])
                self.assertEqual(build['out_of_scope_reported'],[])
                self.assertEqual(build['changed_files'],[app])
                self.assertEqual(build['revision_changed_files'],[app])
                self.assertEqual(build['status'],'done')
                self.assertEqual(build['questions'],[])
                self.assertEqual(state['stage'],'awaiting_lead_review')
                self.assertFalse(state.get('lead_verified',False))
                audit=orch.read_record(folder/'scope-normalization.json')
                self.assertEqual(set(audit['events'][-1]['removed_paths']),set(private))

                real_outside='backend/src/Other.java'
                mixed=make_task('scope-filter-mixed',private+[real_outside])
                self.assertEqual(vm._task_folder('scope-filter-mixed'),mixed)
                build=orch.read_record(mixed/'build.json')
                state=orch.read_record(mixed/'state.json')
                self.assertEqual(build['scope_review_required'],[real_outside])
                self.assertEqual(build['out_of_scope_reported'],[real_outside])
                self.assertEqual(build['changed_files'],[app])
                self.assertEqual(build['status'],'blocked')
                self.assertEqual(state['stage'],'needs_lead_decision')
                self.assertEqual(build['scope_question'],'Scope reconciliation needed: '+real_outside)

                stale=make_task('scope-filter-stale-worker',private)
                orch.put(stale/'worker.json',{'attempt':'a'*32,'started_at':10})
                orch.put(stale/'worker-finished.json',{'finished_at':2})
                self.assertEqual(vm._task_folder('scope-filter-stale-worker'),stale)
                self.assertEqual(orch.read_record(stale/'build.json')['scope_review_required'],private)
                self.assertEqual(orch.read_record(stale/'state.json')['stage'],'needs_lead_decision')
            finally:
                vm.ROOT=old_root

    @unittest.skipUnless(os.name == 'nt', 'Windows venv redirector integration')
    def test_real_venv_worker_claims_reserved_launcher_pid(self):
        import json
        import socket
        import time
        import venv
        import orchestration as orch
        import runtime_recovery as recovery
        from project_layout import project_state
        from session_store import process_identity

        with tempfile.TemporaryDirectory(prefix='gaston worker claim ') as td:
            root = Path(td).resolve()
            env_dir = root / 'bootstrap'
            venv.EnvBuilder(with_pip=False, system_site_packages=True).create(env_dir)
            python = env_dir / 'Scripts/python.exe'
            folder = project_state(root) / 'runs' / 'venv-worker-claim'
            folder.mkdir(parents=True)
            attempt = 'a' * 32
            started = time.time()
            orch.put(folder / 'state.json', {'stage': 'queued_for_builder'})
            orch.put(folder / 'worker-launch.json', {
                'attempt': attempt, 'started_at': started,
                'launcher': {'pid': os.getpid(), 'host': socket.gethostname(),
                             **process_identity(os.getpid())},
            })
            script = (
                "import sys, os, json; from pathlib import Path; "
                "sys.path.insert(0, sys.argv[1]); import runtime_recovery as r; "
                "ok=r.claim_worker(Path(sys.argv[2]), Path(sys.argv[3]), sys.argv[4]); "
                "print(json.dumps(dict(ok=ok,pid=os.getpid(),parent=os.getppid()))); "
                "sys.exit(0 if ok else 1)"
            )
            with orch.mutation_guard(root):
                proc = subprocess.Popen(
                    [str(python), '-c', script, str(ROOT / '.agentic'),
                     str(root), str(folder), attempt],
                    cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, **pc.popen_kwargs()
                )
                try:
                    identity = process_identity(proc.pid)
                    self.assertTrue(identity.get('start_ticks'), identity)
                    orch.put(folder / 'worker.json', {
                        'pid': proc.pid, 'attempt': attempt, 'started_at': started,
                        'host': socket.gethostname(), **identity,
                    })
                except BaseException:
                    proc.kill()
                    proc.communicate()
                    raise
            try:
                stdout, stderr = proc.communicate(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                raise
            self.assertEqual(proc.returncode, 0, stdout + stderr)
            result = json.loads(stdout.strip().splitlines()[-1])
            self.assertTrue(result['ok'])
            self.assertIn(proc.pid, (result['pid'], result['parent']))
            claimed = orch.read_record(folder / 'worker.json')
            self.assertEqual(claimed['pid'], result['pid'])
            self.assertEqual(claimed['attempt'], attempt)
            self.assertTrue(claimed['claimed_at'])
            # A separate process may not take over the already-claimed attempt.
            self.assertFalse(recovery.claim_worker(root, folder, attempt))

    def test_dead_unclaimed_worker_does_not_wait_for_live_lead(self):
        import time
        import task_runtime
        started = time.time() - task_runtime.WORKER_STARTUP_GRACE_SECONDS - 1
        worker = {'pid': 4321, 'attempt': 'a'*32, 'started_at': started,
                  'start_ticks': '12345'}
        launch = {'attempt': 'a'*32, 'started_at': started, 'launcher': {'pid': 1234}}
        state = {'stage': 'queued_for_builder', 'queued_at': started}
        with patch('session_store.process_state', side_effect=lambda record:
                   'dead' if record.get('pid') == 4321 else 'live'):
            self.assertEqual(task_runtime.worker_ownership(state, worker, launch),
                             ('dead', True))
            worker['started_at'] = time.time()
            self.assertEqual(task_runtime.worker_ownership(state, worker, launch),
                             ('live', True))

    def test_windows_certificate_error_retries_with_native_transport_only(self):
        import ssl
        from urllib.error import URLError
        import updater
        url = 'https://api.github.com/repos/publisher/gaston/releases/latest'
        error = URLError(ssl.SSLCertVerificationError(1, 'issuer unavailable'))
        with patch.object(updater, 'build_opener') as opener, \
             patch.object(updater, '_download_windows_native', return_value=b'ok') as native:
            opener.return_value.open.side_effect = error
            with patch.object(updater.os, 'name', 'nt'):
                self.assertEqual(updater._download(url, 16), b'ok')
            native.assert_called_once_with(url, 16)
            native.reset_mock()
            with patch.object(updater.os, 'name', 'posix'):
                with self.assertRaises(updater.UpdateError):
                    updater._download(url, 16)
            native.assert_not_called()
        with patch.object(updater, 'build_opener') as opener, \
             patch.object(updater, '_download_windows_native') as native:
            opener.return_value.open.side_effect = URLError('offline')
            with patch.object(updater.os, 'name', 'nt'):
                with self.assertRaises(updater.UpdateError):
                    updater._download(url, 16)
            native.assert_not_called()

    def test_windows_native_transport_validates_redirects_and_limits(self):
        import updater
        from types import SimpleNamespace
        url = 'https://api.github.com/repos/publisher/gaston/zipball/abc'
        redirect = 'https://codeload.github.com/publisher/gaston/legacy.zip/abc'
        calls = []
        def run(args, **kwargs):
            calls.append(args)
            self.assertEqual(args[1], '--disable')
            self.assertIn('--max-filesize', args)
            self.assertIn('=https', args)
            self.assertNotIn('--insecure', args)
            self.assertNotIn('--location', args)
            self.assertNotIn('--cacert', args)
            self.assertNotIn('CURL_CA_BUNDLE', kwargs['env'])
            body = Path(args[args.index('--output') + 1])
            if args[-1] == url:
                body.write_bytes(b'')
                return SimpleNamespace(returncode=0, stdout=('302\r\n' + redirect).encode())
            self.assertEqual(args[-1], redirect)
            body.write_bytes(b'archive')
            return SimpleNamespace(returncode=0, stdout=b'200\r\n')

        with patch.object(updater, '_windows_system_curl', return_value=Path('system-curl.exe')), \
             patch.object(updater.subprocess, 'run', side_effect=run), \
             patch.dict(os.environ, {'CURL_CA_BUNDLE': 'untrusted.pem'}):
            self.assertEqual(updater._download_windows_native(url, 20), b'archive')
            self.assertEqual(len(calls), 2)
            calls.clear()
            redirect = 'https://evil.example/archive'
            with self.assertRaises(updater.UpdateError):
                updater._download_windows_native(url, 20)
            self.assertEqual(len(calls), 1)
            redirect = 'http://codeload.github.com/archive'
            with self.assertRaises(updater.UpdateError):
                updater._download_windows_native(url, 20)
            redirect = 'https://codeload.github.com/publisher/gaston/legacy.zip/abc'
            with self.assertRaisesRegex(updater.UpdateError, 'size limit'):
                updater._download_windows_native(url, 3)
        with patch.object(updater, '_windows_system_curl', return_value=Path('system-curl.exe')), \
             patch.object(updater.subprocess, 'run',
                          return_value=SimpleNamespace(returncode=60, stdout=b'')) as run:
            with self.assertRaisesRegex(updater.UpdateError, 'curl exit 60'):
                updater._download_windows_native(url, 20)
            self.assertEqual(run.call_count, 1)

    def test_windows_curl_write_out_parser_accepts_lf_and_crlf(self):
        import updater
        url = 'https://codeload.github.com/publisher/gaston/legacy.zip/abc'
        for sep in (b'\n', b'\r\n'):
            self.assertEqual(updater._parse_windows_http_response(b'200' + sep), (200, ''))
            self.assertEqual(updater._parse_windows_http_response(b'302' + sep + url.encode()),
                             (302, url))
        for bad in (b'200', b'20\n', b'200\r\r\n', b'200\n\xff'):
            with self.assertRaises(updater.UpdateError):
                updater._parse_windows_http_response(bad)
        _, bad_url = updater._parse_windows_http_response(b'302\r\n' + url.encode() + b'\r\n')
        with self.assertRaises(updater.UpdateError):
            updater._github_download_url(bad_url)

    @unittest.skipUnless(os.name == 'nt', 'Actual Windows curl write-out bytes')
    def test_windows_system_curl_write_out_against_local_http_fixture(self):
        import updater
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from threading import Thread

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path == '/redirect':
                    self.send_response(302)
                    self.send_header('Location', '/ok')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                else:
                    self.send_response(200)
                    self.send_header('Content-Length', '2')
                    self.end_headers()
                    self.wfile.write(b'ok')
            def log_message(self, *_args):
                pass

        with HTTPServer(('127.0.0.1', 0), Handler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                base = 'http://127.0.0.1:' + str(server.server_port)
                for path, expected in (('/ok', (200, '')), ('/redirect', (302, base + '/ok'))):
                    result = subprocess.run(
                        [str(updater._windows_system_curl()), '--disable', '--silent',
                         '--show-error', '--noproxy', '*', '--output', os.devnull,
                         '--write-out', '%{http_code}\n%{redirect_url}', base + path],
                        capture_output=True, timeout=10, check=True)
                    self.assertEqual(updater._parse_windows_http_response(result.stdout),
                                     expected, repr(result.stdout))
            finally:
                server.shutdown()
                thread.join(timeout=5)

    @unittest.skipUnless(os.name == 'nt', 'Windows system HTTPS executable')
    def test_windows_system_curl_is_native_tls_client(self):
        import updater
        curl = updater._windows_system_curl()
        self.assertTrue(curl.is_absolute())
        result = subprocess.run([str(curl), '--disable', '--version'],
                                capture_output=True, text=True, timeout=10, check=True)
        self.assertIn('Schannel', result.stdout)
        self.assertIn('https', result.stdout.lower())

    def test_flutter_fvm_pin_precedes_path_and_missing_pin_blocks(self):
        import json
        with tempfile.TemporaryDirectory(prefix='gaston fvm fixture ') as td:
            root = Path(td).resolve()
            app = root / 'workspace' / 'mobile'
            app.mkdir(parents=True)
            cache = root / 'fvm cache'
            binary = 'flutter.bat' if os.name == 'nt' else 'flutter'
            sdk = cache / 'versions' / '3.50.1' / 'bin' / binary
            sdk.parent.mkdir(parents=True)
            sdk.write_text('fixture', encoding='utf-8')
            (app / '.fvmrc').write_text(json.dumps({'flutter': '3.50.1'}))
            with patch.dict(os.environ, {'FVM_CACHE_PATH': str(cache)}), \
                 patch('shutil.which', return_value='wrong-system-flutter') as fallback:
                self.assertEqual(pc.resolve_flutter(app, workspace=root), str(sdk.resolve()))
                fallback.assert_not_called()
                sdk.unlink()
                with self.assertRaisesRegex(FileNotFoundError, '3.50.1'):
                    pc.resolve_flutter(app, workspace=root)
                fallback.assert_not_called()
                (app / '.fvmrc').unlink()
                (app.parent / '.fvmrc').write_text(json.dumps({'flutter': '3.50.1'}))
                with self.assertRaisesRegex(FileNotFoundError, '3.50.1'):
                    pc.resolve_flutter(app, workspace=root)
                (app.parent / '.fvmrc').unlink()
                self.assertEqual(pc.resolve_flutter(app, workspace=root), 'wrong-system-flutter')

    @unittest.skipUnless(os.name == 'nt', 'Native Windows Flutter batch integration')
    def test_windows_mcp_runs_fvm_flutter_batch_for_analyze_test_and_build(self):
        import json
        import verification_mcp as vm
        with tempfile.TemporaryDirectory(prefix='gaston flutter windows ') as td:
            root = Path(td).resolve()
            app = root / 'app'
            app.mkdir()
            cache = root / 'fvm cache'
            sdk = cache / 'versions' / '3.50.1' / 'bin' / 'flutter.bat'
            sdk.parent.mkdir(parents=True)
            sdk.write_text('@echo off\n'
                           'echo SDK=3.50.1\n'
                           'echo ARGS=%*\n'
                           'exit /b 0\n', encoding='ascii')
            (app / '.fvmrc').write_text(json.dumps({'flutter': '3.50.1'}))
            with patch.object(vm, 'ROOT', root), \
                 patch.dict(os.environ, {'FVM_CACHE_PATH': str(cache)}):
                for args in (['analyze'], ['test'], ['build', 'apk', '--debug', '--no-pub']):
                    result = vm.execute(['flutter', *args], cwd=app, timeout=30)
                    self.assertEqual(result['exit_code'], 0, result)
                    self.assertIn('SDK=3.50.1', result['stdout'])
                    self.assertIn('ARGS=' + ' '.join(args), result['stdout'])
                sdk.unlink()
                result = vm.execute(['flutter', 'analyze'], cwd=app)
                self.assertIsNone(result['exit_code'])
                self.assertIn('3.50.1', result['stderr'])

    def test_reconciled_change_paths_merge_native_and_posix_aliases(self):
        import orchestration as orch
        with tempfile.TemporaryDirectory() as td:
            folder = Path(td)
            orch.put(folder / 'lead-edits.json', {'files': {'lib/theme.dart': {}}})
            built = orch.merge_lead_paths(folder, {'changed_files': [
                r'lib\theme.dart', 'lib/theme.dart', r'lib\other.dart']})
            self.assertEqual(built['changed_files'], ['lib/other.dart', 'lib/theme.dart'])
            self.assertEqual(built['lead_changed_files'], ['lib/theme.dart'])

    @unittest.skipIf(os.name == 'nt', 'POSIX process groups')
    def test_denied_group_signal_requires_proof_no_live_members(self):
        import signal
        from unittest.mock import patch
        with patch.object(pc.os, 'killpg', side_effect=PermissionError(1, 'denied')):
            for snapshot, gone in [('123 Z+\n456 S\n', True), ('456 S\n', True),
                                   ('123 S\n', False), ('bad snapshot\n', False)]:
                with patch.object(pc.subprocess, 'run', return_value=subprocess.CompletedProcess(
                        [], 0, stdout=snapshot, stderr='')):
                    if gone:
                        self.assertFalse(pc._signal_owned_group(123, signal.SIGKILL))
                    else:
                        with self.assertRaises(PermissionError):
                            pc._signal_owned_group(123, signal.SIGKILL)
            with patch.object(pc.subprocess, 'run', side_effect=subprocess.TimeoutExpired('ps', 3)):
                with self.assertRaises(PermissionError):
                    pc._signal_owned_group(123, signal.SIGKILL)

    def test_verification_runner_stdin_is_eof_and_preserves_exit_code(self):
        import verification_mcp as vm
        result = vm.execute([sys.executable, '-c',
                             "import sys; print('EOF', sys.stdin.read() == ''); "
                             "print('diagnostic', file=sys.stderr); sys.exit(7)"], timeout=15)
        self.assertEqual(result['exit_code'], 7, result)
        self.assertIn('EOF True', result['stdout'])
        self.assertIn('diagnostic', result['stderr'])

    def test_verification_runner_finishes_when_descendant_inherits_output(self):
        import time
        import verification_mcp as vm
        code = ("import subprocess, sys; "
                "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(90)']); "
                "print(p.pid, flush=True)")
        started = time.monotonic()
        result = vm.execute([sys.executable, '-c', code], timeout=15)
        self.assertEqual(result['exit_code'], 0, result)
        self.assertLess(time.monotonic()-started, 12, result)
        pid = int(result['stdout'].strip())
        if os.name == 'nt':
            self.assertEqual(pc.process_status(pid), 'dead', result)

    def test_verification_runner_timeout_and_cancellation_release_owned_tree(self):
        import time
        from threading import Event, Timer
        import verification_mcp as vm
        code = ("import subprocess, sys, time; "
                "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(90)']); "
                "print(p.pid, flush=True); time.sleep(90)")
        for cancel in (False, True):
            event = Event()
            timer = Timer(3, event.set) if cancel else None
            token = vm._VERIFICATION_CANCEL.set(event)
            try:
                if timer:
                    timer.start()
                started = time.monotonic()
                result = vm.execute([sys.executable, '-c', code], timeout=15 if cancel else 3)
                self.assertIsNone(result['exit_code'], result)
                self.assertEqual(result['reason'], 'cancelled' if cancel else 'timeout', result)
                self.assertLess(time.monotonic()-started, 12, result)
                pid = int(result['stdout'].strip())
                if os.name == 'nt':
                    self.assertEqual(pc.process_status(pid), 'dead', result)
            finally:
                vm._VERIFICATION_CANCEL.reset(token)
                if timer:
                    timer.cancel()
                    timer.join()

    @unittest.skipUnless(os.name == 'nt', 'Windows interrupted verification')
    def test_interrupted_flutter_reservation_requires_positive_cleanup_receipt(self):
        import json
        import time
        import verification_coordination as coordination
        from project_layout import project_state
        with tempfile.TemporaryDirectory(prefix='gaston interrupted check ') as td:
            root = Path(td).resolve()
            marker = root / 'running.json'
            code = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import verification_coordination as c
import platform_compat as p
import verification_mcp as vm
root = Path(sys.argv[2])
mode = sys.argv[3]
vm.ROOT = root
marker = str(root / 'running.json')
child = 'import json,os,time; from pathlib import Path; Path(' + repr(marker) + ').write_text(json.dumps(os.getpid())); time.sleep(90)'
with c.reserve(root, 'flutter_analyze', '.', task_id='flutter-interrupted') as r:
    token = vm._VERIFICATION_JOB.set(r['windows_job'])
    try:
        if mode == 'crash':
            vm.execute([sys._base_executable, '-I', '-c', child], cwd=root, timeout=90)
        else:
            result = vm.execute([sys._base_executable, '-I', '-c', 'pass'], cwd=root, timeout=15)
            assert result['exit_code'] == 0 and result['owned_processes_terminated']
            Path(marker).write_text('0')
            import time; time.sleep(90)
    finally:
        vm._VERIFICATION_JOB.reset(token)
"""
            for mode in ('crash','confirmed'):
                with self.subTest(mode=mode):
                    marker.unlink(missing_ok=True)
                    proc = subprocess.Popen([sys._base_executable, '-I', '-c', code,
                                             str(ROOT / '.agentic'), str(root), mode],
                                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                    try:
                        deadline = time.monotonic() + 20
                        while time.monotonic() < deadline:
                            if marker.is_file() and marker.stat().st_size:
                                break
                            if proc.poll() is not None:
                                break
                            time.sleep(.05)
                        self.assertTrue(marker.is_file(), 'Native verification did not start')
                        child_pid = json.loads(marker.read_text())
                        row = coordination.active(root)
                        self.assertEqual(row['owner_state'], 'live')
                        self.assertEqual(row['windows_cleanup'], 'running' if mode=='crash' else 'confirmed')
                        self.assertFalse(coordination.recover_proven_interruption(root))
                        proc.kill()
                        proc.wait(timeout=10)
                        deadline = time.monotonic() + 10
                        while time.monotonic() < deadline and not pc.windows_verification_job_gone(row['windows_job']):
                            time.sleep(.05)
                        self.assertTrue(pc.windows_verification_job_gone(row['windows_job']))
                        if mode == 'crash':
                            # Even if the name is gone, a hard-killed owner
                            # cannot attest that the process tree drained.
                            self.assertFalse(coordination.recover_proven_interruption(root))
                            self.assertIsNotNone(coordination.active(root))
                            while time.monotonic() < deadline and pc.process_status(child_pid) != 'dead':
                                time.sleep(.05)
                            self.assertEqual(pc.process_status(child_pid), 'dead')
                            coordination.recover_reservation(root, developer_confirmed=True)
                        else:
                            self.assertTrue(coordination.recover_proven_interruption(root))
                        self.assertIsNone(coordination.active(root))
                    finally:
                        if proc.poll() is None:
                            proc.kill()
                        proc.wait(timeout=10)
            archived = list((project_state(root)/'local/interrupted-verifications').glob('*.json'))
            self.assertEqual(len(archived), 2)
            self.assertTrue(all(json.loads(p.read_text())['outcome']=='interrupted_no_acceptance' for p in archived))
            with coordination.reserve(root,'flutter_tests','.') as r:
                self.assertEqual(r['windows_cleanup'],'not_started')
            self.assertIsNone(coordination.active(root))

    @unittest.skipUnless(os.name == 'nt', 'Native Windows Codex npm shim')
    def test_windows_codex_catalog_and_direct_probe_through_real_cmd(self):
        import json
        import model_menu as mm
        with tempfile.TemporaryDirectory(prefix='gaston codex setup ') as td:
            root=Path(td).resolve()
            bin_dir=root/'node bin'
            bin_dir.mkdir()
            shim=bin_dir/'codex.cmd'
            fixture=bin_dir/'fixture.py'
            fixture.write_text(
                "import json,sys\n"
                "args=sys.argv[1:]\n"
                "if args==['debug','models']:\n"
                "    print(json.dumps({'models':[{'slug':'gpt-6.2-sol','supported_reasoning_levels':['high']}, {'slug':'gpt-6.2-luna','supported_reasoning_levels':['low']}]}))\n"
                "else:\n"
                "    expected=['exec','--json','--ephemeral','--skip-git-repo-check','--ignore-user-config','--sandbox','read-only','-c',\"approval_policy='never'\",'--model','gpt-6.2-sol','-c',\"model_reasoning_effort='high'\",'Reply with only GASTON_MODEL_OK. Do not use tools or inspect files.']\n"
                "    if args!=expected or sys.stdin.read()!='':\n"
                "        print('Unexpected args: '+repr(args),file=sys.stderr);sys.exit(23)\n"
                "    print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'GASTON_MODEL_OK'}}))\n"
                "    print(json.dumps({'type':'turn.completed'}))\n",encoding='utf-8')
            shim.write_text('@echo off\n"%GASTON_TEST_PYTHON%" "%~dp0fixture.py" %*\nexit /b %ERRORLEVEL%\n',encoding='ascii')
            with patch.dict(os.environ,{'PATH':str(bin_dir)+os.pathsep+os.environ.get('PATH',''),
                                        'GASTON_TEST_PYTHON':sys._base_executable}):
                mm.codex_catalog_details.cache_clear()
                try:
                    self.assertEqual(mm.codex_catalog_details()['gpt-6.2-sol'],('high',))
                    ok, reason=mm.direct_codex_check('gpt-6.2-sol','high')
                    self.assertTrue(ok,reason)
                finally:
                    mm.codex_catalog_details.cache_clear()

    def test_workspace_discovery_and_explicit_override(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve();(root/'.agentic').mkdir();(root/'.agentic/launcher.py').write_text('# fixture')
            inner=root/'a'/'b';inner.mkdir(parents=True)
            with patch.dict(os.environ,{'GASTON_ROOT':''}):
                self.assertEqual(gaston_cli.workspace(inner),root)
            with patch.dict(os.environ,{'GASTON_ROOT':str(root)}):
                self.assertEqual(gaston_cli.workspace(inner),root)
            with patch.dict(os.environ,{'GASTON_ROOT':str(root/'invalid')}):
                with self.assertRaises(ValueError):gaston_cli.workspace(inner)

    def test_kernel_lock_is_exclusive_and_released(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'lock'
            with pc.file_lock(path):
                with self.assertRaises(BlockingIOError):
                    with pc.file_lock(path,nonblocking=True):pass
            with pc.file_lock(path,nonblocking=True):pass

    def test_lock_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            path=Path(td)/'lock';target=Path(td)/'target';target.write_text('')
            try:path.symlink_to(target)
            except (OSError,NotImplementedError):self.skipTest('Symlink privilege unavailable')
            with self.assertRaises(ValueError):
                with pc.file_lock(path):pass

    def test_workspace_path_normalization_and_scope(self):
        import orchestration as orch
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve()
            (root/'src').mkdir()
            self.assertEqual(orch.relative_path(root,str(root/'src'/'App.py')),'src/App.py')
            self.assertEqual(orch.relative_path(root,'src\\App.py'),'src/App.py')
            self.assertTrue(orch.within('src\\App.py',['src']))
            self.assertFalse(orch.within('src-old/App.py',['src']))
            with self.assertRaises(ValueError):
                orch.relative_path(root,str(root.parent/'outside.py'))
            with self.assertRaises(ValueError):
                orch.relative_path(root,'../outside.py')

    def test_feedback_worker_guard_uses_shared_cross_platform_lock(self):
        import runtime_recovery
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve()
            with runtime_recovery.feedback_worker_guard(root) as first:
                self.assertTrue(first)
                with runtime_recovery.feedback_worker_guard(root) as second:
                    self.assertFalse(second)
            with runtime_recovery.feedback_worker_guard(root) as after:
                self.assertTrue(after)

    def test_claude_windows_hook_command_uses_git_bash_paths_and_round_trips(self):
        import shlex
        import native_hooks
        with patch.object(native_hooks.os, 'name', 'nt'):
            with patch.object(native_hooks.sys, 'executable', r'C:\Program Files\Python\python.exe'):
                command = native_hooks.hook_def(
                    'claude', 'SessionStart',
                    r'C:\Users\Dev User\Gaston\native_hooks.py')['command']
                args = shlex.split(command)
                self.assertEqual(args, [
                    '/c/Program Files/Python/python.exe',
                    '/c/Users/Dev User/Gaston/native_hooks.py',
                    'claude'
                ])
                parsed = native_hooks._hook_command_args(command, 'claude')
                self.assertEqual(parsed, [
                    r'C:\Program Files\Python\python.exe',
                    r'C:\Users\Dev User\Gaston\native_hooks.py',
                    'claude'
                ])

                # v1.6.8 and earlier stored native Windows paths in Claude
                # Bash hooks. POSIX shlex removes their backslashes.
                legacy = (
                    r'C:\Users\LENOVO.local\share\gaston\bootstrap\Scripts\python.exe '
                    r'C:\Users\LENOVO.local\share\gaston\versions\v1.6.8\gaston_engine\native_hooks.py claude'
                )
                self.assertEqual(native_hooks._hook_command_args(legacy, 'claude'), [
                    r'C:\Users\LENOVO.local\share\gaston\bootstrap\Scripts\python.exe',
                    r'C:\Users\LENOVO.local\share\gaston\versions\v1.6.8\gaston_engine\native_hooks.py',
                    'claude'
                ])
                quoted_legacy = (
                    r'"C:\Program Files\Gaston\bootstrap\Scripts\python.exe" '
                    r'"C:\Program Files\Gaston\versions\v1.6.8\gaston_engine\native_hooks.py" claude'
                )
                self.assertEqual(native_hooks._hook_command_args(quoted_legacy, 'claude'), [
                    r'C:\Program Files\Gaston\bootstrap\Scripts\python.exe',
                    r'C:\Program Files\Gaston\versions\v1.6.8\gaston_engine\native_hooks.py',
                    'claude'
                ])


    @unittest.skipUnless(os.name == 'nt', 'Windows-only end-to-end hook repair')
    def test_central_refresh_repairs_legacy_v168_windows_claude_hooks(self):
        import json
        import native_hooks

        with tempfile.TemporaryDirectory(prefix='gaston hook refresh ') as td:
            root = Path(td).resolve()
            global_home = root / 'global'
            versions = global_home / 'versions'
            old = versions / 'v1.6.8' / 'gaston_engine' / 'native_hooks.py'
            current = versions / 'v1.6.12' / 'gaston_engine' / 'native_hooks.py'
            base = global_home / 'bootstrap' / 'Lib' / 'site-packages' / 'gaston_engine' / 'native_hooks.py'
            python = global_home / 'bootstrap' / 'Scripts' / 'python.exe'
            for path in (old, current, base):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('# fixture', encoding='utf-8')

            config = root / '.claude' / 'settings.local.json'
            config.parent.mkdir(parents=True)
            events = ('SessionStart', 'SessionEnd', 'PreToolUse', 'Stop')
            legacy_command = subprocess.list2cmdline([str(python), str(old), 'claude'])
            config.write_text(json.dumps({
                'hooks': {
                    event: [{'hooks': [{
                        'type': 'command', 'command': legacy_command, 'timeout': 10
                    }]}] for event in events
                }
            }), encoding='utf-8')

            class Distribution:
                def locate_file(self, name):
                    if name != 'gaston_engine/native_hooks.py':
                        raise AssertionError(name)
                    return base

            with (
                patch.object(native_hooks, 'central_mode', return_value=True),
                patch.object(native_hooks, 'runtime_script', return_value=current),
                patch('central_update.home', return_value=global_home),
                patch('importlib.metadata.distribution', return_value=Distribution()),
                patch.object(native_hooks.sys, 'executable', str(python)),
            ):
                refreshed = native_hooks.refresh_central_provider_hooks(root)

            self.assertEqual(refreshed, {'claude': True, 'codex': False})
            repaired = json.loads(config.read_text(encoding='utf-8'))['hooks']
            for event in events:
                command = repaired[event][0]['hooks'][0]['command']
                self.assertEqual(
                    native_hooks._hook_command_args(command, 'claude'),
                    [str(python), str(current), 'claude']
                )
                self.assertNotIn('C:', command)

    def test_windows_cmd_shim_uses_argument_array(self):
        import base64
        import json
        with patch.object(pc,'WINDOWS',True), patch('shutil.which',side_effect=lambda name: {
            r'C:\\Program Files\\nodejs\\codex.cmd':r'C:\\Program Files\\nodejs\\codex.cmd',
            'powershell.exe':r'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe'
        }.get(name)):
            args=[r'C:\\Program Files\\nodejs\\codex.cmd','exec','--model','model with spaces',r'C:\\work\\file.ts']
            command,env,wrapped=pc.prepare_subprocess(args,{'PATH':r'C:\\Windows'})
        self.assertTrue(wrapped)
        self.assertEqual(json.loads(base64.b64decode(env['GASTON_WINDOWS_BATCH_ARGS']).decode()),args)
        script=base64.b64decode(command[-1]).decode('utf-16le')
        self.assertIn('& $exe @cliArgs',script)
        self.assertNotIn('model with spaces',script)
        self.assertNotIn('GASTON_WINDOWS_BATCH_ARGS', {k for k in env if k != 'GASTON_WINDOWS_BATCH_ARGS'})

    @unittest.skipUnless(os.name == 'nt', 'Windows-only .cmd execution test')
    def test_windows_cmd_shim_executes_real_batch_file(self):
        with tempfile.TemporaryDirectory(prefix='gaston cmd ') as td:
            folder=Path(td)/'Program Files'/'Codex'
            folder.mkdir(parents=True)
            executable=folder/'codex.cmd'
            executable.write_text(
                '@echo off\r\n'
                'echo ARG1=%~1\r\n'
                'echo ARG2=%~2\r\n'
                'echo ARG3=%~3\r\n'
                'echo ARG4=%~4\r\n'
                'exit /b 23\r\n',
                encoding='utf-8')
            target=Path(td)/'project with spaces'/'source file.ts'
            args=[str(executable),'exec','--model','model with spaces',str(target)]
            command,child_env,wrapped=pc.prepare_subprocess(args,dict(os.environ))
            self.assertTrue(wrapped)
            result=subprocess.run(command,env=child_env,text=True,capture_output=True,timeout=30)
            self.assertEqual(result.returncode,23,result.stdout+'\\n'+result.stderr)
            self.assertIn('ARG1=exec',result.stdout)
            self.assertIn('ARG2=--model',result.stdout)
            self.assertIn('ARG3=model with spaces',result.stdout)
            self.assertIn('ARG4='+str(target),result.stdout)

    def test_hook_parent_file_conflict_preserves_entry_and_preflights_both_providers(self):
        import native_hooks as hooks
        for provider in ('codex', 'claude'):
            with self.subTest(provider=provider), tempfile.TemporaryDirectory() as td:
                root=Path(td).resolve()
                script=root/'native_hooks.py'
                obstructed=root/('.'+provider)
                obstructed.write_bytes(b'')
                other=root/('.claude' if provider=='codex' else '.codex')
                with patch.object(hooks,'ROOT',root), \
                     patch.object(hooks,'selected_providers',return_value={'codex','claude'}), \
                     patch.object(hooks,'central_mode',return_value=True), \
                     patch.object(hooks,'runtime_script',return_value=script):
                    issues=hooks.hook_configuration_issues(root)
                    self.assertTrue(any(f'{provider}: .{provider} exists but is not a directory' in issue
                                        for issue in issues),issues)
                    with self.assertRaisesRegex(ValueError,'exists but is not a directory'):
                        hooks.install_native_hooks(root,approve=True)
                    self.assertEqual(obstructed.read_bytes(),b'')
                    self.assertFalse(other.exists())
                    backup=root/('.'+provider+'.backup')
                    obstructed.rename(backup)
                    self.assertTrue(hooks.install_native_hooks(root,approve=True))
                    self.assertTrue(hooks.installed(root))
                    self.assertEqual(backup.read_bytes(),b'')

    def test_hook_readiness_identifies_provider_and_event_without_command_disclosure(self):
        import json
        import native_hooks as hooks
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve()
            script=root/'native_hooks.py'
            path=root/'.claude/settings.local.json'
            with patch.object(hooks,'selected_providers',return_value={'claude'}), \
                 patch.object(hooks,'central_mode',return_value=True), \
                 patch.object(hooks,'runtime_script',return_value=script):
                self.assertEqual(hooks.hook_configuration_issues(root),
                                 ['claude: missing .claude/settings.local.json'])
                path.parent.mkdir()
                path.write_text('invalid JSON',encoding='utf-8')
                self.assertIn('unreadable or invalid',hooks.hook_configuration_issues(root)[0])
                self.assertFalse(hooks.installed(root))
                declared={event:[{'hooks':[hooks.hook_def('claude',event,str(script))]}]
                          for event in ('SessionStart','SessionEnd','Stop')}
                declared['PreToolUse']=[{'hooks':[{'type':'command','command':'unrelated-private-value'}]}]
                path.write_text(json.dumps({'hooks':declared}),encoding='utf-8')
                issues=hooks.hook_configuration_issues(root)
                self.assertEqual(len(issues),1)
                self.assertIn('claude:',issues[0])
                self.assertIn('PreToolUse',issues[0])
                self.assertNotIn('unrelated-private-value',issues[0])
                self.assertFalse(hooks.installed(root))
                declared['PreToolUse'][0]['hooks'].append(hooks.hook_def('claude','PreToolUse',str(script)))
                path.write_text(json.dumps({'hooks':declared}),encoding='utf-8')
                self.assertEqual(hooks.hook_configuration_issues(root),[])
                self.assertTrue(hooks.installed(root))

    def test_central_hook_refresh_repairs_missing_old_version_paths(self):
        import json
        import native_hooks

        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve()
            global_home=root/'global'
            versions=global_home/'versions'
            current=versions/'v1.6.8'/'gaston_engine'/'native_hooks.py'
            current.parent.mkdir(parents=True)
            current.write_text('# current hook',encoding='utf-8')
            old=versions/'v1.6.4'/'gaston_engine'/'native_hooks.py'
            base=root/'venv'/'Lib'/'site-packages'/'gaston_engine'/'native_hooks.py'
            base.parent.mkdir(parents=True)
            base.write_text('# base hook',encoding='utf-8')

            class Distribution:
                def locate_file(self,name):
                    return base

            events=('SessionStart','SessionEnd','PreToolUse','Stop')
            configs={}
            for provider,relative in (
                ('claude',Path('.claude')/'settings.local.json'),
                ('codex',Path('.codex')/'hooks.json')):
                path=root/relative
                path.parent.mkdir(parents=True)
                event_hooks={
                    event:[{'hooks':[native_hooks.hook_def(provider,event,str(old))]}]
                    for event in events
                }
                event_hooks['SessionStart'].append({
                    'hooks':[{'type':'command','command':'unrelated-provider-hook'}]
                })
                path.write_text(json.dumps({'hooks':event_hooks},indent=2),encoding='utf-8')
                configs[provider]=path

            with (
                patch.object(native_hooks,'central_mode',return_value=True),
                patch.object(native_hooks,'runtime_script',return_value=current),
                patch('central_update.home',return_value=global_home),
                patch('importlib.metadata.distribution',return_value=Distribution()),
            ):
                refreshed=native_hooks.refresh_central_provider_hooks(root)

            self.assertEqual(refreshed,{'claude':True,'codex':True})
            for provider,path in configs.items():
                data=json.loads(path.read_text(encoding='utf-8'))
                for event in events:
                    commands=[
                        hook['command']
                        for group in data['hooks'][event]
                        for hook in group.get('hooks',[])
                        if hook.get('type')=='command'
                    ]
                    managed=[command for command in commands
                             if (lambda args: len(args)==3 and args[-1]==provider)(
                                 native_hooks._hook_command_args(command,provider))]
                    self.assertEqual(len(managed),1,(provider,event,commands))
                    self.assertEqual(
                        Path(native_hooks._hook_command_args(managed[0],provider)[1]),
                        current
                    )
                self.assertIn('unrelated-provider-hook',[
                    hook.get('command')
                    for group in data['hooks']['SessionStart']
                    for hook in group.get('hooks',[])
                ])
            self.assertFalse(old.exists())

    def test_subprocess_lifecycle(self):
        with subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)'],
                              **pc.popen_kwargs()) as child:
            pc.stop_owned(child,isolated_group=True,grace_seconds=.1)
            self.assertIsNotNone(child.poll())


    def test_windows_orphaned_provider_child_is_detected_from_retained_parent_pid(self):
        import sys
        import types
        import session_store

        class NoSuchProcess(Exception): pass
        class AccessDenied(Exception): pass
        class ZombieProcess(Exception): pass
        class Error(Exception): pass

        class Candidate:
            def __init__(self, info): self.info=info; self.pid=info['pid']
        class Process:
            def __init__(self,pid):
                if pid==100: raise NoSuchProcess()
                self.pid=pid
            def create_time(self): return 200.0
            def ppid(self): return 1

        fake=types.SimpleNamespace(
            NoSuchProcess=NoSuchProcess,AccessDenied=AccessDenied,
            ZombieProcess=ZombieProcess,Error=Error,Process=Process,
            process_iter=lambda fields:[Candidate({'pid':200,'create_time':201.0,'ppid':100})]
        )
        with patch.object(session_store,'WINDOWS',True), patch.object(pc,'WINDOWS',True), patch.dict(sys.modules,{'psutil':fake}):
            self.assertTrue(session_store.provider_child_active({
                'pid':100,'start_ticks':str(200_000_000),'isolated_group':True
            }))

    def test_windows_orphan_detection_fails_closed_when_ancestry_is_inaccessible(self):
        import sys
        import types
        import session_store

        class NoSuchProcess(Exception): pass
        class AccessDenied(Exception): pass
        class ZombieProcess(Exception): pass
        class Error(Exception): pass

        class Candidate:
            pid=200
            info={'pid':200,'create_time':201.0,'ppid':300}
        class Process:
            def __init__(self,pid):
                if pid==100: raise NoSuchProcess()
                self.pid=pid
            def create_time(self): return 200.0
            def ppid(self): raise AccessDenied()
        fake=types.SimpleNamespace(
            NoSuchProcess=NoSuchProcess,AccessDenied=AccessDenied,
            ZombieProcess=ZombieProcess,Error=Error,Process=Process,
            process_iter=lambda fields:[Candidate()]
        )
        with patch.object(session_store,'WINDOWS',True), patch.object(pc,'WINDOWS',True), patch.dict(sys.modules,{'psutil':fake}):
            self.assertTrue(session_store.provider_child_active({
                'pid':100,'start_ticks':str(200_000_000),'isolated_group':True
            }))

class ApprovedPublicCLI(unittest.TestCase):
    def test_command_surface(self):
        import contextlib
        import io
        import eng
        output = io.StringIO()
        with contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as exc:
            eng.main(['--help'])
        self.assertEqual(exc.exception.code, 0)
        self.assertIn('{init,sessions,models,uninstall}', output.getvalue())
        self.assertIn('Commands: dev, dev init, dev sessions, dev models, dev uninstall, dev update',
                      ' '.join(output.getvalue().split()))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as exc:
            eng.main(['recover'])
        self.assertEqual(exc.exception.code, 2)

    def test_normal_start_detects_corruption_and_requires_consent(self):
        import eng
        import runtime_recovery as recovery
        bad = {'tasks': [{'task_id': 'affected-task', 'status': 'corrupt'}],
               'reservation': 'corrupt', 'reservation_task_candidates': []}
        clean = {'tasks': [], 'reservation': 'missing', 'reservation_task_candidates': []}
        for tty, reply in ((False, 'yes'), (True, ''), (True, 'no')):
            with self.subTest(tty=tty, reply=reply), patch.object(eng, 'require_setup_complete'), patch.object(eng, 'chat_command') as chat, patch.object(recovery, 'corruption_status', return_value=bad), patch.object(recovery, 'repair_corrupted_records') as repair, patch.object(eng.sys.stdin, 'isatty', return_value=tty), patch('builtins.input', return_value=reply):
                with self.assertRaises(SystemExit):
                    eng.main([])
                repair.assert_not_called()
                chat.assert_not_called()
        with patch.object(eng, 'require_setup_complete'), patch.object(eng, 'load_config', return_value={'preferences': {'reviewer': 'claude'}}), patch.object(eng, 'chat_command') as chat, patch.object(recovery, 'corruption_status', side_effect=[bad, clean]), patch.object(recovery, 'repair_corrupted_records', return_value={'recovered': True, 'archive': 'private/archive'}) as repair, patch.object(eng.sys.stdin, 'isatty', return_value=True), patch('builtins.input', return_value='yes'):
            eng.main([])
        repair.assert_called_once_with(eng.ROOT, 'affected-task', developer_confirmed=True)
        chat.assert_called_once_with('claude', role='reviewer')

    def test_healthy_start_does_not_prompt_or_repair(self):
        import eng
        import runtime_recovery as recovery
        clean = {'tasks': [], 'reservation': 'missing', 'reservation_task_candidates': []}
        with patch.object(eng, 'require_setup_complete'), patch.object(eng, 'load_config', return_value={'preferences': {'reviewer': 'claude'}}), patch.object(eng, 'chat_command') as chat, patch.object(recovery, 'corruption_status', return_value=clean), patch.object(recovery, 'repair_corrupted_records') as repair, patch('builtins.input') as prompt:
            eng.main([])
        repair.assert_not_called()
        prompt.assert_not_called()
        chat.assert_called_once_with('claude', role='reviewer')


if __name__=='__main__':unittest.main()
