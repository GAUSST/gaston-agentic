"""Probes, choices and provider steps that setup is built from.

setup_flow.py owns the order: what is shown, asked, installed and reported.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import platform
import re
import selectors
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from setup_i18n import CURRENT_LANGUAGE, translate
from model_menu import effort_choices, valid_model_id
import terminal_menu as menu
import terminal_ui as ui
import host_setup


TOOL_NAME = 'Gaston Agentic'


def tr(lang: str, english: str, french: str) -> str:
    return french if lang == 'fr' else english


def choose_language(saved: str) -> str:
    """Ask for the setup language; an empty answer returns the saved one."""
    if menu.available():
        return menu.select([('en', 'English'), ('fr', 'Français')], default=saved, letters={'e': 'en', 'f': 'fr'}, escape=saved)
    print('  1. English')
    print('  2. Français')
    default_label = 'Français' if saved == 'fr' else 'English'
    question = (f'  Choisissez la langue (1/2) [défaut : {default_label}] : ' if saved == 'fr'
                else f'  Choose language (1/2) [default: {default_label}]: ')
    while True:
        answer = input(ui.prompt_label(question, default='[défaut' if saved == 'fr' else '[default')).strip().lower()
        if answer in ('fr', '2', 'français', 'francais'):
            return 'fr'
        if answer in ('en', '1', 'english'):
            return 'en'
        if not answer:
            return saved
        print(tr(saved, '  Unknown language; please choose again.',
                 '  Langue inconnue ; veuillez réessayer.'))


def _atomic_json(path: Path, obj: dict) -> None:
    """Persist setup checkpoints without corrupting the prior file on interruption."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = None
    try:
        with tempfile.NamedTemporaryFile('w', encoding='utf-8',
                                         dir=str(path.parent), prefix='.setup-',
                                         suffix='.tmp', delete=False) as handle:
            tmp = Path(handle.name)
            json.dump(obj, handle, indent=2, ensure_ascii=False)
            handle.write('\n')
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _load_progress(local: Path, root: Path) -> dict:
    path = local / 'setup-progress.json'
    try:
        saved = json.loads(path.read_text(encoding='utf-8'))
        if (isinstance(saved, dict) and saved.get('schema') == 1
                and saved.get('workspace') == str(root)):
            if not isinstance(saved.get('steps'), dict):
                saved['steps'] = {}
            if not isinstance(saved.get('approvals'), dict):
                saved['approvals'] = {}
            return saved
    except (OSError, json.JSONDecodeError):
        pass
    return {'schema': 1, 'workspace': str(root), 'state': 'new',
            'steps': {}, 'approvals': {}}


def probe(argv, *, cwd=None, timeout=12):
    try:
        from platform_compat import prepare_subprocess
        command,env,_=prepare_subprocess(argv)
        return subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None



