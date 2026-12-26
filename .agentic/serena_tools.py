"""Required-at-setup, role-local Serena MCP with a narrow semantic read-only surface.

No global MCP registration or auto-download at runtime. Gaston retains edit
scope and verification controls; native tools remain the fallback.
"""
from __future__ import annotations
from project_layout import project_root, project_state, runtime_script, central_mode
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

SEMANTIC_TOOLS = frozenset({'get_symbols_overview','find_symbol','find_referencing_symbols','find_implementations','get_type_hierarchy','get_incoming_calls','get_outgoing_calls'})


def executable(root):
    path=project_state(root)/'local/serena-venv'/('Scripts/serena.exe' if os.name=='nt' else 'bin/serena')
    if path.is_file() and (os.name=='nt' or os.access(path,os.X_OK)):return str(path)
    return shutil.which('serena')


def cli_help(binary):
    """Return the MCP server help text, or an empty string if the CLI cannot run."""
    if not binary:return ''
    try:
        p=subprocess.run([binary,'start-mcp-server','--help'],capture_output=True,text=True,timeout=15)
        return p.stdout if p.returncode==0 else ''
    except (OSError,subprocess.TimeoutExpired):return ''


def supported(binary, help_text=None):
    if help_text is None:help_text=cli_help(binary)
    return all(x in help_text for x in ('--project','--context','--mode','--enable-web-dashboard','--open-web-dashboard'))


def setup(root, *, approved=False):
    root=Path(root); binary=executable(root)
    if supported(binary):return True
    if not approved:return False
    from terminal_ui import command_output
    local=project_state(root)/'local'
    folder=local/'serena-venv'
    bootstrap=local/'serena-bootstrap'
    scripts='Scripts' if os.name=='nt' else 'bin'
    uv=shutil.which('uv')
    env=dict(os.environ)
    # A missing Python 3.13 may be installed by uv into the private project,
    # without modifying the user's application environment or shell PATH.
    env['UV_PYTHON_INSTALL_DIR']=str(local/'serena-python')
    try:
        if not uv:
            private_uv=bootstrap/scripts/('uv.exe' if os.name=='nt' else 'uv')
            bootstrap_python=bootstrap/scripts/('python.exe' if os.name=='nt' else 'python')
            if not private_uv.is_file():
                if not bootstrap_python.is_file():
                    if subprocess.run([sys.executable,'-m','venv',str(bootstrap)],env=env,timeout=180,**command_output()).returncode:return False
                if subprocess.run([str(bootstrap_python),'-m','pip','install','--only-binary=:all:','uv'],env=env,timeout=180,**command_output()).returncode:return False
            if not private_uv.is_file():return False
            uv=str(private_uv)
        python=folder/scripts/('python.exe' if os.name=='nt' else 'python')
        if not python.is_file():
            if subprocess.run([uv,'venv','--python','3.13',str(folder)],env=env,timeout=180,**command_output()).returncode:return False
        if subprocess.run([uv,'pip','install','--upgrade','--python',str(python),'serena-agent'],env=env,timeout=600,**command_output()).returncode:return False
        return supported(executable(root))
    except (OSError,subprocess.TimeoutExpired):return False


def setup_readiness(root, *, interactive, ask, lang='en', required=True):
    """Require compatible Serena in setup; do not auto-download or gate runtime."""
    if supported(executable(root)):
        return True
    if not interactive:
        return False
    question = ('Installer Serena (requis), uv si nécessaire et Python 3.13 dans un environnement privé ? Téléchargements réseau possibles ; aucun paquet global.'
                if lang=='fr' else
                'Install required Serena, uv if missing and Python 3.13 in a private environment? Network downloads may be needed; no global packages.')
    if not required:
        question = ('Installer Serena dans cet espace existant ? Téléchargements réseau possibles.' if lang=='fr' else 'Install Serena in this existing workspace? Network downloads may be needed.')
    return bool(ask(question,default=required,interactive=True,lang=lang) and setup(root,approved=True))


def config(root, provider):
    binary=executable(root)
    if not binary:return None
    return {'type':'stdio','command':sys.executable,'args':[str(runtime_script('serena_tools.py') if central_mode() else Path(root)/'.agentic/serena_tools.py'),provider,binary]}


def codex_args(root):
    conf=config(root,'codex')
    if not conf:return []
    return ['-c','mcp_servers.gaston_serena.command='+json.dumps(conf['command']),'-c','mcp_servers.gaston_serena.args='+json.dumps(conf['args']),'-c','mcp_servers.gaston_serena.startup_timeout_sec=90','-c','mcp_servers.gaston_serena.tool_timeout_sec=120']


