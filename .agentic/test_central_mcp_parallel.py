"""Real stdio server: a long verification cannot block another tool or ping."""
from pathlib import Path
import json
import os
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest

class MCPParallelTests(unittest.TestCase):
    def test_deadline_returns_once_even_when_verification_cleanup_is_stuck(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            code="""import sys,time
from pathlib import Path
import verification_mcp as vm
vm.LOCAL=Path(sys.argv[1])
vm._recover_abandoned_emulator=lambda:None
vm._cleanup_on_exit=lambda:None
vm.verification_reply_deadline=lambda req:.2
def handle(req,**kwargs):
    if req.get('method')=='tools/call':
        event=kwargs['cancel_event']
        assert event.wait(3), 'deadline did not request cancellation'
        time.sleep(.4)
        (vm.LOCAL/'returned').touch()
        return {'late':True}
    return {'responsive':True}
vm.handle=handle
vm.main()
"""
            # Import the engine from its own directory: self-repair validation
            # runs this suite without PYTHONPATH.
            proc=subprocess.Popen([sys.executable,'-c',code,tmp],cwd=Path(__file__).resolve().parent,stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
            def send(req):
                proc.stdin.write(json.dumps({'jsonrpc':'2.0',**req})+'\n');proc.stdin.flush()
            lines=queue.Queue()
            threading.Thread(target=lambda:[lines.put(json.loads(line)) for line in proc.stdout],daemon=True).start()
            try:
                send({'id':1,'method':'tools/call','params':{'name':'run_task_acceptance_check','arguments':{'kind':'web'}}})
                reply=lines.get(timeout=5)
                self.assertEqual(reply['id'],1)
                self.assertEqual(json.loads(reply['result']['content'][0]['text'])['reason_code'],'VERIFICATION_DEADLINE')
                self.assertFalse((root/'returned').exists())
                send({'id':2,'method':'ping'})
                self.assertEqual(lines.get(timeout=5)['id'],2)
                proc.stdin.close()
                proc.wait(timeout=5)
                self.assertTrue((root/'returned').exists())
                with self.assertRaises(queue.Empty):lines.get(timeout=.2)
            finally:
                if proc.poll() is None:proc.kill();proc.wait(timeout=5)
                for stream in (proc.stdin,proc.stdout,proc.stderr):
                    if stream and not stream.closed:stream.close()

    def test_ping_and_inspection_while_verification_in_flight(self):
        td=tempfile.TemporaryDirectory();self.addCleanup(td.cleanup)
        root=Path(td.name);entered=root/'entered';release=root/'release'
        code="""import sys,time
from pathlib import Path
import verification_mcp as vm
vm._recover_abandoned_emulator=lambda:None
vm._cleanup_on_exit=lambda:None
entered,release=map(Path,sys.argv[1:3])
def handle(req,**kwargs):
    if req.get('params',{}).get('name')=='run_task_acceptance_check':
        entered.write_text('running')
        limit=time.monotonic()+12
        while not release.exists() and time.monotonic()<limit:time.sleep(.02)
        return {'completed':release.exists()}
    return {'responsive':True}
vm.handle=handle
vm.main()
"""
        env={**os.environ,'PYTHONPATH':str(Path(__file__).resolve().parent)}
        proc=subprocess.Popen([sys.executable,'-c',code,str(entered),str(release)],env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,bufsize=1)
        def cleanup():
            release.touch()
            if proc.stdin:proc.stdin.close()
            try:proc.wait(timeout=15)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
            proc.stdout.close()
        self.addCleanup(cleanup)
        lines=queue.Queue()
        def read():
            for line in proc.stdout:lines.put(json.loads(line))
        threading.Thread(target=read,daemon=True).start()
        def send(id,method,name=None):
            req={'jsonrpc':'2.0','id':id,'method':method}
            if name:req['params']={'name':name,'arguments':{}}
            proc.stdin.write(json.dumps(req)+'\n');proc.stdin.flush()
        send(1,'tools/call','run_task_acceptance_check')
        limit=time.monotonic()+5
        while not entered.exists() and time.monotonic()<limit:time.sleep(.02)
        self.assertTrue(entered.exists())
        send(2,'ping')
        send(3,'tools/call','work_plan_status')
        self.assertEqual({lines.get(timeout=5)['id'],lines.get(timeout=5)['id']},{2,3})
        release.touch()
        result=lines.get(timeout=5)
        self.assertEqual(result['id'],1)
        self.assertTrue(result['result']['completed'])



    def test_one_builder_subscription_per_task_and_honest_progress(self):
        td=tempfile.TemporaryDirectory();self.addCleanup(td.cleanup)
        root=Path(td.name);entered=root/'entered';release=root/'release'
        code="""import sys,time
from pathlib import Path
import verification_mcp as vm
vm._recover_abandoned_emulator=lambda:None
vm._cleanup_on_exit=lambda:None
entered,release=map(Path,sys.argv[1:3])
def handle(req,**kwargs):
    if req.get('params',{}).get('name')=='wait_for_builder':
        with entered.open('a') as f:f.write(str(req['id'])+'\\n')
        if kwargs.get('progress'):kwargs['progress'](120,'implementing')
        event=kwargs['cancel_event']
        limit=time.monotonic()+12
        while not release.exists() and not event.is_set() and time.monotonic()<limit:time.sleep(.02)
        return {'completed':release.exists()}
    return {'responsive':True}
vm.handle=handle
vm.main()
"""
        env={**os.environ,'PYTHONPATH':str(Path(__file__).resolve().parent)}
        proc=subprocess.Popen([sys.executable,'-c',code,str(entered),str(release)],env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,bufsize=1)
        def cleanup():
            release.touch()
            if proc.stdin:proc.stdin.close()
            try:proc.wait(timeout=15)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
            proc.stdout.close()
        self.addCleanup(cleanup)
        lines=queue.Queue()
        def read():
            for line in proc.stdout:lines.put(json.loads(line))
        threading.Thread(target=read,daemon=True).start()
        def send(req):
            proc.stdin.write(json.dumps({'jsonrpc':'2.0',**req})+'\n');proc.stdin.flush()
        def wait_request(id,task):
            send({'id':id,'method':'tools/call','params':{'name':'wait_for_builder',
                  'arguments':{'task_id':task},'_meta':{'progressToken':id}}})
        wait_request(1,'task-12345678')
        progress=lines.get(timeout=5)
        self.assertEqual(progress['method'],'notifications/progress')
        self.assertNotIn('total',progress['params'])
        self.assertIn('waiting 120s',progress['params']['message'])
        wait_request(2,'task-12345678')
        # Duplicates attach without returning a premature pending result.
        send({'id':20,'method':'ping'})
        self.assertEqual(lines.get(timeout=5)['id'],20)
        self.assertEqual(entered.read_text().splitlines(),['1'])
        # Independent tasks retain independent waits.
        wait_request(3,'task-87654321')
        self.assertEqual(lines.get(timeout=5)['params']['progressToken'],3)
        # Cancellation of the original subscriber preserves attached duplicates.
        send({'method':'notifications/cancelled','params':{'requestId':1}})
        wait_request(4,'task-12345678')
        send({'id':21,'method':'ping'})
        self.assertEqual(lines.get(timeout=5)['id'],21)
        self.assertEqual(set(entered.read_text().splitlines()),{'1','3'})
        # Cancel every subscriber; a subsequent request starts a fresh wait.
        send({'method':'notifications/cancelled','params':{'requestId':2}})
        send({'method':'notifications/cancelled','params':{'requestId':4}})
        wait_request(5,'task-12345678')
        self.assertEqual(lines.get(timeout=5)['params']['progressToken'],5)
        wait_request(6,'task-12345678')
        send({'id':22,'method':'ping'})
        self.assertEqual(lines.get(timeout=5)['id'],22)
        self.assertEqual(set(entered.read_text().splitlines()),{'1','3','5'})
        release.touch()
        completed=[lines.get(timeout=5) for _ in range(3)]
        self.assertEqual({r['id'] for r in completed},{3,5,6})
        self.assertTrue(all(r['result']['completed'] for r in completed))