def visible_run(argv, *, label, timeout, cwd=None, capture_output=False,
                inactivity_timeout=None, **kwargs):
    """Run one visible command, return its status, and clean up on timeout.

    Captured commands use a spinner. Commands with their own progress display
    retain that display. An optional inactivity limit is useful for large
    downloads: continued output keeps the installer running, subject to an
    overall maximum. Timeouts return exit status 124 instead of a traceback.
    """
    language = CURRENT_LANGUAGE.get()
    started = time.monotonic()
    terminal = bool(getattr(sys.stdout, 'isatty', lambda: False)())
    print('    ' + ui.paint(tr(language, 'Starting', 'Démarrage'), 'blue') + ': ' + label, flush=True)
    stop = threading.Event()
    worker = None
    result = None
    timed_out = False
    interrupted = False
    timeout_reason = ''
    proc = None

    if capture_output:
        def ticker():
            frames = ('|', '/', '-', '\\')
            index = 0
            last_notice = started
            while not stop.wait(0.2 if terminal else 0.5):
                elapsed = int(time.monotonic() - started)
                if terminal:
                    message = f'{label}  {frames[index % len(frames)]} {elapsed}s'
                    sys.stdout.write('\r    ' + message[:100].ljust(105))
                    sys.stdout.flush()
                    index += 1
                elif time.monotonic() - last_notice >= 8:
                    print(tr(language, f'    Working: {label} ({elapsed}s)',
                              f'    En cours : {label} ({elapsed}s)'), flush=True)
                    last_notice = time.monotonic()

        worker = threading.Thread(target=ticker, daemon=True)
        worker.start()

    def terminate_process_group():
        """Stop the shell *and* its download children, not only the shell."""
        if proc is None:
            return
        if os.name == 'nt':
            from platform_compat import stop_owned
            stop_owned(proc, isolated_group=True, grace_seconds=2)
            return
        if os.name == 'posix':
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        elif proc.poll() is None:
            proc.terminate()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass
        if os.name == 'posix':
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        elif proc.poll() is None:
            proc.kill()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass

    try:
        from platform_compat import prepare_subprocess
        argv,child_env,_=prepare_subprocess(argv,kwargs.pop('env',None))
        if child_env is not None:kwargs['env']=child_env
        # The process owns a separate group so a timed-out installer
        # cannot leave a download subprocess running in the background.
        use_stream = inactivity_timeout is not None and not capture_output
        proc = subprocess.Popen(
            argv, cwd=cwd,
            text=capture_output,
            **({'stdout': subprocess.PIPE, 'stderr': subprocess.PIPE} if capture_output else
               {'stdout': subprocess.PIPE, 'stderr': subprocess.STDOUT} if use_stream else ui.command_output()),
            **__import__('platform_compat').popen_kwargs(), **kwargs)
        if use_stream:
            last_activity = time.monotonic()
            deadline = started + timeout
            if os.name=='nt':
                import queue
                chunks=queue.Queue()
                def stream_reader():
                    try:
                        while True:
                            chunk=os.read(proc.stdout.fileno(),8192)
                            chunks.put(chunk)
                            if not chunk:break
                    except OSError:
                        chunks.put(b'')
                threading.Thread(target=stream_reader,daemon=True).start()
                while True:
                    now=time.monotonic()
                    if now>=deadline:
                        timeout_reason='installation time limit reached'
                        raise subprocess.TimeoutExpired(argv,timeout)
                    if now-last_activity>=inactivity_timeout:
                        timeout_reason='installation stopped producing output'
                        raise subprocess.TimeoutExpired(argv,inactivity_timeout)
                    try:
                        chunk=chunks.get(timeout=max(.01,min(1,deadline-now,inactivity_timeout-(now-last_activity))))
                    except queue.Empty:
                        continue
                    if not chunk:break
                    last_activity=time.monotonic()
                    if hasattr(sys.stdout,'buffer'):
                        sys.stdout.buffer.write(chunk);sys.stdout.buffer.flush()
                    else:
                        sys.stdout.write(chunk.decode('utf8',errors='replace'));sys.stdout.flush()
            else:
              with selectors.DefaultSelector() as selector:
                selector.register(proc.stdout, selectors.EVENT_READ)
                while selector.get_map():
                    now = time.monotonic()
                    if now >= deadline:
                        timeout_reason = tr(language, 'installation time limit reached',
                                            'durée maximale d’installation atteinte')
                        raise subprocess.TimeoutExpired(argv, timeout)
                    if now - last_activity >= inactivity_timeout:
                        timeout_reason = tr(language, 'installation stopped producing output',
                                            'installation sans activité')
                        raise subprocess.TimeoutExpired(argv, inactivity_timeout)
                    events = selector.select(min(1.0, deadline - now,
                                                 inactivity_timeout - (now - last_activity)))
                    for key, _ in events:
                        chunk = os.read(key.fd, 8192)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        last_activity = time.monotonic()
                        if hasattr(sys.stdout, 'buffer'):
                            sys.stdout.buffer.write(chunk)
                            sys.stdout.buffer.flush()
                        else:
                            sys.stdout.write(chunk.decode('utf-8', errors='replace'))
                            sys.stdout.flush()
            proc.wait(timeout=max(0.1, deadline - time.monotonic()))
            result = subprocess.CompletedProcess(argv, proc.returncode)
        elif capture_output:
            out, err = proc.communicate(timeout=timeout)
            result = subprocess.CompletedProcess(argv, proc.returncode, out, err)
        else:
            proc.wait(timeout=timeout)
            result = subprocess.CompletedProcess(argv, proc.returncode)
        return result
    except subprocess.TimeoutExpired:
        timed_out = True
        terminate_process_group()
        result = subprocess.CompletedProcess(argv, 124)
        return result
    except OSError as exc:
        result = subprocess.CompletedProcess(argv, 127, stderr=str(exc))
        return result
    except KeyboardInterrupt:
        interrupted = True
        terminate_process_group()
        raise SystemExit(130)
    finally:
        if proc is not None:
            for stream in (proc.stdout, proc.stderr):
                if stream is not None and not stream.closed:
                    stream.close()
        stop.set()
        if worker is not None:
            worker.join(timeout=1)
            if terminal:
                sys.stdout.write('\r' + ' ' * 112 + '\r')
                sys.stdout.flush()
        elapsed = int(time.monotonic() - started)
        status = ('CANCELLED' if interrupted else 'TIMEOUT' if timed_out
                  else 'OK' if result is not None and result.returncode == 0
                  else 'FAILED')
        status_fr = {'OK': 'OK', 'FAILED': 'ÉCHEC', 'TIMEOUT': 'DÉLAI DÉPASSÉ',
                     'CANCELLED': 'ANNULÉ'}
        print('    ' + ui.paint(tr(language, status, status_fr[status]),
                         'green' if status == 'OK' else 'amber' if status == 'TIMEOUT' else 'red')
              + f': {label} ({elapsed}s)', flush=True)
        if timed_out:
            detail = timeout_reason or tr(language, 'command timed out', 'délai de commande dépassé')
            print(f'    {detail}', flush=True)
        if result is not None and result.returncode == 127:
            print('    ' + (result.stderr or ''), flush=True)
        if capture_output and result is not None and result.returncode not in (0, 124, 127):
            detail = (result.stderr or result.stdout or '').strip()
            if detail:
                print('    ' + detail[-3000:], flush=True)


