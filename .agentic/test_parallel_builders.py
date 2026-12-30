"""Several Builders at once: which work may start together, and whose change is whose."""
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest

import native_hooks
import orchestration as orch
import parallel_builders as pb
import session_store
import task_runtime
import wait_guard
from project_layout import project_state
from session_store import Store
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
IDS = [f'00000000-0000-4000-8000-00000000000{n}' for n in range(5)]


class Project(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        (self.root/'.agentic/local').mkdir(parents=True)

    def file(self, name, text='{}'):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf8')

    def task(self, tid, scope, stage='implementing', attempt='a'*32, **extra):
        folder = project_state(self.root)/'runs'/tid
        folder.mkdir(parents=True)
        orch.put(folder/'task.json', {'goal': tid, 'write_scope': scope})
        orch.put(folder/'state.json', {'stage': stage})
        orch.put(folder/'worker-launch.json', {'attempt': attempt, 'started_at': time.time(), **extra})
        return folder

    def code(self, left, right):
        found = pb.collision(self.root, left, right)
        return found and found[0]


class CollisionTests(Project):
    def test_separate_applications_do_not_collide(self):
        self.file('web/package.json', '{"dependencies":{"react":"1"}}')
        self.file('api/pom.xml', '<project/>')
        self.file('mobile/pubspec.yaml', 'name: m\ndependencies:\n  flutter:\n    sdk: flutter\n')
        self.file('mobile/android/build.gradle', '')
        self.assertIsNone(self.code(['web/src'], ['api/src/main/java']))
        self.assertIsNone(self.code(['web/src'], ['mobile/lib']))
        self.assertEqual(self.code(['mobile/lib'], ['mobile/android/app']), 'same_application')

    def test_one_application_takes_one_builder_even_for_separate_files(self):
        self.file('web/package.json', '{"dependencies":{"react":"1"}}')
        self.assertEqual(self.code(['web/src/a'], ['web/src/b']), 'same_application')
        self.assertEqual(self.code(['web/src'], ['web/src/b.ts']), 'overlapping_builder_scope')
        self.assertEqual(self.code(['web/src'], []), 'unknown_scope')

    def test_modules_built_together_are_one_application(self):
        self.file('pom.xml', '<project><modules/></project>')
        self.file('orders/pom.xml', '<project/>')
        self.file('billing/pom.xml', '<project/>')
        self.assertEqual(self.code(['orders/src'], ['billing/src']), 'same_application')

    def test_a_root_package_that_only_starts_the_applications_does_not_join_them(self):
        self.file('package.json', '{"scripts":{"dev":"concurrently"},"devDependencies":{"concurrently":"9"}}')
        self.file('web/package.json', '{"dependencies":{"react":"1"}}')
        self.file('api/package.json', '{"dependencies":{"express":"5"}}')
        self.assertIsNone(self.code(['web/src'], ['api/src']))
        self.file('package.json', '{"workspaces":["web","api"]}')
        self.assertEqual(self.code(['web/src'], ['api/src']), 'same_application')

    def test_an_application_built_from_another_waits_for_it(self):
        self.file('web/package.json', '{"dependencies":{"ui":"file:../ui"}}')
        self.file('ui/package.json', '{"dependencies":{"react":"1"}}')
        self.assertEqual(self.code(['web/src'], ['ui/src']), 'linked_application')
        self.assertEqual(self.code(['ui/src'], ['web/src']), 'linked_application')

    def test_new_project_is_told_apart_by_folder(self):
        self.assertIsNone(self.code(['web/src'], ['api/src']))
        self.assertIsNone(self.code(['apps/web'], ['apps/api']))
        self.assertEqual(self.code(['src/a'], ['tests/b']), 'same_application')

    def test_no_more_builders_than_conversations(self):
        running = [{'task_id': f'task-000{n}', 'scope': [f'app{n}/src']} for n in range(pb.MAX_BUILDERS)]
        self.assertEqual(pb.refusal(self.root, ['other/src'], running=running)['blocker'], 'builder_limit')
        self.assertIsNone(pb.refusal(self.root, ['other/src'], running=running[1:]))

    def test_start_together_never_offers_two_items_that_collide(self):
        items = [{'id': 'a', 'paths': ['web/a']}, {'id': 'b', 'paths': ['web/b']}, {'id': 'c', 'paths': ['api/c']}]
        self.assertEqual(pb.start_together(self.root, items, []), ['a', 'c'])


class ConversationTests(Project):
    def setUp(self):
        super().setUp()
        orch.put(self.root/'.agentic/config.json', {'preferences': {'builder': 'claude', 'reviewer': 'claude'}})

    def bind(self, slot, tid):
        orch.put(pb.context_file(self.root, 'claude', slot), {'session_id': IDS[0], 'task_id': tid, 'recorded_at': 1})

    def test_correction_returns_to_its_own_conversation(self):
        folder = self.task('task-web-01', ['web/src'], stage='changes_requested')
        self.bind('builder-2', 'task-web-01')
        self.assertEqual(pb.choose_slot(self.root, folder), 'builder-2')

    def test_new_task_leaves_a_conversation_that_an_open_task_may_need(self):
        self.task('task-web-01', ['web/src'], stage='awaiting_lead_review')
        self.bind('builder', 'task-web-01')
        self.assertEqual(pb.choose_slot(self.root, self.task('task-api-01', ['api'], stage='queued')), 'builder-2')

    def test_every_builder_conversation_is_enrolled_as_a_builder(self):
        store = Store(self.root)
        for slot, sid in zip(session_store.BUILDER_SLOTS, IDS):
            store.bind('claude', sid, status='ready', role=slot)
        for slot, sid in zip(session_store.BUILDER_SLOTS, IDS):
            self.assertEqual(store.enrolled_role('claude', sid), 'builder')
            self.assertEqual(store.enrolled_slot('claude', sid), slot)


class AttributionTests(Project):
    def pair(self):
        web = self.task('task-web-01', ['web/src'])
        api = self.task('task-api-01', ['api/src'])
        orch.put(web/pb.RECORD, {'tasks': ['task-api-01']})
        return web, api

    def test_other_builders_changes_are_not_questioned(self):
        web, _ = self.pair()
        found = pb.changes_by_others(self.root, web, ['api/src/a.py', 'api/README.md', 'notes.txt'])
        self.assertEqual(found, {'api/src/a.py': 'task-api-01', 'api/README.md': 'task-api-01'})

    def test_a_change_this_builder_reported_stays_its_own(self):
        web, _ = self.pair()
        self.assertEqual(pb.changes_by_others(self.root, web, ['api/src/a.py'], reported=['api/src/a.py']), {})

    def test_two_tasks_in_the_other_application_are_told_apart(self):
        web, _ = self.pair()
        self.task('task-api-02', ['api/more'])
        orch.put(web/pb.RECORD, {'tasks': ['task-api-01', 'task-api-02']})
        self.assertEqual(pb.changes_by_others(self.root, web, ['api/more/b.py']), {'api/more/b.py': 'task-api-02'})

    def test_builders_that_never_overlapped_are_not_blamed(self):
        web, _ = self.pair()
        orch.put(web/pb.RECORD, {'tasks': []})
        self.assertEqual(pb.changes_by_others(self.root, web, ['api/src/a.py']), {})

    def test_direct_edit_of_another_builders_file_is_refused(self):
        web, api = self.pair()
        event = {'tool_name': 'Write', 'tool_input': {'file_path': str(self.root/'api/src/a.py')}}
        mine = {'tool_name': 'Write', 'tool_input': {'file_path': str(self.root/'web/src/a.ts')}}
        with patch.object(native_hooks, 'ROOT', self.root), patch.dict(os.environ, {'GASTON_BUILDER_TASK_ID': web.name}):
            native_hooks.block_native_builder_tool(mine)
            with self.assertRaises(SystemExit):
                native_hooks.block_native_builder_tool(event)
            orch.put(api/'state.json', {'stage': 'awaiting_lead_review'})
            native_hooks.block_native_builder_tool(event)


class WaitingTests(Project):
    def test_first_finished_builder_is_returned_and_the_rest_stop_waiting(self):
        web, api = self.task('task-web-01', ['web']), self.task('task-api-01', ['api'])

        def worker(folder, *, cancel_event, progress=None, **_):
            if folder == api:
                return {'status': 'ready', 'builder_finished': True}
            cancel_event_wait(cancel_event)
            return {'status': 'cancelled'}

        def cancel_event_wait(event):
            deadline = time.monotonic()+10
            while not event.is_set() and time.monotonic() < deadline:
                time.sleep(.01)
        with patch.object(task_runtime, 'wait_worker', worker):
            self.assertEqual(task_runtime.wait_first([web, api]), api)
            cancelled = threading.Event()
            cancelled.set()
            self.assertIsNone(task_runtime.wait_first([web], cancel_event=cancelled))

    def test_lead_is_reminded_once_of_all_and_again_after_progress(self):
        folders = [self.task(f'task-{name}-01', [name]) for name in ('web', 'api')]
        for folder in folders:
            wait_guard.begin(folder, 'a'*32, 'lease')
        reason = wait_guard.stop_reason(self.root, 'lease')
        self.assertIn('task_ids=[', reason)
        for folder in folders:
            self.assertIn(folder.name, reason)
        self.assertIsNone(wait_guard.stop_reason(self.root, 'lease'))
        wait_guard.finish(folders[0], 'lease', 'a'*32, {'status': 'ready', 'builder_finished': True})
        wait_guard.finish(folders[1], 'lease', 'a'*32, {'status': 'other_builder_finished'})
        self.assertTrue(wait_guard.collected(folders[0], 'lease'))
        self.assertIn('task_id="task-api-01"', wait_guard.stop_reason(self.root, 'lease'))


# A stand-in for Claude Code. It edits the task's files, then reports.
BUILDER = r'''
import json,os,pathlib,re,sys,time
if '--version' in sys.argv:print('2.1.358 (Claude Code)');sys.exit()
sys.stdin.read()
folder=pathlib.Path('.gaston/runs')/os.environ['GASTON_BUILDER_TASK_ID']
scope=json.loads((folder/'task.json').read_text())['write_scope'][0]
sid=sys.argv[sys.argv.index('--resume' if '--resume' in sys.argv else '--session-id')+1]
started=time.time();name=f'{scope}/made-{int(started*1000)}.js'
pathlib.Path(scope).mkdir(parents=True,exist_ok=True);pathlib.Path(name).write_text(sid)
seen=pathlib.Path(os.environ['BUILDER_LOG']).with_name('started');seen.mkdir(exist_ok=True)
(seen/f"{scope.split('/')[0]}{len(list(seen.iterdir()))}").write_text('')
# The website is still in work until the API's correction has started.
wanted={'web/src':('api',2),'api/src':('web',1)}[scope];limit=time.time()+60
while len(list(seen.glob(wanted[0]+'*')))<wanted[1] and time.time()<limit:time.sleep(.05)
time.sleep(.3)
store=pathlib.Path.home()/'.claude/projects/p';store.mkdir(parents=True,exist_ok=True);(store/(sid+'.jsonl')).write_text('{}\n')
with open(os.environ['BUILDER_LOG'],'a') as log:log.write(json.dumps({'scope':scope,'sid':sid,'resumed':'--resume' in sys.argv,'start':started,'end':time.time()})+'\n')
print(json.dumps({'type':'result','subtype':'success','structured_output':{'status':'done','questions':[],'summary':'ok','changed_files':[name],'remaining_risks':[]},'usage':{}}))
'''

LEAD = r'''
import json,os,pathlib,sys,uuid
root=pathlib.Path.cwd();sys.path.insert(0,sys.argv[1])
from project_layout import initialize_project
initialize_project(root,engine_version='3.0.0');local=root/'.gaston/local';local.mkdir(exist_ok=True)
(local/'lead-verification-token').write_text(os.environ['GASTON_LEAD_TOKEN'])
(root/'.gaston/config.json').write_text(json.dumps({'preferences':{'builder':'claude','reviewer':'claude'},'models':{'claude_builder':'claude-sonnet-5-6','claude_reviewer':'claude-opus-5-6'},'policy_files':[]}))
(local/'setup-status.json').write_text(json.dumps({'ready':True,'project':str(root),'state':'complete'}))
import eng,workspace_git,verification_mcp as server
eng.SESSIONS.bind('claude',str(uuid.uuid4()),status='ready',role='reviewer');workspace_git.prepare_tracking(root)
out=[]
def call(name,**args):
    out.append(json.loads(server.handle({'method':'tools/call','params':{'name':name,'arguments':args}})['content'][0]['text']));return out[-1]
item=lambda key,path:{'id':key,'owner':'builder','kind':'implement','goal':key,'paths':[path],'acceptance_criteria':['ok'],'depends_on':[]}
plan=call('plan_work',goal='All',items=[item('web','web/src'),item('web-more','web/more'),item('api','api/src')])
start=lambda key:call('delegate_to_builder',goal=key,plan_id=plan['plan_id'],item_id=key,preflight='read')
web,refused,api=start('web'),start('web-more'),start('api')
if 'task_id' not in web or 'task_id' not in api:sys.exit(json.dumps([web,api]))
first=call('wait_for_builder',task_ids=[web['task_id'],api['task_id']])
call('request_builder_revision',task_id=api['task_id'],feedback='again',failure_kind='implementation',root_cause='x',reproduction='y')
left=[web['task_id'],api['task_id']]
while left:left=call('wait_for_builder',task_ids=left).get('still_to_collect',[])
builds={key:json.loads((root/'.gaston/runs'/task['task_id']/'build.json').read_text()) for key,task in (('web',web),('api',api))}
pathlib.Path('result.json').write_text(json.dumps({'plan':plan,'refused':refused,'first':first,'api':api,'web':web,'builds':builds,'all':out}))
'''


@unittest.skipIf(os.name == 'nt', 'The stand-in provider is a POSIX script')
class PlayedRunTests(unittest.TestCase):
    def test_two_builders_work_at_once_and_a_correction_joins_them(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            project, tools = base/'project', base/'bin'
            tools.mkdir()
            for name, text in {'web/package.json': '{"dependencies":{"react":"1"}}',
                               'api/package.json': '{"dependencies":{"express":"5"}}'}.items():
                (project/name).parent.mkdir(parents=True)
                (project/name).write_text(text)
            provider = tools/'claude'
            provider.write_text(f'#!{sys.executable}\n{BUILDER}')
            provider.chmod(provider.stat().st_mode | stat.S_IXUSR)
            log = base/'builders.jsonl'
            env = {'PATH': f'{tools}{os.pathsep}{os.environ["PATH"]}', 'HOME': str(base), 'GASTON_ENGINE_PROJECT': str(project),
                   'GASTON_ENGINE_MODE': 'central', 'GASTON_LEAD_TOKEN': 't'*48, 'GASTON_SESSION_LEASE': 'lease',
                   'BUILDER_LOG': str(log)}
            done = subprocess.run([sys.executable, '-c', LEAD, str(HERE)], cwd=project, env=env, text=True,
                                  capture_output=True, timeout=120)
            self.assertEqual(done.returncode, 0, done.stdout[-3000:]+done.stderr[-3000:])
            got = json.loads((project/'result.json').read_text())
            runs = [json.loads(line) for line in log.read_text().splitlines()]
        self.assertEqual(got['plan']['builders_can_start_together'], ['web', 'api'])
        self.assertEqual(got['refused']['blocker'], 'same_application')
        self.assertEqual(got['first']['task_id'], got['api']['task_id'])
        self.assertEqual(got['first']['still_to_collect'], [got['web']['task_id']])
        web, first, again = [next(r for r in runs if r['scope'] == 'web/src'), *[r for r in runs if r['scope'] == 'api/src']]
        self.assertLess(first['start'], web['end'])
        self.assertLess(web['start'], first['end'])
        self.assertLess(again['start'], web['end'])
        self.assertEqual((again['resumed'], again['sid']), (True, first['sid']))
        self.assertNotEqual(web['sid'], first['sid'])
        for key, build in got['builds'].items():
            self.assertTrue(build['changed_files'])
            self.assertTrue(all(name.startswith(key+'/src/') for name in build['changed_files']), build['changed_files'])
            self.assertFalse(build.get('scope_review_required'))


if __name__ == '__main__':
    unittest.main()
