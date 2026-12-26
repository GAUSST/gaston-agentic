"""Confirm native Bash visibility, Git discovery and scoped MCP wiring."""
from __future__ import annotations
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import eng
import native_hooks
import lead_git

class NativeLeadTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.repo=self.root/'sample-backend'
        self.repo.mkdir()
        subprocess.run(['git','init','-q'],cwd=self.repo,check=True)

    def test_hook_defers_native_shell_to_provider(self):
        with patch.object(native_hooks,'ROOT',self.root):
            for cmd in ['git -C sample-backend status --short', 'git status | head',
                        'git commit -am test', 'curl https://example.com', 'npm install', 'python3 script.py']:
                self.assertIsNone(native_hooks.block_native_reviewer_tool({'tool_name':'Bash','tool_input':{'command':cmd}}))

    def test_enrolled_claude_project_memory_is_allowed_but_other_hidden_files_are_not(self):
        import os
        import token_intelligence
        sid='12345678-1234-1234-1234-123456789abc'
        config=(self.root/'claude-config').resolve()
        folder=config/'projects'/'native-project'
        memory=folder/'memory';memory.mkdir(parents=True)
        transcript=folder/(sid+'.jsonl')
        transcript.write_text(json.dumps({'sessionId':sid,'cwd':str(self.root)})+'\n')
        target=memory/'MEMORY.md';target.write_text('prior rule')
        event={'session_id':sid,'tool_name':'Edit','tool_input':{'file_path':str(target)}}
        with patch.object(native_hooks,'ROOT',self.root), \
             patch.dict(os.environ,{'CLAUDE_CONFIG_DIR':str(config)}), \
             patch.object(token_intelligence,'_native_file',return_value=transcript):
            self.assertIsNone(native_hooks.block_native_reviewer_tool(event,'claude'))
            with self.assertRaises(SystemExit):
                native_hooks.block_native_reviewer_tool(event,'codex')
            for other in (folder/'unrelated.md',memory/'settings.json'):
                event['tool_input']['file_path']=str(other)
                with self.assertRaises(SystemExit):
                    native_hooks.block_native_reviewer_tool(event,'claude')
            event['tool_input']['file_path']=str(self.repo/'source.py')
            self.assertIsNone(native_hooks.block_native_reviewer_tool(event,'claude'))
            event['tool_input']['file_path']=str(target)
            transcript.write_text(json.dumps({'sessionId':sid,'cwd':str(self.repo)})+'\n')
            with self.assertRaises(SystemExit):
                native_hooks.block_native_reviewer_tool(event,'claude')

    def test_native_edit_uses_provider_permission_and_tracks_actual_task_bytes(self):
        import orchestration as orch
        root=self.root.resolve()
        folder=root/'.agentic/runs/lead-native-task';folder.mkdir(parents=True)
        target=self.repo/'source.py';target.write_text('before')
        rel=target.relative_to(self.root).as_posix()
        orch.put(folder/'task.json',{'owner':'lead','write_scope':[rel]})
        orch.put(folder/'state.json',{'stage':'lead_implementing'})
        event={'tool_name':'Edit','tool_input':{'file_path':str(target)}}
        with patch.object(native_hooks,'ROOT',root),patch.object(orch,'project_state',return_value=root/'.agentic'):
            self.assertIsNone(native_hooks.block_native_reviewer_tool(event,'claude'))
            self.assertEqual(orch.capture_native_lead_edits(root,folder),[])
            target.write_text('after')
            self.assertEqual(orch.capture_native_lead_edits(root,folder),[rel])
            self.assertEqual(orch.lead_paths(folder),{rel})
            self.assertEqual(orch.capture_native_lead_edits(root,folder),[])
            with patch.object(orch,'active_builders',return_value=[{'task_id':'active-builder','scope':[rel]}]):
                with self.assertRaises(SystemExit):native_hooks.block_native_reviewer_tool(event,'claude')
            self.assertIsNone(native_hooks.block_native_reviewer_tool({'tool_name':'apply_patch','tool_input':{'command':'*** Begin Patch\n*** Add File: '+str(self.repo/'other.py')+'\n+x\n*** End Patch'}},'codex'))
            with self.assertRaises(SystemExit):
                native_hooks.block_native_reviewer_tool({'tool_name':'Edit','tool_input':{'file_path':str(root/'.agentic/config.json')}},'claude')

    def test_interactive_codex_has_native_writes_but_review_is_read_only(self):
        self.assertEqual(eng.codex_lead_permission_args(interactive=True)[:2],['--sandbox','workspace-write'])
        self.assertEqual(eng.codex_lead_permission_args(interactive=False)[:2],['--sandbox','read-only'])

    def test_git_mcp_detects_unborn_nested_repo(self):
        result=lead_git.inspect(self.root)
        self.assertEqual(result['status'],'ready')
        self.assertEqual(result['repository_count'],1)
        self.assertEqual(result['repositories'][0]['repository'],'sample-backend')
        self.assertFalse(result['repositories'][0]['head_exists'])

    def test_cli_permission_rules_are_individual_and_scoped(self):
        rules=eng.lead_safe_mcp_permission_rules()
        self.assertIn('mcp__gaston_verify__git_inspect',rules)
        self.assertNotIn('Bash(git status *)',rules)
        self.assertNotIn('Bash(ls *)',rules)
        self.assertIn('Bash(pwd)',rules)
        self.assertNotIn('mcp__gaston_verify__git_commit',rules)
        self.assertTrue(all(',' not in rule for rule in rules))

    def test_resumed_lead_receives_fresh_repo_and_tool_facts(self):
        with patch.object(eng,'ROOT',self.root):
            brief=eng.lead_runtime_brief()
        self.assertIn('sample-backend',brief)
        self.assertIn('git_inspect',brief)
        self.assertIn('Bash',brief)

    def test_codex_interactive_forwards_scoped_browser_servers(self):
        config={'mcpServers':{
            'gaston_verify':{'command':'python','args':['verify.py'],'timeout':120000,
                             'env':{'GASTON_LEAD_TOKEN':'fixture','GASTON_SESSION_LEASE':'fixture',
                                    'GASTON_LEAD_PROVIDER':'codex','GASTON_ENGINE_MODE':'central',
                                    'GASTON_ENGINE_PROJECT':'fixture-root'}},
            'gaston_browser':{'command':'node','args':['cli.js','--headless']},
            'gaston_browser_visible':{'command':'node','args':['cli.js'],'env':{'DISPLAY':':1'}},
            'maestro':{'command':'maestro','args':['mcp']},
            'unrelated':{'command':'bad','args':[]}}}
        with patch.object(eng,'lead_verification_mcp_config',return_value=self.root/'fixture.json'), \
             patch.object(eng,'load_json',return_value=config):
            live=eng.codex_lead_mcp_args(interactive=True)
            scripted=eng.codex_lead_mcp_args()
        self.assertIn('mcp_servers.gaston_browser.command="node"',live)
        self.assertIn('mcp_servers.gaston_browser_visible.command="node"',live)
        self.assertIn('mcp_servers.gaston_verify.env.GASTON_ENGINE_MODE="central"',live)
        self.assertFalse(any('maestro.' in x or 'unrelated.' in x or 'approval_policy=' in x for x in live))
        self.assertFalse(any('gaston_browser' in x for x in scripted))

    def test_private_mcp_entry_is_separate_from_test_harness(self):
        import playwright_tools as tools
        package=self.root/tools.MCP_HARNESS/'node_modules/@playwright/mcp'
        package.mkdir(parents=True)
        (package/'package.json').write_text(json.dumps({'bin':{'playwright-mcp':'cli.js'}}),encoding='utf8')
        (package/'cli.js').write_text('// fixture',encoding='utf8')
        with patch.object(tools.shutil,'which',return_value='node'):
            self.assertEqual(tools.local_mcp_command(self.root),['node',str((package/'cli.js').resolve())])
            self.assertFalse((self.root/tools.HARNESS).exists())
            (package/'package.json').write_text(json.dumps({'bin':{'playwright-mcp':'../../../../outside.js'}}),encoding='utf8')
            (self.root/'outside.js').write_text('// outside',encoding='utf8')
            self.assertIsNone(tools.local_mcp_command(self.root))

    def test_declared_never_policy_is_diagnostic_not_overridden(self):
        home=self.root/'codex-home';home.mkdir()
        (home/'config.toml').write_text('approval_policy = "never"\n',encoding='utf8')
        with patch.dict('os.environ',{'CODEX_HOME':str(home)}):
            self.assertIn('declares approval_policy=never',eng.codex_approval_notice(self.root))
        self.assertFalse(any('approval_policy' in arg for arg in eng.codex_lead_permission_args(interactive=True)))

    def test_codex_development_network_enabled_without_setup_question(self):
        import setup_wizard as sw
        with patch.object(sw,'yesno',return_value=True) as ask:
            self.assertEqual(sw.select_codex_lead_approval({},interactive=True),'inherit')
            self.assertEqual(sw.select_codex_lead_approval({},interactive=True,change=True),'on-request')
            ask.assert_called_once()
        with patch.object(sw,'yesno',return_value=False) as ask:
            self.assertEqual(sw.select_codex_lead_approval({},interactive=False),'inherit')
            self.assertEqual(sw.select_codex_lead_approval({'codex_lead_approval':'on-request'},interactive=True),'on-request')
            ask.assert_not_called()
        for args in (eng.codex_lead_permission_args(interactive=True,approval_mode='on-request'),
                     eng.codex_builder_permission_args('workspace-write',interactive=True),
                     eng.codex_builder_permission_args('workspace-write',interactive=False)):
            self.assertIn('sandbox_workspace_write.network_access=true',args)
            self.assertIn('workspace-write',args)
        self.assertEqual(eng.codex_lead_permission_args(interactive=False,approval_mode='on-request'),
                         ['--sandbox','read-only','-c','approval_policy="never"'])
        self.assertNotIn('sandbox_workspace_write.network_access=true',eng.codex_builder_permission_args('read-only',interactive=False))


    def test_native_turn_diagnostics_require_exact_session_and_workspace(self):
        sid='00000000-0000-4000-8000-000000000009'
        transcript=self.root/'native.jsonl'
        def write(cwd,session=sid):
            events=[{'type':'session_meta','payload':{'id':session,'cwd':str(cwd)}},
                    {'type':'turn_context','payload':{'cwd':str(cwd),'approval_policy':'never'}},
                    {'type':'response_item','payload':{'approval_policy':'on-request','output':'private fixture'}},
                    {'type':'turn_context','payload':{'cwd':str(cwd),'approval_policy':'on-request'}}]
            transcript.write_text('\n'.join(map(json.dumps,events))+'\n',encoding='utf8')
        with patch.object(eng.ti,'_native_file',return_value=transcript):
            write(self.root)
            self.assertEqual(eng.codex_last_turn_policy(self.root,sid),'on-request')
            write(self.repo)
            self.assertEqual(eng.codex_last_turn_policy(self.root,sid),'unknown')
            write(self.root,'00000000-0000-4000-8000-000000000008')
            self.assertEqual(eng.codex_last_turn_policy(self.root,sid),'unknown')