def ok_bin(binary):
    return shutil.which(binary) is not None


def yesno(question, default=False, *, interactive=True, lang='en', read=None, write=None):
    if not interactive: return False
    if read in (None, input) and menu.available():
        chosen_lang = CURRENT_LANGUAGE.get() if lang == 'en' else lang
        return menu.confirm(translate(question.strip(), chosen_lang), default, lang=chosen_lang)
    read = input if read is None else read
    write = print if write is None else write
    effective_lang = CURRENT_LANGUAGE.get() if lang == 'en' else lang
    suffix = (f'(oui/non) [défaut : {"Oui" if default else "Non"}]' if effective_lang == 'fr'
              else f'(yes/no) [default: {"Yes" if default else "No"}]')
    while True:
        response = read(ui.prompt_label(f'    {translate(question.strip(), effective_lang)} {suffix}: ', default=suffix)).strip().lower()
        if not response: return default
        if response in ('yes', 'y', 'oui', 'o'): return True
        if response in ('no', 'n', 'non'): return False
        write(tr(effective_lang, '    Please answer yes or no, or press Enter for the stated default.',
                                  '    Répondez oui ou non, ou appuyez sur Entrée pour la valeur par défaut.'))


def select_codex_lead_approval(preferences, *, interactive, lang='en', change=False):
    """Record only an explicit developer choice; never change native config."""
    saved=preferences.get('codex_lead_approval')
    if saved in ('inherit','on-request') and not change:
        return saved
    if not interactive or not change:
        return saved if saved in ('inherit','on-request') else 'inherit'
    accepted=yesno(tr(lang,
        'Allow this project’s interactive Codex Lead to request native approval (on-request)? This does not approve tools, enable network access or override managed restrictions. No keeps native policy',
        'Autoriser le Lead Codex interactif de ce projet à demander une validation native (on-request) ? Aucun outil ni accès réseau n’est autorisé automatiquement ; les restrictions gérées restent applicables. Non conserve la politique native'),
        default=False,interactive=True,lang=lang)
    return 'on-request' if accepted else 'inherit'


def select_codex_routine_tools(preferences, *, approval_mode, interactive, lang='en', change=False):
    """Explicit, versioned permission choice; inheritance never grants overrides."""
    if approval_mode!='on-request' or not interactive:
        return 'native'
    saved=preferences.get('codex_routine_tools')
    if saved in ('native','routine-v1') and not change:
        return saved
    accepted=yesno(tr(lang,
        'Allow routine Gaston planning, scoped delegation, evidence and isolated local checks without repeated Codex tool prompts in this project? Network-enabled checks, Git commits, arbitrary commands, source-edit helpers and external MCPs retain native approval. No keeps native tool approvals',
        'Autoriser les opérations Gaston courantes (planification, délégation limitée, preuves et tests locaux isolés) sans validations Codex répétées pour ce projet ? Les tests avec accès réseau, commits Git, commandes arbitraires, modifications de code et MCP externes gardent la validation native. Non conserve les validations natives'),
        default=False,interactive=True,lang=lang)
    return 'routine-v1' if accepted else 'native'


def select_codex_lead_tool_profile(preferences, *, interactive, lang='en', change=False):
    """No routine setup question; broader browser parity stays an explicit choice."""
    if not interactive:return 'native'
    saved=preferences.get('codex_lead_tool_profile')
    if not change:return saved if saved in ('native','claude-v1') else 'native'
    accepted=yesno(tr(lang,
        'Use Claude-style permissions for this project’s Codex Lead? Allow the fixed Gaston coordination, scoped editing, testing, database diagnostics, semantic inspection and routine headed/headless browser tools without repeated tool prompts. Browser interactions can change application data or visit nonlocal websites: use authorized test targets only. Gaston’s explicit Internet, high-risk change and other action-specific consent checks remain required. Arbitrary native commands, unrestricted browser code, uploads and unrelated MCPs retain native restrictions. No keeps existing permissions',
        'Utiliser les permissions de type Claude pour le Lead Codex de ce projet ? Autoriser les outils Gaston définis de coordination, édition limitée, tests, diagnostic de base de données, inspection sémantique et navigation courante sans validations répétées. Le navigateur peut modifier les données ou visiter des sites externes : utilisez seulement les cibles autorisées. Les accords explicites Gaston pour Internet, changements à risque et autres actions restent requis. Les commandes natives arbitraires, le code navigateur sans restriction, téléversements et MCP externes gardent les restrictions natives. Non conserve les permissions existantes'),
        default=False,interactive=True,lang=lang)
    return 'claude-v1' if accepted else 'native'


