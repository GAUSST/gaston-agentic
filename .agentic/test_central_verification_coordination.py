"""Real Git fixtures for reservation, conflict and evidence invalidation."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import verification_coordination as c
import orchestration as orch

class CoordinationTests(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory();self.addCleanup(td.cleanup)
        self.root=Path(td.name).resolve()
        for name,files in [('backend',{'pom.xml':'<project/>','gaston-e2e.json':'{}','service.java':'class Service {}'}),('admin',{'package.json':'{"dependencies":{"react":"1"}}','app.ts':'export {}'})]:
            p=self.root/name;p.mkdir()
            for rel,content in files.items():(p/rel).write_text(content)
            subprocess.run(['git','init','-q'],cwd=p,check=True)
            subprocess.run(['git','add','.'],cwd=p,check=True)
            subprocess.run(['git','-c','user.name=Test','-c','user.email=test@example.invalid','commit','-qm','baseline'],cwd=p,check=True)
    def test_disjoint_api_and_frontend(self):
        with patch.object(orch,'active_builders',return_value=[{'task_id':'auth-task','scope':['admin/app.ts']}]):
            with c.reserve(self.root,'api','backend') as r:
                self.assertEqual(r['read_scope'],['backend'])
                self.assertEqual(r['parallel_with'],['auth-task'])
                c.assert_write_allowed(self.root,['admin/app.ts'])
                with self.assertRaises(ValueError):c.assert_write_allowed(self.root,['backend/service.java'])
                with self.assertRaises(c.Busy): 
                    with c.reserve(self.root,'backend','backend'):pass
            self.assertIsNone(c.active(self.root))
    def test_live_cleanup_blocks_competing_checks_not_independent_review(self):
        plan=orch.create_plan(self.root,'Independent and runtime work',[
            {'id':'read','owner':'lead','kind':'inspect','goal':'Inspect contracts'},
            {'id':'runtime','owner':'lead','kind':'inspect','goal':'Run browser suite','requires_idle_workspace':True}])
        pid=plan['plan_id']
        with c.reserve(self.root,'api','backend'):
            status=orch.plan_status(self.root,pid)
            rows={row['id']:row for row in status['items']}
            self.assertTrue(rows['read']['executable'])
            self.assertFalse(rows['runtime']['executable'])
            self.assertIn('active_verification',rows['runtime']['execution_blockers'])
            with self.assertRaisesRegex(ValueError,'verification completion'):
                orch.select_item(self.root,pid,'runtime','lead','inspect')
            with self.assertRaises(c.Busy) as blocked:
                with c.reserve(self.root,'backend','backend'):pass
            self.assertFalse(blocked.exception.fields['recovery_confirmation_possible'])
            self.assertIn('still live',str(blocked.exception))
            orch.inspection(self.root,pid,'read','Reviewed actual contract')
        self.assertTrue(next(row for row in orch.plan_status(self.root,pid)['items'] if row['id']=='runtime')['executable'])

    def test_conflicting_and_integrated_gates_blocked(self):
        with patch.object(orch,'active_builders',return_value=[{'task_id':'worker','scope':['backend/service.java']}]):
            with self.assertRaises(c.Busy):
                with c.reserve(self.root,'api','backend'):pass
        with patch.object(orch,'active_builders',return_value=[{'task_id':'worker','scope':['admin/app.ts']}]):
            with self.assertRaises(c.Busy):
                with c.reserve(self.root,'api','backend',integrated=True):pass
    def test_relevant_fingerprint_only(self):
        before=c.fingerprints(self.root,['backend'])
        self.assertIsNotNone(before)
        (self.root/'admin/app.ts').write_text('export const x=1')
        self.assertEqual(c.fingerprints(self.root,['backend']),before)
        (self.root/'backend/service.java').write_text('class Service { int x; }')
        self.assertNotEqual(c.fingerprints(self.root,['backend']),before)
    def test_scoped_receipt_survives_unrelated_component_edit_not_shared_or_own_inputs(self):
        import acceptance_audit as audit
        folder=orch.project_state(self.root)/'runs'/'scoped-evidence-01'
        orch.put(folder/'task.json',{'goal':'Review two components'})
        paths=['backend/service.java','admin/app.ts']
        orch.put(folder/'build.json',{'changed_files':paths})
        fingerprints=c.fingerprints(self.root,['backend'])
        self.assertIsNotNone(fingerprints)
        row=audit.record(folder,'api',{'status':'pass','project':'backend','managed_application':True},
                         parameters={'project':'backend','verification_scope_fingerprints':fingerprints,
                                     'scoped_task_context':audit.scoped_task_context(folder)})
        admin=self.root/'admin/app.ts'
        admin.write_text('export const x=1')
        self.assertEqual([e['id'] for e in audit.current(folder)],[row['id']])
        shared=self.root/'shared.json';shared.write_text('{}')
        orch.put(folder/'build.json',{'changed_files':paths+['shared.json']})
        self.assertEqual(audit.current(folder),[])
        orch.put(folder/'build.json',{'changed_files':paths})
        orch.put(folder/'task.json',{'goal':'Different task contract'})
        self.assertEqual(audit.current(folder),[])
        orch.put(folder/'task.json',{'goal':'Review two components'})
        (self.root/'backend/service.java').write_text('class Service { int x; }')
        self.assertEqual(audit.current(folder),[])

    def test_declared_cross_repo_dependency_blocks_parallel(self):
        (self.root/'backend/gaston-e2e.json').write_text(json.dumps({'read_projects':['admin']}))
        with patch.object(orch,'active_builders',return_value=[{'task_id':'worker','scope':['admin/app.ts']}]):
            with self.assertRaises(c.Busy):
                with c.reserve(self.root,'api','backend'):pass
    def test_dead_verification_reservation_preserves_cleanup_without_blocking_edits(self):
        row={'owner_state':'dead','read_scope':['backend'],'project':'backend'}
        with patch.object(c,'active',return_value=row),patch.object(c,'_recover_proven_windows_job',return_value=False):
            c.assert_write_allowed(self.root,['backend/service.java'])
            with self.assertRaises(c.Busy):
                with c.reserve(self.root,'backend','backend'):pass
        for state in ('live','unknown'):
            with patch.object(c,'active',return_value={**row,'owner_state':state}):
                with self.assertRaises(ValueError):c.assert_write_allowed(self.root,['backend/service.java'])

    def test_reservation_released_on_failure(self):
        with self.assertRaises(RuntimeError):
            with c.reserve(self.root,'backend','backend'):raise RuntimeError('failed')
        self.assertIsNone(c.active(self.root))

    def _lead_task(self, scope=None, snapshot=False):
        scope = scope or ['backend/service.java']
        tid = 'task-lead-rollback-01'
        plan_id = orch.create_plan(self.root, 'Diagnose service', [
            {'id':'diagnose','owner':'lead','kind':'implement','goal':'Investigate service',
             'paths':scope,'acceptance_criteria':['Actual behavior is verified']},
        ])['plan_id']
        plan = orch.get_plan(self.root,plan_id)
        folder = orch.project_state(self.root)/'runs'/tid
        orch.put(folder/'task.json',{'owner':'lead','write_scope':scope,
                                     'work_plan_id':plan_id,'work_item_id':'diagnose'})
        orch.put(folder/'build.json',{'status':'in_progress','changed_files':[]})
        if snapshot:
            orch.snapshot_native_lead_scope(self.root,folder)
            self.assertIn('rollback_snapshot',orch.read_record(folder/'native-lead-baseline.json'))
        orch.put(folder/'state.json',{'stage':'lead_implementing','lead_verified':False})
        orch.bind(self.root,plan,plan['items']['diagnose'],tid)
        return folder,plan_id

    def _assert_blocked(self):
        with self.assertRaises(c.Busy) as exc:
            with c.reserve(self.root,'backend','backend'):
                self.fail('Overlapping verification must not start')
        self.assertEqual(exc.exception.fields['blocker'],'workspace_not_idle')
        self.assertTrue(any('recovery_hint' in worker for worker in exc.exception.fields['active_builder_tasks']))

    def test_legacy_rollback_releases_workspace_and_preserves_history(self):
        folder,plan_id=self._lead_task()
        source=self.root/'backend/service.java'
        original=source.read_bytes()
        orch.apply_edits(self.root,folder,[{'path':'backend/service.java',
            'before_sha256':orch.digest(source),'content':'class Service { int x; }'}],'implementation')
        build=orch.read_record(folder/'build.json')
        build['changed_files']=['backend/service.java']
        orch.put(folder/'build.json',build)
        source.write_bytes(original)
        unrelated=self.root/'admin/app.ts'
        unrelated.write_text('export const unrelated = 1')
        ledger=(folder/'lead-edits.json').read_bytes()
        report=(folder/'build.json').read_bytes()
        self._assert_blocked()
        with self.assertRaisesRegex(ValueError,'explicitly cancelled'):
            orch.abandon_empty_lead_task(self.root,folder.name,'Diagnosis cancelled')
        result=orch.abandon_empty_lead_task(self.root,folder.name,'Developer cancelled and reverted',
                                           developer_confirmed=True)
        self.assertEqual(result['stage'],'abandoned')
        self.assertEqual(result['proof'],'legacy_clean_scope')
        state=orch.read_record(folder/'state.json')
        self.assertFalse(state['lead_verified'])
        self.assertFalse(state['resumable'])
        self.assertEqual(state['abandonment_evidence']['historical_paths'],['backend/service.java'])
        self.assertEqual((folder/'lead-edits.json').read_bytes(),ledger)
        self.assertEqual((folder/'build.json').read_bytes(),report)
        item=orch.get_plan(self.root,plan_id)['items']['diagnose']
        self.assertNotIn('task_id',item)
        self.assertEqual(item['abandoned_tasks'],[folder.name])
        self.assertEqual(orch.item_status(self.root,item),'pending')
        self.assertFalse(orch.plan_status(self.root,plan_id)['all_items_done'])
        self.assertEqual(source.read_bytes(),original)
        self.assertEqual(unrelated.read_text(),'export const unrelated = 1')
        with c.reserve(self.root,'backend','backend'):
            pass
        with self.assertRaisesRegex(ValueError,'abandoned'):
            orch.apply_edits(self.root,folder,[{'path':'backend/service.java',
                'before_sha256':orch.digest(source),'content':'class Service { int y; }'}],'implementation')

    def test_remaining_unstaged_or_staged_only_changes_still_block(self):
        folder,_=self._lead_task()
        source=self.root/'backend/service.java'
        original=source.read_bytes()
        source.write_text('class Service { int x; }')
        with self.assertRaisesRegex(ValueError,'scope is not clean'):
            orch.abandon_empty_lead_task(self.root,folder.name,'Cancelled',developer_confirmed=True)
        subprocess.run(['git','add','service.java'],cwd=source.parent,check=True)
        source.write_bytes(original)
        # The worktree matches HEAD, but the index still contains a change.
        with self.assertRaisesRegex(ValueError,'scope is not clean'):
            orch.abandon_empty_lead_task(self.root,folder.name,'Cancelled',developer_confirmed=True)
        self._assert_blocked()
        self.assertEqual(orch.read_record(folder/'state.json')['stage'],'lead_implementing')

    def test_snapshot_preserves_preexisting_staged_and_dirty_content(self):
        source=self.root/'backend/service.java'
        source.write_text('class Service { int staged; }')
        subprocess.run(['git','add','service.java'],cwd=source.parent,check=True)
        source.write_text('class Service { int developer; }')
        original=source.read_bytes()
        folder,_=self._lead_task(snapshot=True)
        orch.apply_edits(self.root,folder,[{'path':'backend/service.java',
            'before_sha256':orch.digest(source),'content':'class Service { int proposed; }'}],'implementation')
        with self.assertRaisesRegex(ValueError,'original Git baseline'):
            orch.abandon_empty_lead_task(self.root,folder.name,'Cancelled',developer_confirmed=True)
        source.write_bytes(original)
        index_before=subprocess.run(['git','diff','--cached','--binary','HEAD'],
                                    cwd=source.parent,capture_output=True,check=True).stdout
        result=orch.abandon_empty_lead_task(self.root,folder.name,'Developer reverted proposal',
                                           developer_confirmed=True)
        self.assertEqual(result['proof'],'scoped_git_baseline')
        self.assertEqual(source.read_bytes(),original)
        self.assertEqual(subprocess.run(['git','diff','--cached','--binary','HEAD'],
                         cwd=source.parent,capture_output=True,check=True).stdout,index_before)
        with c.reserve(self.root,'backend','backend'):
            pass

    def test_snapshot_detects_new_unrecorded_native_file(self):
        scope=['backend/service.java','backend/new.java']
        folder,_=self._lead_task(scope=scope,snapshot=True)
        new=self.root/'backend/new.java'
        new.write_text('class New {}')
        with self.assertRaisesRegex(ValueError,'original Git baseline'):
            orch.abandon_empty_lead_task(self.root,folder.name,'Cancelled',developer_confirmed=True)
        new.unlink()
        self.assertEqual(orch.abandon_empty_lead_task(self.root,folder.name,'No implementation needed')['stage'],'abandoned')

    def test_missing_git_scope_and_unresolved_observations_fail_closed(self):
        folder,_=self._lead_task(scope=['backend/service.java','outside.txt'])
        with self.assertRaisesRegex(ValueError,'covering the full Lead scope'):
            orch.abandon_empty_lead_task(self.root,folder.name,'Cancelled',developer_confirmed=True)
        task=orch.read_record(folder/'task.json')
        task['write_scope']=['backend/service.java']
        orch.put(folder/'task.json',task)
        build=orch.read_record(folder/'build.json')
        build['scope_review_required']=['outside.txt']
        orch.put(folder/'build.json',build)
        with self.assertRaisesRegex(ValueError,'pending scope observations'):
            orch.abandon_empty_lead_task(self.root,folder.name,'Cancelled',developer_confirmed=True)
        self._assert_blocked()

    def test_abandoned_task_cannot_be_validated_or_reopened(self):
        import verification_mcp as vm
        folder,_=self._lead_task(snapshot=True)
        orch.abandon_empty_lead_task(self.root,folder.name,'No edits required')
        with patch.object(vm,'ROOT',self.root),patch.object(vm,'_authorized_delegate',return_value=True):
            self.assertFalse(vm._checkpoint_current(folder))
            check=vm.run_task_acceptance_check(folder.name,'backend',project='backend')
            self.assertEqual(check['status'],'blocked')
            self.assertIn('retired',check['reason'].lower())
            result=vm.finalize_delegated_task(folder.name,reviewed=True,review_notes='Inspected')
            self.assertEqual(result['status'],'blocked')
            self.assertIn('abandoned',result['reason'].lower())
        self.assertEqual(orch.read_record(folder/'state.json')['stage'],'abandoned')
