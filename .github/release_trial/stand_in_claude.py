"""Stand-in for the `claude` command in a release trial.

`dev` finds this instead of Claude Code. Opened as the Lead, it uses the Gaston
server that `dev` configured, exactly as Claude Code would, and plays one journey.
Started as a Builder, it makes the edits the journey asked for. No model is called.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import uuid

HERE = Path(__file__).resolve().parent


def state(name):
    """Files of the trial, outside the project, one per project folder."""
    return HERE / 'state' / name


class Server:
    """One open connection to Gaston's own server, as a Claude Code session has."""

    def __init__(self, config, log):
        entry = config['mcpServers']['gaston_verify']
        self.errors = open(log, 'w', encoding='utf-8')
        self.process = subprocess.Popen(
            [entry['command'], *entry['args']], env={**os.environ, **entry.get('env', {})},
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.errors, text=True, encoding='utf-8')
        self.number = 0
        self.calls = []
        self.request('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}})
        self.tools = {tool['name']: tool for tool in self.request('tools/list', {})['tools']}

    def request(self, method, params, seconds=240):
        self.number += 1
        self.process.stdin.write(json.dumps(
            {'jsonrpc': '2.0', 'id': self.number, 'method': method, 'params': params}) + '\n')
        self.process.stdin.flush()
        # A server that never answers must fail the trial, not hang it.
        timer = threading.Timer(seconds, self.process.kill)
        timer.start()
        try:
            while True:
                line = self.process.stdout.readline()
                if not line:
                    raise RuntimeError(f'Gaston stopped or did not answer within {seconds}s: {method} '
                                       f'{params.get("name", "")}')
                message = json.loads(line)
                if message.get('id') == self.number:
                    return message.get('result', message)
        finally:
            timer.cancel()

    def call(self, name, arguments, seconds=240):
        started = time.time()
        reply = self.request('tools/call', {'name': name, 'arguments': arguments}, seconds)
        text = reply['content'][0]['text'] if 'content' in reply else json.dumps(reply)
        try:
            answer = json.loads(text)
        except ValueError:
            answer = {'status': 'blocked', 'reason': text}
        self.calls.append({'tool': name, 'arguments': arguments, 'seconds': round(time.time() - started, 3),
                           'answer': answer})
        return answer

    def close(self):
        self.process.stdin.close()
        try:
            self.process.wait(20)
        except subprocess.TimeoutExpired:
            self.process.kill()
        self.errors.close()


def build(arguments):
    """Play the Builder: make the next set of edits, or fail in the way the journey wants."""
    sys.stdin.read()
    # The Builder may run in a folder below the project.
    folder = next(p for p in (Path.cwd(), *Path.cwd().parents) if state(p.name + '.builder.json').is_file())
    plan = state(folder.name + '.builder.json')
    turns = json.loads(plan.read_text(encoding='utf-8'))
    turn = turns.pop(0) if turns else {}
    plan.write_text(json.dumps(turns), encoding='utf-8')
    for name, text in turn.get('files', {}).items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8', newline='\n')
    if turn.get('crash'):
        return 1
    print(json.dumps({'type': 'result', 'subtype': 'success', 'session_id': str(uuid.uuid4()), 'usage': {},
                      'structured_output': {'status': 'done', 'questions': [], 'summary': 'Made the requested edits.',
                                            'changed_files': list(turn.get('files', {})), 'remaining_risks': []}}))
    return 0


def lead(arguments):
    import journeys
    project = Path.cwd()
    config = json.loads(Path(arguments[arguments.index('--mcp-config') + 1]).read_text(encoding='utf-8'))
    result = {'opened': True}
    server = Server(config, state(project.name + '.server.log'))
    try:
        journeys.play(project, server, json.loads(state(project.name + '.journey.json').read_text(encoding='utf-8')), result)
    except Exception as error:  # Reported as a failed journey with everything that led to it.
        result['failure'] = f'{type(error).__name__}: {error}'
    finally:
        server.close()
        result['calls'] = server.calls
        target = state(project.name + '.result.json')
        target.with_suffix('.tmp').write_text(json.dumps(result), encoding='utf-8')
        target.with_suffix('.tmp').replace(target)
    print('Trial journey finished: ' + result.get('failure', 'as expected'), flush=True)
    return 0


def main(arguments):
    if '--version' in arguments:
        print('2.1.358 (Claude Code)')
        return 0
    if arguments[:2] == ['auth', 'status']:
        print('{"loggedIn": true}')
        return 0
    if arguments[:1] == ['mcp']:
        return 1 if arguments[1:2] == ['get'] else 0
    if '-p' in arguments or '--print' in arguments:
        return build(arguments)
    if '--mcp-config' in arguments and state(Path.cwd().name + '.journey.json').is_file():
        return lead(arguments)
    print('{}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