def select_codex_browser_tools(preferences, *, interactive, lang='en', change=False):
    """A separate explicit choice: previous routine approval excluded browser MCPs."""
    if not interactive:
        return 'native'
    saved=preferences.get('codex_browser_tools')
    if saved in ('native','browser-v1') and not change:
        return saved
    accepted=yesno(tr(lang,
        'Allow ordinary navigation, clicks, form interaction, screenshots and responsive inspection in this project’s private headed/headless Playwright browsers without repeated Codex prompts? Browser interactions can change application data and reach nonlocal websites; use only authorized test targets. Arbitrary browser code, file uploads, new capabilities and other MCPs retain native approval. This does not grant Internet access to isolated tests or change managed restrictions. No keeps native tool approvals',
        'Autoriser la navigation, les clics, formulaires, captures et vérifications responsive dans les navigateurs Playwright privés de ce projet sans validations Codex répétées ? Le navigateur peut modifier les données et atteindre des sites externes ; utilisez uniquement les cibles de test autorisées. Le code arbitraire, les téléversements, nouvelles capacités et autres MCP gardent la validation native. Aucun accès Internet aux tests isolés ni changement des restrictions gérées. Non conserve les validations natives'),
        default=False,interactive=True,lang=lang)
    return 'browser-v1' if accepted else 'native'


def prompt(question, default='', *, interactive=True, optional=False):
    """Text prompt: show the actual Enter behavior, with one consistent default style."""
    if not interactive: return default
    language = CURRENT_LANGUAGE.get()
    if default:
        suffix = f'[défaut : {default}]' if language == 'fr' else f'[default: {default}]'
    elif optional:
        suffix = '[facultatif ; Entrée pour ignorer]' if language == 'fr' else '[optional; Enter to skip]'
    else:
        suffix = '[requis]' if language == 'fr' else '[required]'
    value = input(ui.prompt_label(f'    {translate(question).strip()} {suffix}: ', default=suffix)).strip()
    return value if value else default


def install_command(agent: str) -> str:
    """The provider's documented command for installing its assistant by hand."""
    if agent == 'codex':
        return 'npm install -g @openai/codex'
    if platform.system() == 'Windows':
        return 'winget install Anthropic.ClaudeCode'
    return 'curl -fsSL https://claude.ai/install.sh | bash'


def install_agent(agent, *, interactive, lang='en'):
    """Install a missing assistant from its official source after one yes."""
    if ok_bin(agent): return True
    if not interactive:
        return False
    name = {'claude': 'Claude Code', 'codex': 'Codex'}[agent]
    windows = platform.system() == 'Windows'
    needed = {'codex': ['npm'], 'claude': ['winget'] if windows else ['curl', 'bash']}[agent]
    guide = {'codex': 'https://nodejs.org/', 'claude': 'https://code.claude.com/docs/en/setup'}[agent]
    absent = [tool for tool in needed if not ok_bin(tool)]
    if absent:
        print(tr(lang, f'    {name} needs {", ".join(absent)} first. See {guide}, then run dev init again.',
                       f'    {name} nécessite d’abord {", ".join(absent)}. Voir {guide}, puis relancez dev init.'))
        return False
    print(tr(lang, f'    {name} is not installed. Its official installer: {install_command(agent)}',
                   f'    {name} n’est pas installé. Son installateur officiel : {install_command(agent)}'))
    if not yesno(tr(lang, f'Install {name} now?', f'Installer {name} maintenant ?'), default=True, interactive=True, lang=lang):
        return False
    label = tr(lang, f'Installing {name}', f'Installation de {name}')
    if agent == 'codex':
        result = visible_run(['npm','install','-g','@openai/codex'],label=label,timeout=600)
    elif windows:
        result = visible_run(['winget','install','--id','Anthropic.ClaudeCode','--exact',
                              '--accept-package-agreements','--accept-source-agreements'],label=label,timeout=600)
    else:
        # Saved first, so a cut-off download is never executed.
        with tempfile.TemporaryDirectory(prefix='agentic-claude-') as folder:
            script = Path(folder)/'claude-install.sh'
            result = visible_run(['curl','-fLSs','https://claude.ai/install.sh','-o',str(script)],label=label,timeout=120,capture_output=True)
            if result.returncode or not script.is_file() or script.stat().st_size < 100:
                print(tr(lang, '    The installer could not be downloaded from claude.ai. Check the Internet connection.',
                               '    L’installateur n’a pas pu être téléchargé depuis claude.ai. Vérifiez la connexion Internet.'))
                return False
            result = visible_run(['bash',str(script)],label=label,timeout=600)
    host_setup.refresh_tool_path()
    if result.returncode or not ok_bin(agent):
        print(tr(lang, f'    {name} was not installed. Its messages are above.', f'    {name} n’a pas été installé. Ses messages sont ci-dessus.'))
        return False
    return True


