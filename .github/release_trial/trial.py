"""Use a Gaston release the way a developer does, and report what goes wrong.

    python trial.py --new v3.1.0 --old v3.0.0   the published release and the update to it
    python trial.py --source <checkout>         a version that is not published yet

It installs Gaston in throwaway homes, answers the real `dev init` in a real
terminal, and lets a stand-in for Claude Code do small real work in real projects
(journeys.py). No model is called, so it costs nothing and needs no account.
Needs `pyte`, and `ptyprocess` or, on Windows, `pywinpty`.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import journeys  # noqa: E402

REPOSITORY = 'https://github.com/GAUSST/gaston-agentic'
WINDOWS = os.name == 'nt'
# Settings of the machine that runs the trial would change what a user meets.
PRIVATE = ('CLAUDE', 'ANTHROPIC', 'OPENAI', 'CODEX', 'GASTON', 'GIT_', 'GITHUB_', 'ACTIONS_', 'RUNNER_', 'PYTHON', 'CI')


class Report:
    def __init__(self):
        self.rows, self.lock = [], threading.Lock()

    def add(self, name, passed, detail='', skipped=False):
        with self.lock:
            self.rows.append({'check': name, 'result': 'skipped' if skipped else 'pass' if passed else 'FAIL', 'detail': detail})
            print(f"{self.rows[-1]['result']:8}{name}" + (f'\n          {detail}' if detail and (skipped or not passed) else ''), flush=True)
        return passed


class Home:
    """One throwaway user account folder with its own Gaston and stand-in Claude."""

    def __init__(self, folder):
        self.folder, self.tools = folder, folder / 'tools'
        (self.tools / 'state').mkdir(parents=True)
        (folder / 'work').mkdir()
        for name in ('stand_in_claude.py', 'journeys.py'):
            shutil.copy(HERE / name, self.tools)
        script = self.tools / 'stand_in_claude.py'
        if WINDOWS:
            (self.tools / 'claude.cmd').write_text(f'@"{sys.executable}" "{script}" %*\r\n')
        else:
            (self.tools / 'claude').write_text(f'#!/bin/sh\nexec "{sys.executable}" "{script}" "$@"\n')
            (self.tools / 'claude').chmod(0o755)
        base = folder / '.local/share/gaston'
        self.dev = base / 'bin/dev.exe' if WINDOWS else folder / '.local/bin/dev'
        env = {key: value for key, value in os.environ.items() if not key.upper().startswith(PRIVATE)}
        env.update(HOME=str(folder), USERPROFILE=str(folder), TERM='xterm-256color', SHELL='/bin/bash')
        env.setdefault('LANG', 'C.UTF-8')
        for key in ('XDG_DATA_HOME', 'XDG_CONFIG_HOME', 'XDG_CACHE_HOME'):
            env.pop(key, None)
        env['PATH'] = os.pathsep.join([str(self.tools), str(self.dev.parent), env['PATH']])
        self.env = env

    def run(self, arguments, cwd=None, answer=None, seconds=400):
        """Run a command outside a terminal; return its exit code and output."""
        done = subprocess.run([str(part) for part in arguments], cwd=cwd or self.folder, env=self.env, input=answer,
                              stdin=subprocess.DEVNULL if answer is None else None, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace', timeout=seconds)
        return done.returncode, done.stdout

    def terminal(self, arguments, cwd, seconds=420):
        """Run `dev` in a real terminal and accept every suggestion with Enter."""
        import pyte
        if WINDOWS:
            from winpty import PtyProcess
        else:
            from ptyprocess import PtyProcessUnicode as PtyProcess
        columns, lines = 110, 50
        process = PtyProcess.spawn([str(self.dev), *arguments], cwd=str(cwd), env=self.env, dimensions=(lines, columns))
        output = queue.Queue()

        def read():
            while True:
                try:
                    output.put(process.read(65536))
                except (EOFError, OSError):
                    output.put(None)
                    return
        threading.Thread(target=read, daemon=True).start()
        screen = pyte.HistoryScreen(columns, lines, history=5000, ratio=1)
        stream = pyte.Stream(screen)
        started = changed = time.time()
        shown, presses = '', 0
        while time.time() - started < seconds:
            try:
                data = output.get(timeout=.2)
                if data is None:
                    break
                stream.feed(data)
                changed = time.time()
                continue
            except queue.Empty:
                pass
            # Work is running silently behind an unchanged screen: one Enter per screen is enough.
            now = '\n'.join(line.rstrip() for line in screen.display).strip()
            if now and now != shown and time.time() - changed > 1.5 and presses < 40:
                process.write('\r')
                shown, presses, changed = now, presses + 1, time.time()
        history = [''.join(row[x].data for x in range(columns)).rstrip() for row in screen.history.top]
        text = '\n'.join(history + [line.rstrip() for line in screen.display if line.strip()])
        ended = not process.isalive()
        process.terminate(force=True)
        return ended, text


def git(*arguments, cwd):
    subprocess.run(['git', '-c', 'user.name=Trial', '-c', 'user.email=trial@example.invalid', *arguments], cwd=cwd,
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def create(home, name, journey):
    project = home.folder / 'work' / name
    for path, text in journey['files'].items():
        (project / path).parent.mkdir(parents=True, exist_ok=True)
        (project / path).write_text(text, encoding='utf-8', newline='\n')
    git('init', '-q', '.', cwd=project)
    git('add', '-A', cwd=project)
    git('commit', '-qm', 'Start', cwd=project)
    return project


def play(home, name, journey, report, label, arguments=('init',), project=None, logs=None):
    """Open Gaston on a project and let the stand-in play the journey."""
    missing = [tool for tool in journey.get('needs', []) if not shutil.which(tool)]
    if missing:
        return report.add(label, True, 'this machine has no ' + ', '.join(missing), skipped=True)
    project = project or create(home, name, journey)
    state = home.tools / 'state'
    (state / f'{name}.builder.json').write_text(json.dumps(journey['builder']), encoding='utf-8')
    (state / f'{name}.journey.json').write_text(json.dumps(journey), encoding='utf-8')
    started = time.time()
    ended, screen = home.terminal(arguments, project)
    try:
        result = json.loads((state / f'{name}.result.json').read_text(encoding='utf-8'))
    except (OSError, ValueError):
        result = {}
    if logs:
        (logs / f'{name}.screen.txt').write_text(screen, encoding='utf-8')
        (logs / f'{name}.result.json').write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding='utf-8')
        server = state / f'{name}.server.log'
        if server.exists():
            shutil.copy(server, logs)
    if not result:
        problem = 'Gaston never opened the assistant. Last screen: ' + ' | '.join(screen.split('\n')[-12:])[-900:]
    elif result.get('failure'):
        problem = result['failure']
    elif not ended:
        problem = 'dev did not end after the assistant closed'
    else:
        problem = ''
    detail = problem or f"{time.time() - started:.0f}s" + (f", {result['fuzz']['calls']} odd calls" if 'fuzz' in result else '')
    return report.add(label, not problem, detail)


def install(home, source, report, label):
    code, text = home.run([sys.executable, source / '.agentic/central_install.py'])
    return report.add(label, code == 0 and home.dev.exists(), text[-600:])


def fresh(root, source, report, logs, seed, seconds, only):
    """A new user: install, answer the setup, then work in several projects."""
    home = Home(root / 'new-user')
    if not install(home, source, report, 'a new user installs it'):
        return
    planned = {name: dict(journey) for name, journey in journeys.JOURNEYS.items()}
    first = 'python-feature'
    if not play(home, first, planned.pop(first), report, 'first setup, then ' + first, logs=logs):
        # The others would only repeat the same failure when Gaston does not open.
        if not (logs / f'{first}.result.json').read_text().strip('{} \n'):
            return
    for part in range(2):
        planned[f'odd-input-{part + 1}'] = {**journeys.JOURNEYS[first], 'fuzz': True, 'seed': seed + part, 'seconds': seconds}
    planned = {name: journey for name, journey in planned.items() if re.search(only, name)}
    with ThreadPoolExecutor(4) as pool:
        for name, journey in planned.items():
            pool.submit(guarded, play, report, name, home, name, journey, report, name, logs=logs)


def existing(root, old, new, sources, report, logs):
    """A user of the previous release: update, keep working, go back, update again."""
    home = Home(root / 'existing-user')
    if not install(home, sources[old], report, f'{old} installs'):
        return
    journey = journeys.JOURNEYS['python-feature']
    project = create(home, 'my-app', journey)
    home.terminal(['init'], project)
    report.add(f'{old} sets up a project', (project / '.gaston/config.json').is_file())

    def update(label):
        code, text = home.run([home.dev, 'update'], project, 'yes\n')
        return report.add(label, code == 0 and f'installed globally: {new}' in text, text[-600:])
    if not update(f'dev update from {old} to {new}'):
        return
    play(home, 'my-app', journey, report, f'the project from {old} works on {new}', (), project, logs)
    # The journey left the Builder's work in place; the user's own files must survive the rest.
    before = {path: (project / path).read_bytes() for path in journey['files']}
    code, text = home.run([home.dev, 'update', '--rollback'], project, f'ROLLBACK {old}\n')
    working, usage = home.run([home.dev, '--help'], project)
    active = json.loads((home.folder / '.local/share/gaston/current.json').read_text())['tag'] \
        if (home.folder / '.local/share/gaston/current.json').is_file() else old
    report.add(f'going back to {old}', code == 0 and working == 0 and active == old, (text + usage)[-600:])
    update(f'updating to {new} again')
    report.add("the user's files are untouched", all((project / path).read_bytes() == data for path, data in before.items()))


def guarded(action, report, label, *arguments, **options):
    """An error in one part is a finding, and must not hide the other parts."""
    try:
        return action(*arguments, **options)
    except Exception as error:
        return report.add(label, False, f'{type(error).__name__}: {error}'[:900])


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--new')
    parser.add_argument('--old')
    parser.add_argument('--source', type=Path)
    parser.add_argument('--seed', type=int, default=1, help='Repeats the same odd input')
    parser.add_argument('--fuzz-seconds', type=int, default=30)
    parser.add_argument('--only', default='', help='Only journeys whose name matches, after the first one')
    parser.add_argument('--logs', type=Path, default=Path('release-trial-logs'))
    options = parser.parse_args()
    if not (options.source or options.new and options.old):
        parser.error('Give --source, or both --new and --old')
    logs = options.logs.resolve()
    logs.mkdir(parents=True, exist_ok=True)
    report = Report()
    # Not the system temporary folder: isolated checks replace it with an empty one.
    root = Path(tempfile.mkdtemp(prefix='gaston-trial-', dir=Path.home())).resolve()
    try:
        sources = {}
        for tag in filter(None, (options.new, options.old)):
            sources[tag] = root / 'sources' / tag
            subprocess.run(['git', 'clone', '-q', '--depth', '1', '--branch', tag, '-c', 'advice.detachedHead=false',
                            '-c', 'core.autocrlf=false', REPOSITORY, str(sources[tag])], check=True)
        source = options.source.resolve() if options.source else sources[options.new]
        jobs = [(fresh, (root, source, report, logs, options.seed, options.fuzz_seconds, options.only), 'new user')]
        if options.new:
            jobs.append((existing, (root, options.old, options.new, sources, report, logs), 'existing user'))
        with ThreadPoolExecutor(2) as pool:
            for action, arguments, label in jobs:
                pool.submit(guarded, action, report, label, *arguments)
    finally:
        shutil.rmtree(root, ignore_errors=True)
    failed = [row for row in report.rows if row['result'] == 'FAIL']
    skipped = [row for row in report.rows if row['result'] == 'skipped']
    (logs / 'report.json').write_text(json.dumps({'new': options.new, 'old': options.old, 'seed': options.seed,
                                                  'platform': sys.platform, 'checks': report.rows}, indent=1), encoding='utf-8')
    print(f'\n{len(report.rows) - len(failed) - len(skipped)} passed, {len(failed)} failed, {len(skipped)} skipped, seed {options.seed}')
    return 1 if failed or not report.rows else 0


if __name__ == '__main__':
    raise SystemExit(main())
