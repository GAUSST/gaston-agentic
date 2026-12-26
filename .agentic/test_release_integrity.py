"""Regression tests for complete distribution and loaded runtime identity."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import evolution
import release_audit
import verification_mcp as vm

ROOT = Path(__file__).resolve().parent.parent


class ReleaseIntegrityTests(unittest.TestCase):
    def test_release_numbering_policy(self):
        validate=release_audit.validate_new_release
        validate('v2.1.2','v1.9.11')
        validate('v2.1.3','v2.1.2')
        validate('v2.1.10','v2.1.9')
        validate('v2.2.0','v2.1.10')
        validate('v10.10.10','v9.10.10')
        for candidate,previous in (
                ('v1.9.12','v1.9.11'),('v2.0.0','v1.9.11'),
                ('v2.1.3','v1.9.11'),('v2.1.11','v2.1.10'),
                ('v2.11.0','v2.10.10'),('v11.0.0','v10.10.10'),
                ('v2.01.2','v1.9.11'),('v2.1.2','v2.1.2')):
            with self.subTest(candidate=candidate,previous=previous),self.assertRaises(ValueError):
                validate(candidate,previous)

    def test_current_release_package(self):
        result = release_audit.audit(ROOT, publication=True)
        self.assertEqual(result['status'], 'pass', result)
        self.assertGreater(result['python_files'], 30)

    def test_checkout_preserves_manifest_bytes_on_all_platforms(self):
        # Git for Windows otherwise converts checked-out LF to CRLF,
        # invalidating strict SHA-256 checks for nearly every toolkit file.
        attributes = (ROOT / '.gitattributes').read_text(encoding='utf-8')
        self.assertIn('* text=auto eol=lf', attributes.splitlines())
        manifest = json.loads((ROOT / '.agentic/manifest.json').read_text())
        self.assertIn('.gitattributes', manifest['files'])

    def test_release_ci_installs_native_runtime_dependencies(self):
        workflow = (ROOT / '.github/workflows/release.yml').read_text(encoding='utf-8')
        self.assertIn('python -m pip install .', workflow)
        self.assertLess(workflow.index('python -m pip install .'),
                        workflow.index("- name: Update and CLI regression tests"))
        pyproject = (ROOT / 'pyproject.toml').read_text(encoding='utf-8')
        self.assertIn('psutil>=5.9', pyproject)

    def test_handshake_and_live_status_agree_with_manifest(self):
        manifest_bytes = (ROOT / '.agentic/manifest.json').read_bytes()
        manifest = json.loads(manifest_bytes)
        messages = [
            {'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-06-18'}},
            {'jsonrpc':'2.0','id':2,'method':'tools/list'},
            {'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'environment_status','arguments':{}}},
        ]
        result = subprocess.run([sys.executable, str(ROOT/'.agentic/verification_mcp.py')],
            input='\n'.join(map(json.dumps, messages))+'\n', capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        replies = {x['id']:x['result'] for x in map(json.loads,result.stdout.splitlines())}
        self.assertEqual(replies[1]['serverInfo']['version'],manifest['build'])
        names = {x['name'] for x in replies[2]['tools']}
        self.assertEqual(names, set(vm.CALLS))
        self.assertTrue({'plan_work','task_code_review','stage_evolution','record_engineering_lesson'} <= names)
        status = json.loads(replies[3]['content'][0]['text'])
        self.assertEqual(status['toolkit_release'],manifest['release'])
        self.assertEqual(status['toolkit_build'],manifest['build'])
        self.assertEqual(status['manifest_sha256'],hashlib.sha256(manifest_bytes).hexdigest())
        self.assertEqual(Path(status['server_path']),ROOT/'.agentic/verification_mcp.py')

    def test_real_role_local_mcp_plan_dispatch_requires_live_lease(self):
        """Exercise the actual stdio verifier, not a model or fake plan result."""
        import os
        from unittest.mock import patch
        import eng
        import orchestration as orch
        from session_store import Store
        with tempfile.TemporaryDirectory(prefix='gaston MCP fixture ') as td:
            root=Path(td).resolve()
            with patch.dict(os.environ,{'GASTON_ENGINE_MODE':'central','GASTON_ENGINE_PROJECT':str(root)}):
                local=root/'.gaston/local'
                local.mkdir(parents=True)
                (root/'.gaston/config.json').write_text(json.dumps({'preferences':{'builder':'codex','reviewer':'codex'}}),encoding='utf8')
                store=Store(root)
                sid='00000000-0000-4000-8000-000000000008'
                store.bind('codex',sid,role='reviewer')
                messages=[{'jsonrpc':'2.0','id':1,'method':'tools/list'},
                          {'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'plan_work','arguments':{
                              'goal':'Fixture only','items':[{'id':'inspect','owner':'lead','kind':'inspect','goal':'Inspect fixture'}]}}}]
                payload='\n'.join(map(json.dumps,messages))+'\n'
                with store.locked('codex','reviewer'):
                    with patch.object(eng,'ROOT',root),patch.object(eng,'LOCAL',local), \
                         patch.object(eng,'SESSIONS',store),patch.object(eng.serena_tools,'config',return_value=None):
                        config=json.loads(eng.lead_verification_mcp_config(include_browsers=False).read_text(encoding='utf8'))['mcpServers']['gaston_verify']
                    self.assertEqual(config['env']['GASTON_LEAD_PROVIDER'],'codex')
                    def call(lease):
                        env={**os.environ,**config['env'],'GASTON_SESSION_LEASE':lease}
                        proc=subprocess.Popen([config['command'],*config['args']],cwd=root,env=env,
                                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
                        try:
                            store.record_child(proc.pid)
                            stdout,stderr=proc.communicate(payload,timeout=30)
                        finally:
                            if proc.poll() is None:
                                proc.kill();proc.communicate()
                        self.assertEqual(proc.returncode,0,stderr)
                        replies={x['id']:x['result'] for x in map(json.loads,stdout.splitlines())}
                        tools={x['name']:x for x in replies[1]['tools']}
                        self.assertTrue(tools['git_inspect']['annotations']['readOnlyHint'])
                        self.assertFalse(tools['plan_work'].get('annotations',{}).get('readOnlyHint',False))
                        return json.loads(replies[2]['content'][0]['text'])
                    denied=call('invalid-fixture-lease')
                    self.assertEqual(denied['status'],'blocked',denied)
                    allowed=call(config['env']['GASTON_SESSION_LEASE'])
                    self.assertIn('plan_id',allowed,allowed)
                    self.assertEqual(orch.plan_status(root,allowed['plan_id'])['items'][0]['id'],'inspect')
                self.assertEqual(store.get('codex','reviewer')['id'],sid)

    def test_audit_catches_stale_headings_even_with_valid_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp)/'copy'
            manifest=evolution.manifest(ROOT)
            evolution.snapshot(ROOT,copy,manifest)
            p=copy/'AGENTS.md'
            p.write_text(p.read_text()+'\n## v35 — old instructions\n')
            evolution.rebuild(copy,manifest)
            result=release_audit.audit(copy)
            self.assertEqual(result['status'],'fail')
            self.assertTrue(any('Historical release heading' in x for x in result['failures']))

    def test_audit_refuses_a_runtime_file_the_manifest_lost(self):
        # Installs and updates copy only declared files, so a merge that drops
        # an entry would publish an engine without that module.
        with tempfile.TemporaryDirectory() as tmp:
            copy=Path(tmp)/'copy'
            manifest=evolution.manifest(ROOT)
            evolution.snapshot(ROOT,copy,manifest)
            evolution.rebuild(copy,manifest)
            self.assertEqual(release_audit.audit(copy,publication=True)['status'],'pass')
            path=copy/release_audit.MANIFEST
            declared=json.loads(path.read_text())
            for rel in ('.agentic/orchestration.py','gaston_cli.py'):
                self.assertIn(rel,declared['files'])
                path.write_text(json.dumps({**declared,'files':{k:v for k,v in declared['files'].items() if k!=rel}}))
                self.assertEqual(release_audit.audit(copy,publication=True)['failures'],
                                 ['Runtime file missing from the manifest: '+rel])

    def test_audit_rejects_reintroduced_provider_document_prompt_even_with_valid_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            copy=Path(tmp)/'copy'
            manifest=evolution.manifest(ROOT)
            evolution.snapshot(ROOT,copy,manifest)
            for rel in ('.agentic/context_brief.py','.agents/skills/e2e-feature/SKILL.md'):
                path=copy/rel
                with path.open('a',encoding='utf8') as handle:
                    handle.write('\n# Obsolete instruction: Read AGENTS.md\n')
            evolution.rebuild(copy,manifest)
            result=release_audit.audit(copy)
            self.assertEqual(result['status'],'fail',result)
            for rel in ('.agentic/context_brief.py','.agents/skills/e2e-feature/SKILL.md'):
                self.assertTrue(any('Unexpected provider instruction filename in '+rel in failure
                                    for failure in result['failures']),result)
            self.assertFalse(any('Manifest hash mismatch' in failure for failure in result['failures']),result)

    def test_review_required_even_if_future_manifest_release_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); agent=root/'.agentic';agent.mkdir()
            source=agent/'context_brief.py';source.write_text('def total(a,b): return a-b\n')
            evolution.put(agent/'manifest.json',{'release':'v99','files':{'.agentic/context_brief.py':evolution.digest(source)}})
            edits=[{'path':'.agentic/context_brief.py','before_sha256':evolution.digest(source),'content':'def total(a,b): return a+b\n'}]
            test='import unittest\nclass Regression(unittest.TestCase):\n    def test_one(self): self.assertEqual(1,1)\n'
            with self.assertRaisesRegex(ValueError,'Review exact required source paths'):
                evolution.stage(root,'Fix total','Wrong operator',edits,test)


if __name__ == '__main__':
    unittest.main()