def server_args(root,provider,binary,help_text=''):
    # Serena 2.x defaults to a REPL interface that executes Python and hides the
    # individual semantic tools. Older CLIs reject this option and always expose
    # those tools, so select the interface only when the CLI advertises it.
    interface=['--agent-interface','tools'] if '--agent-interface' in help_text else []
    return [binary,'start-mcp-server','--project',str(Path(root).resolve()),'--context','claude-code' if provider=='claude' else 'codex','--mode','no-memories','--enable-web-dashboard','false','--open-web-dashboard','false',*interface]


def safe_call(root,params):
    if not isinstance(params,dict) or params.get('name') not in SEMANTIC_TOOLS:return False
    a=params.get('arguments') or {}
    if not isinstance(a,dict):return False
    # Require explicit source scope for symbol search and reject hidden paths,
    # symlink escapes, toolkit and environment files. Reference searches can
    # still follow the language server's legitimate cross-file references.
    relative=a.get('relative_path')
    if not isinstance(relative,str) or not relative or relative=='.':return False
    path=Path(relative)
    if path.is_absolute() or '..' in path.parts or any(p.startswith('.') for p in path.parts):return False
    try:
        p=(Path(root)/path).resolve(); p.relative_to(Path(root).resolve())
        if not p.exists() or any(q.startswith('.') for q in p.relative_to(Path(root).resolve()).parts):return False
    except (OSError,ValueError):return False
    return True


def filter_response(msg, method):
    if method=='tools/list' and isinstance(msg.get('result'),dict):
        msg['result']['tools']=[x for x in msg['result'].get('tools',[]) if x.get('name') in SEMANTIC_TOOLS]
        msg['result'].pop('nextCursor',None)
    elif method=='initialize' and isinstance(msg.get('result'),dict):
        msg['result']['instructions']='Use bounded semantic source retrieval with explicit relative_path. Native tools for edits, non-code files and fallback. Do not use Serena for project memory, edits or verification.'
        msg['result']['capabilities']={'tools':{}}
    elif method=='tools/call' and isinstance(msg.get('result'),dict):
        # Preserve full output on disk only in Serena's native logs; never flood
        # the agent. Requery with a narrower symbol when a result is too broad.
        if len(json.dumps(msg['result'],ensure_ascii=False))>24000:
            msg['result']={'isError':True,'content':[{'type':'text','text':'Semantic result too broad. Narrow relative_path/name_path and request only required symbol bodies; use native tools if needed.'}]}
    return msg


def record_usage(root,provider,tool,outcome,output_bytes,elapsed):
    if tool not in SEMANTIC_TOOLS:return
    path=project_state(root)/'local/serena-usage.jsonl'
    try:
        path.parent.mkdir(parents=True,exist_ok=True)
        row={'provider':provider,'tool':tool,'outcome':outcome,'output_bytes':output_bytes,'elapsed_ms':round(elapsed*1000),'recorded_at':time.time()}
        # Single small append operation; no raw query, source or tool output.
        fd=os.open(path,os.O_APPEND|os.O_CREAT|os.O_WRONLY|getattr(os,'O_NOFOLLOW',0),0o600)
        try:os.write(fd,(json.dumps(row,separators=(',',':'))+'\n').encode())
        finally:os.close(fd)
    except OSError:pass


def record_startup(root, provider, status, *, exit_code=None):
    # Store only bounded operational metadata, not command arguments, paths,
    # provider output, secrets or source. Separate providers avoid overwrites
    # between Claude and Codex. A later start replaces the previous observation.
    if provider not in ('claude','codex'):return
    from orchestration import put
    try:
        row={'status':status,'recorded_at':time.time()}
        if type(exit_code) is int:row['exit_code']=exit_code
        put(project_state(root)/'local'/f'serena-startup-{provider}.json',row)
    except OSError:pass


def usage_summary(root):
    from collections import Counter
    path=project_state(root)/'local/serena-usage.jsonl';counts=Counter();outcomes=Counter();size=0
    if path.is_file() and not path.is_symlink():
        try:
            with path.open() as stream:
                for line in stream:
                    try:row=json.loads(line)
                    except ValueError:continue
                    if not isinstance(row,dict) or row.get('tool') not in SEMANTIC_TOOLS:continue
                    counts[row['tool']]+=1;outcomes[row.get('outcome','unknown')]+=1;size+=row.get('output_bytes',0) if type(row.get('output_bytes')) is int else 0
        except OSError:pass
    from orchestration import read_record
    startup={provider:read_record(project_state(root)/'local'/f'serena-startup-{provider}.json')
             for provider in ('claude','codex')}
    return {'installed':bool(executable(root)),'calls_observed':sum(counts.values()),'tools':dict(counts),'outcomes':dict(outcomes),'returned_output_bytes':size,
            'startup':startup,'note':'Historical proxy observations only; initialization does not prove language-server success or current availability.'}