class LauncherContractTests(unittest.TestCase):
    def test_codex_fresh_and_resumed_lead_requests_approved_policy_without_rotating(self):
        from contextlib import ExitStack,nullcontext
        from types import SimpleNamespace
        sid='00000000-0000-4000-8000-000000000009'
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve()
            for fresh in (True,False):
                for mode in ('on-request','inherit'):
                    with self.subTest(fresh=fresh,mode=mode),ExitStack() as stack:
                        entry=None if fresh else {'id':sid}
                        session=SimpleNamespace(get=lambda *a:entry,locked=lambda *a:nullcontext(),
                                                mark=lambda *a,**kw:None)
                        def bootstrap(*args,**kwargs):
                            nonlocal entry
                            self.assertEqual(args[4],'read-only')
                            self.assertEqual(kwargs['role'],'review')
                            entry={'id':sid}
                        cfg={'preferences':{'builder':'codex','reviewer':'codex','codex_lead_approval':mode}}
                        mocks=(patch.object(eng,'ROOT',root),patch.object(eng,'LOCAL',root/'.gaston/local'),
                               patch.object(eng,'SESSIONS',session),patch.object(eng,'settle_open_chats'),patch.object(eng,'load_config',return_value=cfg),
                               patch.object(eng,'command_exists',return_value=True),patch.object(eng,'ensure_local_context'),
                               patch.object(eng,'central_mode',return_value=False),
                               patch.object(eng.ti,'_checkpoint_read_path',return_value=None),
                               patch.object(eng.ti,'lead_context',return_value={}),
                               patch('project_continuity.status',return_value={'status':'missing'}),
                               patch.object(eng,'codex_effort_args',return_value=[]),
                               patch.object(eng,'codex_lead_mcp_args',return_value=['-c','mcp_servers.gaston_verify.command="fixture"']),
                               patch.object(eng.serena_tools,'codex_args',return_value=[]),
                               patch.object(eng,'codex_approval_notice',return_value='fixture'),
                               patch.object(eng,'codex_last_turn_policy',return_value='never'),
                               patch.object(eng,'native_hooks_installed',return_value=False))
                        for mock in mocks:stack.enter_context(mock)
                        start=stack.enter_context(patch.object(eng,'codex_structured',side_effect=bootstrap))
                        run=stack.enter_context(patch.object(eng,'run_interactive_provider',return_value=0))
                        eng.chat_command('codex',handoff_after=False,role='reviewer')
                        self.assertEqual(start.call_count,int(fresh))
                        argv=run.call_args.args[0]
                        self.assertEqual(argv[-2:],['resume',sid])
                        self.assertIn('workspace-write',argv)
                        self.assertNotIn('approval_policy="never"',argv)
                        self.assertEqual('approval_policy="on-request"' in argv,mode=='on-request')
                        self.assertEqual(entry['id'],sid)

    def test_existing_lead_session_gets_live_mcp_bash_and_updated_prompt(self):
        from unittest.mock import patch
        from types import SimpleNamespace
        from contextlib import nullcontext
        import eng
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            backend=root/'sample-backend';backend.mkdir()
            subprocess.run(['git','init','-q'],cwd=backend,check=True)
            session=SimpleNamespace(get=lambda provider,role:{'id':'34e29cc8-88de-4801-ac52-1fa148b9b7c5'},
                                    locked=lambda provider,role:nullcontext(),
                                    mark=lambda *a,**kw:None)
            argv=[]
            def launch(cmd,**kwargs):
                argv.extend(cmd)
                return 0
            cfg={'preferences':{'builder':'codex','reviewer':'claude'},'models':{'claude_reviewer':'sonnet'},
                 'reasoning':{'claude_reviewer':'medium'},'advisor':{'claude_reviewer':'off'}}
            with patch.object(eng,'ROOT',root),patch.object(eng,'SESSIONS',session),patch.object(eng,'settle_open_chats'),\
                 patch.object(eng,'LOCAL',root/'.agentic/local'),\
                 patch.object(eng,'load_config',return_value=cfg),\
                 patch.object(eng,'command_exists',return_value=True),\
                 patch.object(eng,'ensure_local_context'),\
                 patch.object(eng,'native_hooks_installed',return_value=False),\
                 patch.object(eng,'run_interactive_provider',side_effect=launch),\
                 patch.object(eng,'lead_verification_mcp_config',return_value=root/'verify.json'):
                eng.chat_command('claude',handoff_after=False,role='reviewer')
            self.assertEqual(argv[0:3],['claude','--resume','34e29cc8-88de-4801-ac52-1fa148b9b7c5'])
            self.assertNotIn('--tools',argv)
            self.assertIn(argv[argv.index('--permission-mode')+1],('auto','acceptEdits'))
            self.assertIn('mcp__gaston_verify__git_inspect',argv)
            self.assertNotIn('Bash(git status *)',argv)
            self.assertIn('sample-backend',argv[argv.index('--append-system-prompt')+1])
            self.assertNotIn('--disallowedTools',argv)
            self.assertNotIn('mcp__gaston_verify__git_commit',argv[argv.index('--allowedTools')+1:argv.index('--append-system-prompt')])