def installed_java_major():
    result=probe(['java','-version']) if ok_bin('java') else None
    if not result:return None
    info=result.stdout+result.stderr
    m=re.search(r'\bversion ["\']?(\d+)',info) or re.search(r'\b(?:openjdk|java) (\d+)(?:[.\s]|$)',info)
    if not m: return None
    version=int(m.group(1))
    if version == 1:
        sub=re.search(r'1\.(\d+)',info)
        if sub: version=int(sub.group(1))
    return version


# Search project roots, not dependencies, generated outputs or tool configuration.
# A finite depth and directory budget keep setup responsive in large workspaces.
SKIP_SCAN_DIRS = {
    '.git', '.agentic', '.gaston', '.agents', '.claude', '.dart_tool', '.gradle',
    '.idea', '.vscode', '.venv', 'venv', 'node_modules', 'build',
    'target', 'out', 'dist', 'coverage', 'vendor', 'Pods', 'DerivedData',
    '__pycache__', 'examples', 'example', 'test', 'tests', '.next', '.pub-cache',
}


def discover_stacks(root, *, max_depth=7, max_directories=10000):
    """Return Java/Flutter candidate root paths relative to a workspace.

    Use sorted filesystem traversal, never follow symlinks, and skip generated
    or dependency directories. Android Gradle builds owned by Flutter are not
    Java backend candidates. Discovery never modifies the filesystem.
    """
    root = Path(root).resolve()
    java, flutter, react_native = set(), set(), set()
    from stack_inventory import package, is_native, is_flutter, is_dependency_copy, is_android_build
    count = 0
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        directory = Path(current)
        relative = directory.relative_to(root)
        depth = len(relative.parts)
        count += 1
        if count > max_directories:
            print(f'    Project scan limited to {max_directories} directories; configure further roots manually.')
            break
        dirs[:] = sorted(d for d in dirs if d not in SKIP_SCAN_DIRS and
                         not (directory/d).is_symlink()) if depth < max_depth else []
        if directory != root and is_dependency_copy(directory, dirs, files):
            dirs[:] = []
            continue
        names = set(files)
        relative_name = relative.as_posix()
        if relative_name == '.': relative_name = '.'
        if 'package.json' in names and is_native(package(directory/'package.json')[0]):
            react_native.add(relative_name)
        if 'pom.xml' in names or (names & {'build.gradle', 'build.gradle.kts'} and not is_android_build(directory, root)):
            java.add(relative_name)
        if 'pubspec.yaml' in names:
            if is_flutter(directory):
                flutter.add(relative_name)

    # Flutter and React Native Android builds are mobile tooling, not backends.
    mobile_roots=flutter | react_native
    java = {p for p in java if not any(
        p.startswith(f + '/android/') or p == f + '/android'
        for f in mobile_roots if f != '.')}
    if '.' in mobile_roots:
        java = {p for p in java if p != 'android' and not p.startswith('android/')}
    return {'java': sorted(java, key=lambda x: (len(Path(x).parts), x)),
            'flutter': sorted(flutter, key=lambda x: (len(Path(x).parts), x))}


def stacks(root):
    """Compatibility helper: only select a root if unambiguous."""
    found = discover_stacks(root)
    return tuple(paths[0] if len(paths) == 1 else None
                 for paths in (found['java'], found['flutter']))


# Earlier versions refused to open after a skipped project choice or a failed test tool.
TEST_TOOL_CHECKS = ('Backend ', 'Mobile ', 'Web ', 'Flutter SDK', 'Disposable ')
PROJECT_CHOICES = {kind: f'Choose which {kind} project to manage on the next dev init run' for kind in ('Java', 'Flutter')}


