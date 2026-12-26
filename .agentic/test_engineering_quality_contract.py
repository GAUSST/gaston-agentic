"""Regression tests: both providers enforce architectural quality without changing the CLI."""
from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import eng
import native_hooks


class EngineeringQualityContractTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(__file__).resolve().parent.parent

    def test_shared_contract_prioritizes_architecture_and_evidence(self):
        contract = (self.root / 'AGENTS.md').read_text(encoding='utf-8')
        for part in ('Quality first', 'Reason about the system before coding',
                     'Make explicit architectural decisions', 'Implement end-to-end quality',
                     'Prioritize evidence over appearance'):
            with self.subTest(part=part):
                self.assertIn(part, contract)
        self.assertNotIn('Prefer the simplest correct design', contract)

    def test_lead_and_builder_runtime_instructions_have_architecture_requirement(self):
        with patch.object(eng.workspace_git, 'repositories', return_value=[]):
            lead = eng.lead_runtime_brief()
        builder = eng.builder_runtime_brief()
        self.assertIn('system architecture', lead)
        self.assertIn('architecture boundaries', builder)
        self.assertIn('not minimum code', builder)

    def test_all_agent_prompts_preserve_architecture_quality(self):
        task = {'goal': 'Add a service feature'}
        with patch.object(eng, 'load_config', return_value={}):
            plan = eng.planning_prompt(task)
            review = eng.review_prompt(task, self.root / '.agentic', {})
        build = eng.build_prompt(task, {})
        self.assertIn('reason deeply about architecture', plan)
        self.assertIn('architecturally coherent', build)
        self.assertIn('architectural coherence', review)

    def test_human_verifiable_quality_reaches_all_role_prompts(self):
        with patch.object(eng.workspace_git, 'repositories', return_value=[]), \
             patch.object(eng, 'load_config', return_value={}):
            lead = eng.lead_runtime_brief()
            builder = eng.builder_runtime_brief()
            plan = eng.planning_prompt({'goal': 'Implement feature'})
            build = eng.build_prompt({'goal': 'Implement feature'}, {})
            review = eng.review_prompt({'goal': 'Implement feature'}, self.root / '.agentic', {})
        # Every Builder run receives its role brief together with the task prompt.
        delivered = builder + build
        for prompt in (lead, builder, plan, delivered, review,
                       eng.codex_bootstrap_prompt('builder'), eng.codex_bootstrap_prompt('reviewer')):
            self.assertIn(eng.ENGINEERING_DESIGN_GUIDANCE, prompt)
            self.assertIn('never count empty assertions', prompt)
            self.assertIn('preserving locale conventions, approved literal copy', prompt)
        self.assertIn(eng.LEAD_ENGINEERING_GUIDANCE, lead)
        self.assertIn(eng.BUILDER_ENGINEERING_GUIDANCE, builder)
        self.assertEqual(delivered.count(eng.BUILDER_ENGINEERING_GUIDANCE), 1)
        self.assertIn('Gaston Builder role instructions', build)
        self.assertIn(eng.INDEPENDENT_ENGINEERING_GUIDANCE, review)

    def test_missing_project_instructions_are_not_a_setup_requirement(self):
        with tempfile.TemporaryDirectory(prefix='gaston source-free ') as td:
            root = Path(td)
            for has_instructions in (False, True):
                with self.subTest(has_instructions=has_instructions):
                    instructions = [root / name for name in ('AGENTS.md', 'CLAUDE.md')]
                    if has_instructions:
                        for path in instructions:
                            path.write_text('Developer-owned project convention', encoding='utf8')
                    with (patch.object(eng, 'ROOT', root),
                          patch.object(eng.workspace_git, 'repositories', return_value=[]),
                          patch.object(eng, 'load_config', return_value={})):
                        prompts = (eng.codex_bootstrap_prompt('reviewer'),
                                   eng.codex_bootstrap_prompt('builder'),
                                   eng.lead_runtime_brief(), eng.builder_runtime_brief(),
                                   eng.planning_prompt({'goal': 'Implement feature'}),
                                   eng.build_prompt({'goal': 'Implement feature'}, {}))
                    for prompt in prompts:
                        self.assertIn('not a blocker', prompt)
                        self.assertNotRegex(prompt.lower(), r'\b(?:agents?|claude)\.md\b')
                    for path in instructions:
                        self.assertEqual(path.exists(), has_instructions)
                        if has_instructions:
                            self.assertEqual(path.read_text(encoding='utf8'),
                                             'Developer-owned project convention')

    def test_startup_guidance_for_both_providers_and_registered_roles(self):
        for provider in ('codex','claude'):
            for source in ('startup', 'resume', 'compact'):
                for result, role, central in (('registered', 'reviewer', True),
                                              ('registered', 'builder', True),
                                              ('ignored', None, True),
                                              ('conflicting-lead-lease', 'reviewer', True),
                                              ('registered', 'reviewer', False),
                                              ('registered', 'builder', False)):
                    with self.subTest(provider=provider,source=source,result=result,role=role,central=central):
                        event={'hook_event_name':'SessionStart','source':source,'session_id':'fixture-session'}
                        terminal=io.StringIO()
                        with (patch.object(native_hooks.sys,'argv',['native_hooks.py',provider]),
                              patch.object(native_hooks.sys,'stdin',io.StringIO(json.dumps(event))),
                              patch.object(native_hooks,'receive',return_value=result),
                              patch.object(native_hooks,'registered_role',return_value=role),
                              patch.object(native_hooks,'central_mode',return_value=central),
                              patch('project_continuity.startup_context',return_value='approved fixture'),
                              patch('token_intelligence.checkpoint_context',return_value='checkpoint fixture'),
                              patch('efficiency_runtime.bound_plan_context',return_value='plan fixture'),
                              redirect_stdout(terminal)):
                            native_hooks.command_line()
                        if result=='registered' and role and (central or (provider=='claude' and role=='reviewer')):
                            context=json.loads(terminal.getvalue())['hookSpecificOutput']
                            self.assertEqual(context['hookEventName'],'SessionStart')
                            self.assertIn('not a blocker',context['additionalContext'])
                            role_guidance=eng.LEAD_ENGINEERING_GUIDANCE if role=='reviewer' else eng.BUILDER_ENGINEERING_GUIDANCE
                            if provider=='codex' and role=='builder' and source!='compact':
                                # The Builder prompt itself starts with the full brief.
                                self.assertNotIn(role_guidance,context['additionalContext'])
                                self.assertIn('Gaston Builder role instructions',context['additionalContext'])
                            elif provider=='codex':
                                self.assertIn(role_guidance,context['additionalContext'])
                            else:
                                # Claude cuts long hook output; its system prompt carries this instead.
                                self.assertNotIn(role_guidance,context['additionalContext'])
                                self.assertIn(role_guidance,eng.lead_runtime_brief() if role=='reviewer' else eng.builder_runtime_brief())
                                self.assertIn('system prompt',context['additionalContext'])
                            self.assertNotRegex(context['additionalContext'].lower(),r'\b(?:agents?|claude)\.md\b')
                            self.assertIn('supersedes earlier Gaston guidance',context['additionalContext'])
                            self.assertIn('Do not search for, request or create',context['additionalContext'])
                            self.assertEqual('not Maestro' in context['additionalContext'],role=='reviewer' and provider=='codex')
                            self.assertEqual('approved fixture' in context['additionalContext'],provider=='claude' and role=='reviewer')
                        else:
                            self.assertEqual(terminal.getvalue(),'')

    def test_generated_context_and_task_prompts_use_central_or_legacy_paths(self):
        import os
        with tempfile.TemporaryDirectory() as td:
            root=Path(td).resolve()
            for mode,state_name in (('central','.gaston'),('legacy','.agentic')):
                with self.subTest(mode=mode),patch.dict(os.environ,{'GASTON_ENGINE_MODE':mode}):
                    state=root/state_name
                    local=state/'local'
                    local.mkdir(parents=True,exist_ok=True)
                    context=local/'PROJECT_CONTEXT.md'
                    context.write_text('Read AGENTS.md and CLAUDE.md',encoding='utf8')
                    with (patch.object(eng,'ROOT',root),
                          patch.object(eng,'LOCAL',local),
                          patch.object(eng,'RUNS',state/'runs'),
                          patch.object(eng,'load_config',return_value={})):
                        fresh=eng.ensure_local_context()
                        self.assertEqual(fresh,context)
                        task={'goal':'Inspect an actual defect'}
                        plan=eng.planning_prompt(task)
                        review=eng.review_prompt(task,state,{})
                    for prompt in (fresh.read_text(encoding='utf8'),plan,review):
                        self.assertNotRegex(prompt.lower(),r'\b(?:agents?|claude)\.md\b')
                        self.assertIn('not a blocker',prompt)
                    for prompt in (plan,review):
                        self.assertIn(state_name+'/local/PROJECT_CONTEXT.md',prompt)
                        other='.agentic' if mode=='central' else '.gaston'
                        self.assertNotIn(other+'/local/PROJECT_CONTEXT.md',prompt)
            self.assertFalse((root/'AGENTS.md').exists())
            self.assertFalse((root/'CLAUDE.md').exists())

    def test_independent_reviewer_enforces_architecture(self):
        review = (self.root / '.claude/skills/independent-review/SKILL.md').read_text(encoding='utf-8')
        self.assertIn('Review the end-to-end architecture', review)
        self.assertIn('do not confuse minimal edits', review)
        self.assertNotRegex(review.lower(), r'\b(?:agents?|claude)\.md\b')
        self.assertIn('runtime role contract supplied directly', review)

    def test_documentation_is_project_agnostic_and_quality_first(self):
        readme = (self.root / 'README.md').read_text(encoding='utf-8')
        self.assertIn('deep architectural reasoning', readme)
        self.assertIn('project-agnostic', readme)


if __name__ == '__main__':
    unittest.main()