class PromptResumeCompatibilityTests(unittest.TestCase):
    def test_development_permission_mode_is_auto_on_supported_versions(self):
        from types import SimpleNamespace
        for version,mode in [('2.1.300','auto'),('2.1.240','acceptEdits')]:
            with self.subTest(version=version),patch.object(eng.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout=version+' (Claude Code)')):
                self.assertEqual(eng.claude_development_permission_mode(),mode)
                self.assertEqual(eng.claude_lead_permission_args(interactive=True)[1],mode)
                self.assertEqual(eng.claude_builder_permission_args()[1],mode)
                self.assertEqual(eng.claude_builder_permission_args(planning=True)[1],'plan')

    def test_supported_claude_version_refreshes_resumed_prompt(self):
        import eng
        from types import SimpleNamespace
        with patch.object(eng.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='2.1.300 (Claude Code)')):
            self.assertEqual(eng.claude_prompt_refresh_args(),['--system-prompt-snapshot','off'])

    def test_older_claude_versions_remain_compatible(self):
        import eng
        from types import SimpleNamespace
        with patch.object(eng.subprocess,'run',return_value=SimpleNamespace(returncode=0,stdout='2.1.240 (Claude Code)')):
            self.assertEqual(eng.claude_prompt_refresh_args(),[])


if __name__ == "__main__":
    unittest.main()