def settle_open_points(root: Path, local: Path, config_file: Path) -> str | None:
    """Finish a setup whose only open points no longer prevent work.

    Work covers every detected application, so the choice of a main project is
    not needed. Checks that need a missing test tool stay blocked, not passed.
    Returns what to tell the developer, or None when nothing was settled.
    """
    root, status_file, progress_file = Path(root).resolve(), local/'setup-status.json', local/'setup-progress.json'
    try:
        status = json.loads(status_file.read_text(encoding='utf-8'))
        current = json.loads(config_file.read_text(encoding='utf-8'))
        blockers = status['blockers']
        checks, project = status['checks'], current['project']
        tools = [c for c in checks if c.get('status') == 'MISSING' and c['name'].startswith(TEST_TOOL_CHECKS)]
        settled = {*PROJECT_CHOICES.values(), *(c['action'] for c in tools)}
        if (status.get('ready') is not False or status.get('project') != str(root) or not blockers
                or not set(blockers) <= settled):
            return None
        progress = json.loads(progress_file.read_text(encoding='utf-8'))
        if progress['state'] != 'incomplete':
            return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    found, chosen = discover_stacks(root), []
    for kind, action in PROJECT_CHOICES.items():
        if action not in blockers:
            continue
        only = found[kind.lower()][0] if len(found[kind.lower()]) == 1 else None
        if only:
            project[f'{kind.lower()}_root'] = only
            chosen.append(f'{kind} project: {only}')
        for check in checks:
            if check.get('action') == action:
                check.update(status='OK' if only else 'OPTIONAL', action=None if only else action)
    for check in tools:
        check['status'] = 'OPTIONAL'
    status.update(ready=True, blockers=[])
    progress.update(state='ready', serena_required=False)
    # The status goes last: an interruption before it repeats the whole step.
    _atomic_json(config_file, current)
    _atomic_json(progress_file, progress)
    _atomic_json(status_file, status)
    text = 'Setup complete. ' + ('; '.join(chosen) if chosen else 'Every detected application is available') + '.'
    if tools:
        text += (' Checks that need these stay blocked until they are installed: '
                 + ui.shorten(c['name'] for c in tools) + '. Run dev init to install them.')
    return text


def project_test_commands(root, java, flutter, e2e, old):
    generated = {'backend_verify','flutter_analyze','flutter_tests','mobile_e2e'}
    checks=[c for c in old if c.get('name') not in generated]
    if java is not None:
        here=root/java
        if (here/'mvnw').is_file(): command=['./mvnw','-B','verify']
        elif (here/'pom.xml').is_file(): command=['mvn','-B','verify']
        elif (here/'gradlew').is_file(): command=['./gradlew','check']
        elif (here/'build.gradle').is_file() or (here/'build.gradle.kts').is_file(): command=['gradle','check']
        else: command=None
        if command:
            checks.insert(0,{'name':'backend_verify','cwd':java,'command':command,'timeout_seconds':1200})
    if flutter is not None:
        checks.extend([{'name':'flutter_analyze','cwd':flutter,'command':['flutter','analyze'],'timeout_seconds':600},
                       {'name':'flutter_tests','cwd':flutter,'command':['flutter','test'],'timeout_seconds':1200}])
        if e2e == 'maestro':
            # No when_path_exists: missing tests fail the readiness gate, not silently skipped.
            checks.append({'name':'mobile_e2e','cwd':flutter,'command':['maestro','test','.maestro'],'timeout_seconds':1200})
        elif e2e == 'patrol':
            checks.append({'name':'mobile_e2e','cwd':flutter,'command':['patrol','test'],'timeout_seconds':1800})
        elif e2e == 'integration_test':
            checks.append({'name':'mobile_e2e','cwd':flutter,'command':['flutter','test','integration_test'],'timeout_seconds':1800})
    return checks


def android_sdk_tools(name):
    """Look for Android SDK executables without requiring Flutter or PATH changes."""
    from_env = [os.environ.get('ANDROID_HOME'), os.environ.get('ANDROID_SDK_ROOT')]
    homes = [Path(p).expanduser() for p in from_env if p]
    homes.extend([Path.home() / 'Android/Sdk', Path.home() / 'Library/Android/sdk'])
    candidates = [Path(x) / sub / name for x in homes
                  for sub in (('platform-tools',) if name == 'adb' else ('emulator',))]
    found = shutil.which(name)
    if found:
        return str(found)
    for path in candidates:
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return None


def devices_running():
    binary = android_sdk_tools('adb')
    if not binary:
        return 0
    result=probe([binary,'devices'],timeout=15)
    return sum('\tdevice' in line for line in result.stdout.splitlines()[1:]) if result and result.returncode == 0 else 0


def lead_mcp_agents(preferences: dict) -> tuple[str, ...]:
    """Only the Lead gets interactive testing MCP registrations during init.

    Codex's `mcp add` is user-wide, not role-specific. Do not modify that
    global scope in a toolkit which promises enrolled-session isolation.
    Claude's --scope local is tied to the workspace.
    """
    return ('claude',) if preferences.get('reviewer') == 'claude' else ()


def registration_status(provider):
    if not ok_bin(provider):return False
    result=probe([provider,'mcp','get','maestro'],timeout=15)
    return bool(result and result.returncode==0)


