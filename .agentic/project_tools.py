"""Test tools for applications that a project gains after its setup.

`dev init` can only offer the test tools of applications it finds. A project that
started as an empty folder would otherwise never get any, without anyone being
told. So the kinds of test a project needs are looked at again:

- after the Builder or the Lead finished an implementation: check() starts one
  background installation, if the developer agreed to that in advance;
- at each `dev` start: problem() and offer(), a step of readiness.STEPS, install
  in the foreground what is still open.

.gaston/local/test-tools.json records each kind (browser, database, mobile).
Nothing is retried in a loop, a failure keeps its reason until the developer has
seen it, and a check never starts on a half-installed browser: see refusal().
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from platform_compat import file_lock
from project_layout import project_state

LATER = 'test_tools_later'  # Preference: may Gaston install these tools by itself later?
STATE, LOCK, LOG = 'test-tools.json', 'test-tools.lock', 'test-tools.log'
START_SECONDS = 30      # Between recording a start and the worker holding its lock.
WAIT_SECONDS = 900      # How long `dev` waits for a running installation.
AUTOMATIC_ATTEMPTS = 2  # An installation that keeps being cut off waits for `dev`.
NAMES = {'browser': ('browser tests', 'tests navigateur'), 'database': ('database tests', 'tests de base de données'),
         'mobile': ('mobile tests', 'tests mobiles')}
BROWSER_CHECKS = {'run_web_smoke', 'run_project_web_tests', 'inspect_web_application', 'explore_web_application', 'browser_diagnose'}


def _local(root) -> Path:
    return project_state(Path(root).resolve())/'local'


def _json(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def read(root) -> dict:
    return {name: row for name, row in _json(_local(root)/STATE).items() if name in NAMES and isinstance(row, dict)}


def entry(status, *, reason=None, told=False, attempts=0) -> dict:
    """told: the developer saw this result in the terminal. lead_told: the Lead got it."""
    return {'status': status, 'reason': reason, 'told': told, 'lead_told': told, 'attempts': attempts, 'at': time.time()}


def record(root, changes: dict) -> None:
    if not changes:
        return
    from setup_wizard import _atomic_json
    with file_lock(_local(root)/(STATE + '.lock')):
        _atomic_json(_local(root)/STATE, {**read(root), **changes})


def _mark(root, rows, field) -> None:
    """Set a flag on the entries that were read earlier. A newer result keeps its own flags."""
    from setup_wizard import _atomic_json
    with file_lock(_local(root)/(STATE + '.lock')):
        state = read(root)
        same = {name: {**state[name], field: True} for name, row in rows.items() if state.get(name, {}).get('at') == row.get('at')}
        if same:
            _atomic_json(_local(root)/STATE, {**state, **same})


def running(root) -> bool:
    """Whether a background installation works on this project now."""
    # The record first: a worker that takes the lock after this read is still seen as starting.
    if any(row.get('status') == 'installing' and not row.get('claimed') and 0 <= time.time() - row.get('at', 0) < START_SECONDS
           for row in read(root).values()):
        return True
    path = _local(root)/LOCK
    if path.exists():
        try:
            with file_lock(path, shared=True, nonblocking=True):
                pass
        except BlockingIOError:
            return True
    # A worker that once held the lock and no longer does has finished or was cut off.
    return False


def _open(row: dict) -> bool:
    """Whether this kind still needs a decision or an installation."""
    return row.get('status') not in ('ready', 'declined') and not (row.get('status') == 'failed' and row.get('told'))


def survey(root, config, *, interactive=False, lang='en', register_mcp=True):
    """A Setup that knows the applications of the last scan. It scans and asks nothing."""
    import playwright_tools
    import setup_flow

    def maestro(**options):
        import eng
        return eng.maestro_setup(**{**options, 'register_mcp': register_mcp})

    root = Path(root).resolve()
    setup = setup_flow.Setup(root, config, interactive=interactive, maestro_setup=maestro, playwright_setup=playwright_tools.configure,
                             config_file=project_state(root)/'config.json', local=_local(root), language=lang)
    setup.read_applications()
    setup.saved_database()
    return setup


def _open_kinds(setup, state) -> list[str]:
    return [name for name in setup.test_tools() if setup.wants(name) and _open(state.get(name, {}))]


def _clear_partial(root, names, state) -> None:
    """An installation cut off halfway can leave packages that look installed."""
    from playwright_tools import HARNESS, MCP_HARNESS
    if 'browser' in names and state.get('browser', {}).get('status') == 'installing':
        for folder in (HARNESS, MCP_HARNESS):
            path = Path(root).resolve()/folder/'node_modules'
            if path.resolve() == path:
                shutil.rmtree(path, ignore_errors=True)


def _missing_prerequisite(setup, name):
    if name == 'browser' and not all(setup.web.get(tool, True) for tool in ('Node.js 20+', 'npm', 'npx')):
        return setup.t('Node.js 20 or newer is not installed.', 'Node.js 20 ou plus récent n’est pas installé.')
    if name == 'mobile' and setup.mobile.get('Java >= 17') is False:
        return setup.t('Java 17 or newer is not installed.', 'Java 17 ou plus récent n’est pas installé.')
    return None


def _guarded(setup, job) -> dict:
    """Name a missing prerequisite instead of a generic failure."""
    return {**job, 'work': lambda: _missing_prerequisite(setup, job['name']) or job['work']()}


# While Gaston is open -------------------------------------------------------

def check(root) -> None:
    """Notice new kinds of application and start what they need. Quick; installs nothing itself."""
    import workspace_checks
    root = Path(root).resolve()
    config = _json(project_state(root)/'config.json')
    if not config or running(root):
        return
    config, _ = workspace_checks.refresh(root, config)
    state = read(root)
    setup = survey(root, config, lang=config.get('preferences', {}).get('setup_language') or 'en')
    names = [name for name in _open_kinds(setup, state)
             if state.get(name, {}).get('status') in (None, 'installing') and state.get(name, {}).get('attempts', 0) < AUTOMATIC_ATTEMPTS]
    if not names:
        return
    if setup.pref.get(LATER) is True:
        _launch(root, names, state)
        return
    missing = {job['name'] for job in setup.inspect_tests()}
    record(root, {name: entry('missing') if name in missing else entry('ready', told=True) for name in names})


def _launch(root, names, state) -> None:
    from platform_compat import popen_kwargs
    _clear_partial(root, names, state)
    record(root, {name: entry('installing', attempts=state.get(name, {}).get('attempts', 0) + 1) for name in names})
    # The installers are other people's programs: they get no Lead credentials.
    env = {key: value for key, value in os.environ.items() if key not in ('GASTON_LEAD_TOKEN', 'GASTON_SESSION_LEASE')}
    try:
        with open(os.open(_local(root)/LOG, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as log:
            subprocess.Popen([sys.executable, str(Path(__file__).resolve()), str(root), *names], cwd=root, env=env,
                             stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, close_fds=True, **popen_kwargs())
    except OSError as exc:
        record(root, {name: entry('failed', reason=str(exc)) for name in names})


def work(root, names) -> None:
    """The background process: install each kind, probe it again and record the truth."""
    from setup_flow import explain_failure
    root = Path(root).resolve()
    with file_lock(_local(root)/LOCK):
        _mark(root, {name: row for name, row in read(root).items() if name in names}, 'claimed')
        config = _json(project_state(root)/'config.json')
        import workspace_checks
        config, _ = workspace_checks.refresh(root, config)
        # Connecting Maestro edits Claude's own settings, which the open Lead is using. `dev` does that part.
        setup = survey(root, config, lang=config.get('preferences', {}).get('setup_language') or 'en', register_mcp=False)
        attempts = {name: row.get('attempts', 0) for name, row in read(root).items()}
        for name in names:
            job, reason = {job['name']: job for job in setup.inspect_tests()}.get(name), None
            if job:
                sys.stdout.flush()
                start = (_local(root)/LOG).stat().st_size
                try:
                    reason = _guarded(setup, job)['work']()
                except (Exception, SystemExit) as exc:
                    print(f'{type(exc).__name__}: {exc}')
                    reason = str(exc) or type(exc).__name__
                sys.stdout.flush()
                if reason == 'incomplete':
                    reason = explain_failure((_local(root)/LOG).read_bytes()[start:].decode('utf-8', 'replace'), setup.lang)
            status = 'failed' if reason else 'ready'
            if status == 'ready' and name == 'mobile' and name in {job['name'] for job in setup.inspect_tests()}:
                status = 'finish'
            record(root, {name: entry(status, reason=reason, attempts=attempts.get(name, 0))})


def _message(name, row) -> str:
    kind, reason = NAMES[name][0], row.get('reason')
    return {
        'installing': f'Gaston is installing the tools for {kind} in the background. Tell the developer once, and continue other work.'
                      + (' Browser checks are refused until this is finished.' if name == 'browser' else ''),
        'ready': f'The tools for {kind} are installed. Tell the developer once.'
                 + (' Your own browser tools (gaston_browser) join when the developer reopens dev; managed browser checks work now.' if name == 'browser' else ''),
        'finish': f'The tools for {kind} are installed. The next dev start connects Maestro to the Lead.',
        'failed': f'The tools for {kind} could not be installed: {reason} Checks that need them stay blocked. '
                  'Tell the developer; the next dev start offers to try again.',
        'missing': f'The tools for {kind} are not installed. Checks that need them stay blocked. '
                   'Tell the developer: closing this conversation and running dev offers to install them.',
    }.get(row.get('status'), '')


def news(root) -> list[dict]:
    """What changed since the Lead was last told."""
    rows = {name: row for name, row in read(root).items() if not row.get('lead_told') and _message(name, row)}
    if rows:
        _mark(root, rows, 'lead_told')
    return [{'tool': name, 'status': row['status'], 'message': _message(name, row)} for name, row in rows.items()]


def status(root) -> dict:
    return {name: {key: row.get(key) for key in ('status', 'reason') if row.get(key)} for name, row in read(root).items()}


def refusal(root, tool, args) -> str | None:
    """Why this browser check must not start now, else None."""
    if tool not in BROWSER_CHECKS and not (tool == 'run_task_acceptance_check' and args.get('kind') in ('web', 'visual_web')):
        return None
    if read(root).get('browser', {}).get('status') != 'installing' or not running(root):
        return None
    return ('Gaston is still installing the browser test tools, so nothing was run. This usually takes one to three minutes. '
            'Continue other work, then call this again.')


# At a `dev` start -----------------------------------------------------------

def wait(root, lang='en') -> None:
    """Let a background installation finish, so that the Lead opens with its tools."""
    if not running(root):
        return
    from terminal_ui import busy, note
    french = lang == 'fr'
    deadline = time.monotonic() + WAIT_SECONDS
    try:
        with busy('Fin de l’installation des outils de test (Ctrl+C pour ne pas attendre)' if french
                  else 'Finishing the installation of the test tools (Ctrl+C to go on without them)'):
            while running(root) and time.monotonic() < deadline:
                time.sleep(.5)
    except KeyboardInterrupt:
        pass
    if running(root):
        note('L’installation continue en arrière-plan.' if french else 'The installation continues in the background.', indent=2)


def report_finished(root, lang='en') -> None:
    """Say once at a start what was installed in the background."""
    done = {name: row for name, row in read(root).items() if row.get('status') == 'ready' and not row.get('told')}
    if done:
        from terminal_ui import status_line
        kinds = ', '.join(NAMES[name][lang == 'fr'] for name in done)
        status_line('ok', 'Installé pendant votre travail :' if lang == 'fr' else 'Installed while you worked:', kinds)
        _mark(root, done, 'told')


def _jobs(setup, names):
    return [_guarded(setup, job) for job in setup.inspect_tests() if job['name'] in names]


def problem(context) -> str | None:
    """One sentence when this project needs test tools it does not have (see readiness.Step)."""
    if running(context.root):
        return None
    setup, state = survey(context.root, context.config, interactive=context.interactive, lang=context.lang), read(context.root)
    if not setup.config.get('project', {}).get('stack_inventory') and not setup.test_tools():
        return None if LATER in setup.pref else setup.t(
            'This project has no application yet, so no test tools were installed.',
            'Ce projet n’a pas encore d’application, aucun outil de test n’a donc été installé.')
    names = _open_kinds(setup, state)
    jobs = _jobs(setup, names) if names else []
    missing = [job['name'] for job in jobs]
    if context.interactive:
        record(context.root, {name: {**entry('ready', told=True), 'told': state.get(name, {}).get('status') != 'installing'}
                              for name in names if name not in missing})
    if not jobs:
        return None
    text = setup.t('Not installed for this project: {}. Checks that need this stay blocked.',
                   'Non installé pour ce projet : {}. Les vérifications qui en dépendent restent bloquées.').format(
        ', '.join(f'{NAMES[job["name"]][setup.lang == "fr"]} ({job["title"]})' for job in jobs))
    reasons = [state[name]['reason'] for name in missing if state.get(name, {}).get('status') == 'failed' and state[name].get('reason')]
    return text + (setup.t(' Last attempt: ', ' Dernier essai : ') + ' '.join(reasons) if reasons else '')


def _save_preference(context, value) -> None:
    from setup_wizard import _atomic_json
    path = project_state(Path(context.root).resolve())/'config.json'
    config = _json(path)
    if config:
        config.setdefault('preferences', {})[LATER] = value
        _atomic_json(path, config)


def offer(context) -> None:
    import terminal_ui as ui
    setup, state = survey(context.root, context.config, interactive=True, lang=context.lang), read(context.root)
    if not setup.test_tools():
        _save_preference(context, bool(context.ask(setup.t(
            'When you add a web app, a mobile app or a database, install its test tools in the background?',
            'Quand vous ajouterez une application web, mobile ou une base de données, installer ses outils de test en arrière-plan ?'),
            default=True, interactive=True, lang=context.lang)))
        return
    names = _open_kinds(setup, state)
    failed = any(state.get(name, {}).get('status') == 'failed' for name in names)
    if setup.pref.get(LATER) is not True or failed:  # Otherwise the developer already agreed.
        question = setup.t('Try again now?', 'Réessayer maintenant ?') if failed else setup.t(
            'Install this now? Gaston then also does it for applications you add later.',
            'Installer maintenant ? Gaston le fera ensuite aussi pour les applications que vous ajouterez.')
        if not context.ask(question, default=True, interactive=True, lang=context.lang):
            record(context.root, {name: entry('declined', told=True) for name in names})
            return
        if not failed:
            _save_preference(context, True)
    _clear_partial(context.root, names, state)
    setup.inspect_tests()
    setup.prepare_machine()
    jobs = _jobs(setup, names)
    failures = setup.run_jobs(jobs, setup.t('Installing test tools', 'Installation des outils de test')) if jobs else {}
    record(context.root, {name: entry('failed', reason=failures[name][1], told=True) if name in failures else entry('ready', told=True)
                          for name in names})
    for _, reason in failures.values():
        ui.note(reason, tone=None)
        ui.note(setup.t('Until this is fixed, these checks show as blocked, never as passed. Run dev init to try again. Log: ',
                        'D’ici là, ces vérifications apparaissent bloquées, jamais validées. Lancez dev init pour réessayer. Journal : ')
                + '.gaston/local/setup.log')


if __name__ == '__main__':
    work(Path(sys.argv[1]), [name for name in sys.argv[2:] if name in NAMES])