def main():
    root=project_root()
    if len(sys.argv)!=3 or sys.argv[1] not in ('claude','codex'):return 2
    provider,binary=sys.argv[1:3]
    help_text=cli_help(binary)
    if not supported(binary,help_text):
        record_startup(root,provider,'unsupported_or_unavailable')
        return 2
    env=dict(os.environ)
    for key in ('GASTON_LEAD_TOKEN','GASTON_READONLY_DATABASE_URL','GASTON_DATABASE_ALLOW_FIXTURE_DATA'):env.pop(key,None)
    try:
        p=subprocess.Popen(server_args(root,provider,binary,help_text),cwd=root,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,bufsize=1)
    except OSError:
        record_startup(root,provider,'spawn_failed')
        return 2
    record_startup(root,provider,'starting')
    initialized=threading.Event()
    pending={}; lock=threading.Lock(); output_lock=threading.Lock()
    def send(msg):
        with output_lock:
            print(json.dumps(msg,ensure_ascii=False),flush=True)
    def read():
        if p.stdout is None:return
        for raw in p.stdout:
            try:msg=json.loads(raw)
            except ValueError:continue
            if not isinstance(msg,dict):continue
            if 'method' in msg:
                # Do not surface server requests/notifications that can trigger
                # unrelated work or repeated model calls.
                if 'id' in msg and p.stdin:
                    with lock:
                        p.stdin.write(json.dumps({'jsonrpc':'2.0','id':msg['id'],'error':{'code':-32601,'message':'Unsupported server request'}})+'\n');p.stdin.flush()
                continue
            with lock:entry=pending.pop(msg.get('id'),None)
            if entry:
                method,tool,started=entry;out=filter_response(msg,method)
                if method=='initialize':
                    ok=isinstance(out.get('result'),dict) and 'error' not in out
                    if ok:initialized.set()
                    record_startup(root,provider,'initialized' if ok else 'initialization_failed')
                if method=='tools/list' and isinstance(out.get('result'),dict) and not out['result'].get('tools'):
                    # A running server without semantic tools is an outage, not readiness.
                    record_startup(root,provider,'no_semantic_tools')
                if method=='tools/call':
                    result=out.get('result',{});record_usage(root,sys.argv[1],tool,'error' if 'error' in out or result.get('isError') else 'returned',len(json.dumps(result,ensure_ascii=False).encode()),time.monotonic()-started)
                send(out)
    reader=threading.Thread(target=read,daemon=True);reader.start()
    try:
        for raw in sys.stdin:
            try:msg=json.loads(raw)
            except ValueError:continue
            if not isinstance(msg,dict):continue
            method=msg.get('method');ident=msg.get('id');params=msg.get('params') or {}
            if method not in ('initialize','notifications/initialized','ping','tools/list','tools/call','notifications/cancelled') or (method=='tools/call' and not safe_call(root,params)):
                if ident is not None:send({'jsonrpc':'2.0','id':ident,'error':{'code':-32602,'message':'Use an approved semantic retrieval tool with explicit workspace source path; native tools remain available.'}})
                continue
            if p.poll() is not None:break
            with lock:
                if ident is not None:pending[ident]=(method,params.get('name') if method=='tools/call' else None,time.monotonic())
                p.stdin.write(json.dumps(msg,ensure_ascii=False)+'\n');p.stdin.flush()
    except (OSError,BrokenPipeError):pass
    finally:
        # Capture a child that died before we closed its input separately
        # from a normal shutdown initiated by the native provider.
        early_exit=p.poll()
        if p.stdin:p.stdin.close()
        try:p.wait(timeout=3)
        except subprocess.TimeoutExpired:p.terminate();p.wait(timeout=5)
        reader.join(timeout=1)
        if early_exit is not None:
            record_startup(root,provider,'child_exited',exit_code=early_exit)
        elif not initialized.is_set():
            record_startup(root,provider,'closed_before_initialization',exit_code=p.returncode)
    return 2 if early_exit is not None and (early_exit!=0 or not initialized.is_set()) else 0

if __name__=='__main__':raise SystemExit(main())