def check_auth(provider):
    cmd=['codex','login','status'] if provider=='codex' else ['claude','auth','status']
    result=probe(cmd,timeout=12)
    if result is None:return None
    # Authentication CLI may change syntax. Treat unrecognized options as unknown.
    msg=(result.stderr+result.stdout).lower()
    if 'unknown command' in msg or 'unknown option' in msg or 'unrecognized' in msg:return None
    try:
        raw=json.loads(result.stdout)
        if isinstance(raw,dict) and raw.get('loggedIn') is False:return False
    except ValueError:pass
    if 'not logged in' in msg or 'not authenticated' in msg:return False
    return result.returncode==0



def validate_selected_models(current: dict, active_roles, mark):
    """Automatic model preflight invoked by dev init.

    A local CLI catalog verifies Codex model/effort support. Claude model IDs and
    effort syntax are validated locally, but account entitlements
    are only confirmed on a live enrolled session.
    """
    from model_menu import verify_codex_model_effort
    models = current.get('models', {})
    for role, provider in active_roles:
        key = provider + '_' + role
        model = models.get(key)
        title = f'{provider} {role} model/effort'
        if not isinstance(model, str) or not model.strip():
            mark(title, False, 'Choose a model in dev init')
            continue
        effort = current.get('reasoning', {}).get(key)
        if effort is None:
            mark(title, False, 'Choose a reasoning level in dev init')
            continue
        if provider == 'codex':
            ok, detail = verify_codex_model_effort(model, effort, verified=current.get('codex_verified_pairs'))
            mark(title, ok, detail)
        elif provider == 'claude':
            supported = effort in effort_choices('claude', model)
            mark(title, supported,
                 f'Claude effort {effort!r} is not a recognized CLI effort.')
            mark('Claude model ID',valid_model_id('claude',model), 'Enter an exact Claude model ID in dev models.')



DATABASE_ENGINES = ('postgresql','mysql','none')


def select_database_engine(preferences, *, interactive, lang='en', change=False):
    """One active setup environment. Never uninstall or migrate existing data."""
    saved = preferences.get('database_engine')
    default = saved if saved in DATABASE_ENGINES else 'postgresql'
    if not interactive or (saved in DATABASE_ENGINES and not change):
        return default
    ui.section(tr(lang,'Choose one database environment for this workspace:',
                  'Choisissez un seul environnement de base de données :'), indent=4)
    if menu.available():
        print(tr(lang,'    Existing database data is preserved.','    Les données existantes sont conservées.'))
        return menu.select([('postgresql','PostgreSQL'),('mysql','MySQL'),('none',tr(lang,'No database','Sans base de données'))],
                           default=default,escape=default,indent=4)
    print('    1. PostgreSQL')
    print('    2. MySQL')
    print(tr(lang,'    3. No database','    3. Sans base de données'))
    print(tr(lang,'    Existing database data is preserved.','    Les données existantes sont conservées.'))
    choices = dict(zip(('1','2','3'),DATABASE_ENGINES))
    while True:
        answer = input(ui.prompt_label(tr(lang,
            f'    Database (1/2/3) [default: {default}]: ',
            f'    Base de données (1/2/3) [défaut : {default}] : '))).strip().lower()
        if not answer:
            return default
        answer = choices.get(answer,answer)
        if answer in DATABASE_ENGINES:
            return answer
        print(tr(lang,'    Choose exactly one option.','    Choisissez exactement une option.'))


def database_tools(engine):
    if engine == 'postgresql':
        return ('PostgreSQL client (psql)','psql','Docker engine (disposable PostgreSQL prerequisite)')
    if engine == 'mysql':
        return ('MySQL client (mysql)','mysql','Docker engine (disposable MySQL prerequisite)')
    if engine == 'none':
        return (None,None,None)
    raise ValueError('Unsupported database environment')


def backend_test_readiness(root: Path, java: str | None, *, database='postgresql', native_backend=False) -> dict[str, bool]:
    """Check runnable backend tooling without modifying the application or host OS."""
    if java is None and not native_backend:
        return {}
    checks = {'curl':ok_bin('curl')}
    if java is not None:
        base = Path(root)/java
        runner = next((check for check in project_test_commands(Path(root),java,None,'none',[])
                       if check.get('name') == 'backend_verify'), None)
        command = runner['command'][0] if runner else None
        runner_ok = bool(command and
                         ((base/command).is_file() and os.access(base/command,os.X_OK)
                          if command.startswith('./') else ok_bin(command)))
        checks.update({'Java >= 17': (installed_java_major() or 0) >= 17,
                       'Java test runner': runner_ok})
    client_label, client, docker_label = database_tools(database)
    if client:
        ready = host_setup.psql_ready if database == 'postgresql' else host_setup.mysql_ready
        checks[client_label] = ok_bin(client) and ready()
        checks[docker_label] = bool(host_setup.daemon_id(host_setup.local_docker())) if ok_bin('docker') else False
    return checks


