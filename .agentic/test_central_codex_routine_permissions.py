"""Regression coverage for developer-selected Codex routine tool permissions."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import eng
import setup_wizard as wizard
import verification_mcp as vm


class RoutineCodexPermissionsTests(TestCase):
    def test_consent_is_explicit_versioned_and_not_inherited(self):
        with patch.object(wizard,'yesno',return_value=True) as ask:
            self.assertEqual(wizard.select_codex_routine_tools({},approval_mode='on-request',interactive=True),'routine-v1')
            self.assertFalse(ask.call_args.kwargs['default'])
            self.assertEqual(wizard.select_codex_routine_tools({'codex_routine_tools':'routine-v1'},approval_mode='on-request',interactive=True),'routine-v1')
            self.assertEqual(wizard.select_codex_routine_tools({'codex_routine_tools':'routine-v1'},approval_mode='inherit',interactive=True),'native')
            self.assertEqual(wizard.select_codex_routine_tools({'codex_routine_tools':'routine-v1'},approval_mode='on-request',interactive=False),'native')
            ask.assert_called_once()
        with patch.object(wizard,'yesno',return_value=False):
            self.assertEqual(wizard.select_codex_routine_tools({'codex_routine_tools':'routine-v1'},approval_mode='on-request',interactive=True,change=True),'native')

    def test_overrides_only_explicit_tools_in_interactive_lead(self):
        servers={'gaston_verify':{'command':'python','args':['verify.py']},
                 'gaston_browser':{'command':'node','args':['browser.js']},
                 'gaston_browser_visible':{'command':'node','args':['browser.js']},
                 'maestro':{'command':'maestro','args':['mcp']}}
        with patch.object(eng,'lead_verification_mcp_config'),patch.object(eng,'load_json',return_value={'mcpServers':servers}):
            interactive=eng.codex_lead_mcp_args(interactive=True,include_maestro=True,routine_mode='routine-v1')
            for args in (eng.codex_lead_mcp_args(interactive=True),eng.codex_lead_mcp_args(interactive=False,routine_mode='routine-v1')):
                self.assertFalse(any('approval_mode=' in a for a in args))
        configured={a.split('.')[3] for a in interactive if a.endswith('.approval_mode="approve"')}
        self.assertEqual(configured,vm.CODEX_ROUTINE_TOOLS_V1)
        self.assertTrue({'plan_work','delegate_to_builder','wait_for_builder','run_backend_tests_offline'}<=configured)
        self.assertFalse(configured & {'git_commit','lead_edit_files','workspace_housekeeping','workspace_document','run_native_project_tests','run_backend_tests','run_task_acceptance_check','prepare_builder_dependencies','recover_verification_reservation','quota_recovery_decision','request_network_approval','workspace_database'})
        self.assertFalse(any('default_tools_approval_mode' in a for a in interactive))
        self.assertTrue(all(a.startswith('mcp_servers.gaston_verify.tools.') for a in interactive if 'approval_mode=' in a))
        self.assertIn('approval_policy="on-request"',eng.codex_lead_permission_args(interactive=True,approval_mode='on-request'))
        self.assertIn('approval_policy="never"',eng.codex_lead_permission_args(interactive=False))

    def test_browser_approval_is_separate_explicit_and_revocable(self):
        prefs={'codex_routine_tools':'routine-v1'}
        with patch.object(wizard,'yesno',return_value=True) as ask:
            self.assertEqual(wizard.select_codex_browser_tools(prefs,interactive=True),'browser-v1')
            self.assertFalse(ask.call_args.kwargs['default'])
            self.assertEqual(wizard.select_codex_browser_tools({'codex_browser_tools':'browser-v1'},interactive=True),'browser-v1')
            self.assertEqual(wizard.select_codex_browser_tools({'codex_browser_tools':'browser-v1'},interactive=False),'native')
            ask.assert_called_once()
        with patch.object(wizard,'yesno',return_value=False):
            self.assertEqual(wizard.select_codex_browser_tools({'codex_browser_tools':'browser-v1'},interactive=True,change=True),'native')

    def test_browser_overrides_are_fixed_and_apply_to_both_private_servers_only(self):
        servers={'gaston_verify':{'command':'python','args':['verify.py']},
                 'gaston_browser':{'command':'node','args':['browser.js','--headless']},
                 'gaston_browser_visible':{'command':'node','args':['browser.js']},
                 'maestro':{'command':'maestro','args':['mcp']},
                 'other_browser':{'command':'node','args':['browser.js']}}
        with patch.object(eng,'lead_verification_mcp_config'),patch.object(eng,'load_json',return_value={'mcpServers':servers}):
            args=eng.codex_lead_mcp_args(interactive=True,include_maestro=True,browser_mode='browser-v1')
            native=eng.codex_lead_mcp_args(interactive=True,browser_mode='native')
            review=eng.codex_lead_mcp_args(interactive=False,browser_mode='browser-v1')
            expected={'mcp_servers.'+server+'.tools.'+tool+'.approval_mode="approve"'
                      for server in ('gaston_browser','gaston_browser_visible')
                      for tool in eng.CODEX_BROWSER_TOOLS_V1}
            self.assertEqual({a for a in args if 'approval_mode=' in a},expected)
            for server in ('gaston_browser','gaston_browser_visible'):
                self.assertIn('mcp_servers.'+server+'.tools.browser_navigate.approval_mode="approve"',args)
            self.assertFalse(any('approval_mode=' in a for a in native+review))
            self.assertFalse(any('default_tools_approval_mode' in a for a in args))
            self.assertFalse(eng.CODEX_BROWSER_TOOLS_V1 & {'browser_evaluate','browser_run_code','browser_run_code_unsafe','browser_file_upload','browser_install','browser_handle_dialog','browser_network_requests'})
            self.assertFalse(any('other_browser' in a for a in args))

    def test_browser_choice_persists_on_existing_project_and_is_not_asked_without_browser(self):
        from contextlib import nullcontext
        with TemporaryDirectory() as tmp:
            root=Path(tmp);config=root/'config.json'
            config.write_text(json.dumps({'preferences':{'codex_lead_approval':'inherit','codex_routine_tools':'routine-v1'},'other':'retained'}),encoding='utf-8')
            cfg=json.loads(config.read_text(encoding='utf-8'))
            with patch.object(eng,'ROOT',root),patch.object(eng,'CFG_FILE',config),patch.object(eng.sys.stdin,'isatty',return_value=True),patch.object(eng.sys.stdout,'isatty',return_value=True),patch.object(eng.playwright_tools,'local_mcp_command',return_value=None) as browser,patch.object(wizard,'yesno',return_value=True) as ask,patch('orchestration.mutation_guard',return_value=nullcontext()):
                self.assertEqual(eng.codex_interactive_browser_mode(cfg),'native')
                ask.assert_not_called()
                browser.return_value=['node','browser.js']
                self.assertEqual(eng.codex_interactive_browser_mode(cfg),'browser-v1')
                saved=json.loads(config.read_text(encoding='utf-8'))
                self.assertEqual(saved['preferences']['codex_browser_tools'],'browser-v1')
                self.assertEqual(saved['preferences']['codex_lead_approval'],'inherit')
                self.assertEqual(saved['preferences']['codex_routine_tools'],'routine-v1')
                self.assertEqual(saved['other'],'retained')
                self.assertEqual(eng.codex_interactive_browser_mode(saved),'browser-v1')
                ask.assert_called_once()

    def test_claude_style_profile_matches_known_claude_tools_in_central_mode(self):
        servers={'gaston_verify':{'command':'python','args':['verify.py']},
                 'gaston_browser':{'command':'node','args':['browser.js','--headless']},
                 'gaston_browser_visible':{'command':'node','args':['browser.js']},
                 'maestro':{'command':'maestro','args':['mcp']}}
        with patch.object(eng,'central_mode',return_value=True),patch.object(eng,'lead_verification_mcp_config'),patch.object(eng,'load_json',return_value={'mcpServers':servers}):
            args=eng.codex_lead_mcp_args(interactive=True,include_maestro=True,profile='claude-v1')
            expected=eng.lead_safe_verification_names()
            self.assertEqual(eng.CODEX_LEAD_PARITY_V1 & expected,expected)
            verify={a.split('.')[3] for a in args if a.startswith('mcp_servers.gaston_verify.tools.') and 'approval_mode=' in a}
            self.assertEqual(verify,expected)
            self.assertTrue({'run_project_web_tests','inspect_web_application','run_backend_tests','run_task_acceptance_check','workspace_database','lead_edit_files','run_maestro_tests','request_network_approval'}<=verify)
            self.assertFalse(verify & (eng.LEAD_NATIVE_APPROVAL_EXCLUSIONS | vm.CENTRAL_DISABLED_TOOLS))
            for server in ('gaston_browser','gaston_browser_visible'):
                browser={a.split('.')[3] for a in args if a.startswith('mcp_servers.'+server+'.tools.') and 'approval_mode=' in a}
                self.assertEqual(browser,eng.CODEX_BROWSER_PARITY_V1)
                self.assertTrue({'browser_navigate','browser_console_messages','browser_resize','browser_network_requests'}<=browser)
                self.assertFalse(browser & {'browser_evaluate','browser_file_upload','browser_run_code','browser_run_code_unsafe','browser_install'})
            self.assertFalse(any('default_tools_approval_mode' in a or a.startswith('mcp_servers.maestro.tools.') for a in args))
            self.assertFalse(any('approval_mode=' in a for a in eng.codex_lead_mcp_args(interactive=False,profile='claude-v1')))
            with patch.object(vm,'TOOLS',vm.TOOLS+[{'name':'future_unknown_tool'}]):
                future=eng.codex_lead_mcp_args(interactive=True,profile='claude-v1')
                self.assertFalse(any('future_unknown_tool' in a for a in future))

    def test_routine_profile_defaults_without_question_and_preserves_opt_out(self):
        with patch.object(eng.sys.stdin,'isatty',return_value=True),patch.object(eng.sys.stdout,'isatty',return_value=True),patch.object(wizard,'yesno') as ask:
            self.assertEqual(eng.codex_interactive_lead_tool_modes({'preferences':{}}),('inherit','routine-v1','native','native'))
            self.assertEqual(eng.codex_interactive_lead_tool_modes({'preferences':{'codex_routine_tools':'native'}}),('inherit','native','native','native'))
            self.assertEqual(eng.codex_interactive_lead_tool_modes({'preferences':{'codex_lead_tool_profile':'claude-v1'}}),('inherit','native','native','claude-v1'))
            self.assertEqual(wizard.select_codex_lead_tool_profile({},interactive=True),'native')
            ask.assert_not_called()
        with patch.object(wizard,'yesno',return_value=True):
            self.assertEqual(wizard.select_codex_lead_tool_profile({},interactive=True,change=True),'claude-v1')
        self.assertEqual(wizard.select_codex_lead_tool_profile({},interactive=False),'native')


    def test_claude_style_semantic_approvals_are_scoped_to_registered_proxy(self):
        with patch.object(eng.serena_tools,'codex_args',return_value=[]):
            self.assertEqual(eng.codex_lead_serena_args(profile='claude-v1'),[])
        with patch.object(eng.serena_tools,'codex_args',side_effect=lambda root:['-c','mcp_servers.gaston_serena.command="python"']):
            approved=eng.codex_lead_serena_args(profile='claude-v1')
            self.assertEqual({a.split('.')[3] for a in approved if 'approval_mode=' in a},eng.serena_tools.SEMANTIC_TOOLS)
            self.assertFalse(any('approval_mode=' in a for a in eng.codex_lead_serena_args()))

    def test_tool_metadata_and_offline_contract(self):
        tools={t['name']:t for t in vm.handle({'method':'tools/list'})['tools']}
        for name in vm.MCP_READ_ONLY_TOOLS:
            self.assertTrue(tools[name]['annotations']['readOnlyHint'])
        self.assertNotIn('annotations',tools['plan_work'])
        self.assertNotIn('annotations',tools['git_commit'])
        for alias,target in vm.OFFLINE_MCP_ALIASES.items():
            self.assertIn(alias,vm.CALLS)
            schema=tools[alias]['inputSchema']
            self.assertFalse(schema['additionalProperties'])
            self.assertFalse(set(schema['properties']) & {'allow_network','explicit_developer_approval','approval_quote','offline'})
            with patch.dict(vm.CALLS,{target:lambda args: self.fail('invalid offline args reached verification')}):
                request={'method':'tools/call','params':{'name':alias,'arguments':{'allow_network':True,'explicit_developer_approval':True,'approval_quote':'yes'}}}
                self.assertTrue(vm.handle(request)['isError'])
        self.assertTrue(vm.handle({'method':'tools/call','params':{'name':'run_task_acceptance_check_offline','arguments':{'kind':'mobile'}}})['isError'])

    def test_pending_calls_use_correct_runner_and_omit_completed_checks(self):
        import acceptance_audit as audit
        plan={'selected_checks':[{'name':'backend_verify','cwd':'backend'},
            {'name':'api_integration','cwd':'backend'},
            {'name':'web_e2e','cwd':'dashboard','test_selections':[
                {'test_filter':'session.spec.ts','browser_project':'dev'},
                {'test_filter':'session.spec.ts','browser_project':'hosted'}]}]}
        evidence=[{'gate':'backend_verify','result':'pass','parameters':{'project':'backend'}},
                  {'gate':'web_e2e','result':'pass','parameters':{'project':'dashboard','test_filter':'session.spec.ts','browser_project':'dev'}}]
        calls=audit.pending_calls('task-one',plan,audit.summarize(plan,evidence))
        self.assertEqual([c['tool'] for c in calls],['run_task_acceptance_check_offline','run_task_acceptance_check'])
        self.assertEqual(calls[0]['arguments']['kind'],'api')
        self.assertEqual(calls[1]['arguments'],{'task_id':'task-one','kind':'web','project':'dashboard','test_filter':'session.spec.ts','browser_project':'hosted'})
        tools={t['name']:t for t in vm.TOOLS}
        for call in calls:
            props=tools[call['tool']]['inputSchema']['properties']
            self.assertTrue(set(call['arguments'])<=set(props))
            self.assertIn(call['arguments']['kind'],props['kind']['enum'])

    def test_offline_dispatch_is_same_original_handler(self):
        with patch.dict(vm.CALLS,{'run_backend_tests':lambda args: {'status':'ready','received':args}}):
            result=vm.CALLS['run_backend_tests_offline']({'project':'backend'})
            self.assertTrue(result['received']['offline'])
            self.assertFalse(result['received']['allow_network'])
            self.assertFalse(result['received']['explicit_developer_approval'])
            self.assertEqual(result['received']['approval_quote'],'')

    def test_existing_project_saves_choice_once(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            config=root/'config.json'
            config.write_text(json.dumps({'preferences':{'reviewer':'codex','codex_lead_approval':'on-request'},'other':'retained'}),encoding='utf-8')
            cfg=json.loads(config.read_text(encoding='utf-8'))
            from contextlib import nullcontext
            with patch.object(eng,'ROOT',root),patch.object(eng,'CFG_FILE',config), \
                 patch.object(eng.sys.stdin,'isatty',return_value=True),patch.object(eng.sys.stdout,'isatty',return_value=True), \
                 patch.object(wizard,'yesno',return_value=True) as ask,patch('orchestration.mutation_guard',return_value=nullcontext()):
                self.assertEqual(eng.codex_interactive_routine_mode(cfg,'on-request'),'routine-v1')
                saved=json.loads(config.read_text(encoding='utf-8'))
                self.assertEqual(saved['preferences']['codex_routine_tools'],'routine-v1')
                self.assertEqual(saved['other'],'retained')
                self.assertEqual(eng.codex_interactive_routine_mode(saved,'on-request'),'routine-v1')
                ask.assert_called_once()
