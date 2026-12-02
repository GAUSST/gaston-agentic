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