def mobile_test_readiness(e2e: str, *, flutter: str | None, lead_agents=()) -> dict[str, bool]:
    """A testing environment may be installed before an application or device exists."""
    if e2e == 'none':
        return {}
    if e2e == 'maestro':
        from eng import detected_maestro
        return {'Java >= 17':(installed_java_major() or 0) >= 17,
                'Maestro CLI':bool(detected_maestro()),
                **{f'{agent} Maestro MCP':registration_status(agent) for agent in lead_agents},
                **({'Flutter SDK':ok_bin('flutter')} if flutter is not None else {})}
    if e2e == 'patrol':
        return {'Patrol CLI':ok_bin('patrol'),
                **({'Flutter SDK':ok_bin('flutter')} if flutter is not None else {})}
    return {'Flutter SDK':ok_bin('flutter')} if flutter is not None else {}


def backend_packages(root: Path, java: str | None, state: dict, *, database='postgresql') -> list[str]:
    """Name the missing system packages behind a backend readiness report."""
    client_label, client, docker_label = database_tools(database)
    tools = [('curl','curl'), ('Java >= 17','java'), (client_label,client)]
    missing = [key for name, key in tools if key and state.get(name) is False]
    if java is not None and not state.get('Java test runner'):
        base = Path(root)/java
        # Wrappers belong to the app; do not chmod or replace them implicitly.
        if not (base/'mvnw').exists() and not (base/'gradlew').exists():
            if (base/'pom.xml').exists(): missing.append('maven')
            elif any((base/n).exists() for n in ('build.gradle','build.gradle.kts')):
                missing.append('gradle')
    if docker_label and not state.get(docker_label) and not ok_bin('docker'):
        missing.append('docker')
    return missing


def database_check(engine: str, *, run: bool, progress: dict, save_progress) -> tuple[bool, str]:
    """Return (passed, explanation). A container starts only when run is True."""
    smoke, fingerprint = {'postgresql': (host_setup.postgres_smoke, host_setup.fingerprint),
                          'mysql': (host_setup.mysql_smoke, host_setup.mysql_fingerprint)}[engine]
    key = 'postgres_smoke' if engine == 'postgresql' else 'mysql_smoke'
    prefix = host_setup.local_docker()
    if not prefix or not host_setup.daemon_id(prefix):
        return False, 'Local Docker engine unavailable; the database test did not run.'
    previous, current = progress.get(key), fingerprint(prefix)
    if current and isinstance(previous, dict) and previous.get('fingerprint') == current and previous.get('status') == 'pass':
        return True, 'Previously verified on this Docker engine and image; not rerun.'
    if not run:
        return False, 'The database test did not run.'
    result = smoke(prefix)
    result['fingerprint'] = fingerprint(prefix) if result['status'] == 'pass' else None
    progress[key] = result
    save_progress()
    return result['status'] == 'pass', result['reason']


def codex_review_needed(root: Path, progress: dict, trust: dict) -> bool:
    from native_hooks import codex_review_fingerprint
    fingerprint=codex_review_fingerprint(root)
    return (trust.get('status')!='trust_recorded' or fingerprint is None
            or progress.get('codex_reviewed_declarations')!=fingerprint)


def remember_codex_review(root: Path, progress: dict, trust: dict, *, exit_code: int,
                          presented_fingerprint: str | None) -> bool:
    """Record completion of the local UI visit, never provider consent."""
    from native_hooks import codex_review_fingerprint
    fingerprint=codex_review_fingerprint(root)
    if (type(exit_code) is int and exit_code==0 and fingerprint is not None
            and fingerprint==presented_fingerprint and trust.get('status')=='trust_recorded'):
        progress['codex_reviewed_declarations']=fingerprint
        return True
    progress.pop('codex_reviewed_declarations',None)
    return False


def open_codex_hook_review(root: Path) -> int:
    """Open a disposable native review, never a saved engineering session.

    On supported Linux terminals, request a normal quit only after observing
    the native review, human interaction and newly persisted provider evidence.
    Otherwise keep the foreground chat available for ordinary human exit.
    """
    from model_menu import codex_foreground_command
    from platform_compat import prepare_subprocess
    from native_hooks import codex_review_fingerprint, codex_trust_status
    import hook_review_terminal
    native=codex_foreground_command(['codex'],cwd=root)
    command, child_env, _ = prepare_subprocess(native)
    with ui.preserve_terminal_modes():
        if '--no-daemon' in native and hook_review_terminal.available():
            presented=codex_review_fingerprint(root)
            if presented is not None:
                return hook_review_terminal.run_native_review(command,cwd=root,env=child_env,
                    snapshot=lambda:codex_trust_status(root,include_evidence=True),
                    declaration_matches=lambda:codex_review_fingerprint(root)==presented)
        process = subprocess.Popen(command, cwd=root, env=child_env)
        while True:
            try:
                return process.wait()
            except KeyboardInterrupt:
                if process.poll() is not None:
                    return 130
