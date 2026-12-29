"""Setup steps that a project configured by an earlier release can still need.

`dev init` runs these steps on every setup. `dev update` replaces the engine but
cannot rerun setup, and the previous release performs the update, so:

- `dev update` runs announce(): it names each open step and changes nothing.
- the next `dev` runs offer_open_steps(): it asks about each open step once.

Add any setup step that existing projects also need to STEPS. test_readiness.py
fails when run_setup asks about something that is neither here nor listed there
with the reason existing projects do not need it.

An answer other than yes is remembered, so ordinary starts do not repeat the
question. `dev init` always asks again.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import sys
from typing import Callable

ANSWERS = 'setup-answers.json'
# Not 'isolated_checks', which holds answers to the question v2.8.0 and v2.9.0
# asked: turning Ubuntu's protection off. A no to that is not a no to this.
ISOLATED_CHECKS_ANSWER = 'isolated_checks_permission'


@dataclass
class Context:
    root: Path
    config: dict
    local: Path
    interactive: bool
    lang: str
    ask: Callable


@dataclass(frozen=True)
class Step:
    name: str
    problem: Callable  # (context) -> one sentence when the step is open, else None
    offer: Callable    # (context) -> asks before any change
    answered: Callable # (context) -> the developer already decided


def _tr(context, english, french):
    return french if context.lang == 'fr' else english


def _read(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _remember(folder: Path, name: str, answer) -> None:
    from setup_wizard import _atomic_json
    saved = _read(folder/ANSWERS)
    if saved.get(name) != answer:
        try:
            _atomic_json(folder/ANSWERS, {**saved, name: answer})
        except OSError:
            pass  # Asking once more is better than stopping the developer.


def _machine() -> Path:
    """The Ubuntu setting belongs to the machine, so one answer covers its projects."""
    from central_update import home
    return home()


# Offline managed checks ----------------------------------------------------

def _uses_isolated_checks(context) -> bool:
    roots = context.config.get('project', {}).get('discovered_roots', {})
    if roots.get('java') or roots.get('web'):
        return True
    import native_stack
    return any(set(row['technologies']) - {'Python'} for row in native_stack.tested_components(context.root))


def isolated_checks(context) -> str | None:
    """Return why managed checks cannot run isolated here, after offering the known fix."""
    from network_isolation import unavailable_reason
    from terminal_ui import busy
    import linux_userns
    checking = _tr(context, 'Checking the testing tools', 'Vérification des outils de test')
    with busy(checking):
        reason = unavailable_reason()
    if not linux_userns.needs_permission(lambda: reason):
        return reason
    outcome = linux_userns.offer(interactive=context.interactive, ask=context.ask,
                                 probe=unavailable_reason, lang=context.lang)
    with busy(checking):
        reason = unavailable_reason()
    if outcome == 'not_attempted':
        return reason and reason + '. ' + linux_userns.blocked_hint()  # The offer explains it otherwise.
    if outcome != 'applied':
        _remember(_machine(), ISOLATED_CHECKS_ANSWER, outcome)
    return reason


def _isolated_checks_problem(context):
    from network_isolation import unavailable_reason
    import linux_userns
    if linux_userns.turned_off_by_gaston():  # Concerns the machine, whatever this project checks.
        return _tr(context, 'An Ubuntu protection that Gaston turned off on this machine can be turned back on.',
                            'Une protection d’Ubuntu que Gaston a désactivée sur cette machine peut être réactivée.')
    # The setting is a cheap file read. Only then look at the project and probe.
    if not linux_userns.restricted() or not _uses_isolated_checks(context) or unavailable_reason() is None:
        return None
    return _tr(context, 'Ubuntu blocks isolated backend, API and browser checks until Gaston has its own permission.',
                        'Ubuntu bloque les vérifications backend, API et navigateur isolées tant que Gaston n’a pas sa propre autorisation.')


# Codex hook approval -------------------------------------------------------

def codex_hooks_need_review(context, progress) -> bool:
    """Prefer the answer of Codex itself; fall back to Gaston's own record."""
    from native_hooks import _managed_hook_command, codex_review_fingerprint, codex_trust_status, hook_script
    import codex_launch
    import setup_wizard
    if not setup_wizard.codex_review_needed(context.root, progress, codex_trust_status(context.root)):
        return False
    script = hook_script(context.root)
    if codex_launch.hooks_approved(context.root, lambda command: _managed_hook_command(command, 'codex', script)):
        # Approved in an ordinary Codex conversation instead of through Gaston.
        progress['codex_reviewed_declarations'] = codex_review_fingerprint(context.root)
        setup_wizard._atomic_json(context.local/'setup-progress.json', progress)
        return False
    return True


def codex_hooks(context, progress) -> dict:
    """Let the developer review changed hooks in Codex; return Codex's recorded state."""
    from native_hooks import STABLE_HOOK_ENTRY, codex_review_fingerprint, codex_trust_status, hook_script
    from session_store import Store
    import setup_wizard
    import terminal_ui as ui
    root, lang, tr = context.root, context.lang, setup_wizard.tr
    if not context.interactive or not codex_hooks_need_review(context, progress):
        return codex_trust_status(root)
    script = hook_script(root)
    print()
    ui.section(tr(lang, 'Codex needs your approval', 'Codex a besoin de votre accord'))
    ui.note(tr(lang,
        'Gaston adds four hooks to Codex. They recognise Gaston’s sessions and stop file edits outside a role’s limits, including private files such as .env. Only you can approve them, inside Codex.',
        'Gaston ajoute quatre hooks à Codex. Ils reconnaissent les sessions Gaston et arrêtent les modifications hors des limites d’un rôle, y compris les fichiers privés comme .env. Vous seul pouvez les approuver, dans Codex.'), indent=2, tone=None)
    ui.note(tr(lang,
        'Approve them only if they belong to this folder and run this file. If Codex stays open afterwards, type /exit.',
        'Ne les approuvez que s’ils appartiennent à ce dossier et lancent ce fichier. Si Codex reste ouvert ensuite, tapez /exit.'), indent=2)
    print(f'    {script}')  # Never wrapped, so it can be compared.
    if script.parts[-len(STABLE_HOOK_ENTRY.parts):] == STABLE_HOOK_ENTRY.parts:
        ui.note(tr(lang,
            'You approve once for this project. After that, signed Gaston updates can change what these hooks do without Codex asking you again. Codex asks again only if the hook command itself changes.',
            'Vous autorisez une seule fois pour ce projet. Ensuite, les mises à jour signées de Gaston peuvent changer ce que font ces hooks sans que Codex vous redemande. Codex ne redemande que si la commande du hook change.'), indent=2)
    if os.name == 'nt':
        ui.note(tr(lang, 'Codex may then ask to set up its own sandbox. That is separate: you can choose Quit and do it later.',
                         'Codex peut ensuite proposer d’installer son propre bac à sable. C’est indépendant : vous pouvez choisir Quit et le faire plus tard.'), indent=2)
    presented = codex_review_fingerprint(root)
    if not context.ask(tr(lang, 'Open Codex to review these hooks?', 'Ouvrir Codex pour vérifier ces hooks ?'),
                       default=True, interactive=True, lang=lang):
        _remember(context.local, 'codex_hooks', presented)
        return codex_trust_status(root)
    # The trust choice stays with the developer. Codex records its own
    # approval; no bypass flag, writing provider trust or fake PASS.
    progress.pop('codex_reviewed_declarations', None)
    setup_wizard._atomic_json(context.local/'setup-progress.json', progress)
    code = None
    try:
        code = setup_wizard.open_codex_hook_review(root)
        if code:
            ui.note(tr(lang, f'Codex exited with status {code}; checking saved approval independently.',
                             f'Codex a quitté avec le code {code} ; vérification indépendante de l’accord.'), indent=6)
    except (OSError, KeyboardInterrupt) as exc:
        print(tr(lang, f'    Codex hook review not completed: {exc}',
                       f'    Vérification des hooks Codex interrompue : {exc}'))
    # A launcher exit alone is not proof that the workspace is idle. Preserve
    # the incomplete checkpoint if native chats remain, rather than reporting
    # an unusable setup as ready.
    Store(root).assert_idle_for_setup()
    trust = codex_trust_status(root)
    setup_wizard.remember_codex_review(root, progress, trust, exit_code=code, presented_fingerprint=presented)
    setup_wizard._atomic_json(context.local/'setup-progress.json', progress)
    _remember(context.local, 'codex_hooks', presented)
    return trust


def _codex_hooks_problem(context):
    from native_hooks import hook_configuration_issues
    import setup_wizard
    preferences = context.config.get('preferences', {})
    if ('codex' not in (preferences.get('builder'), preferences.get('reviewer')) or not shutil.which('codex')
            or hook_configuration_issues(context.root)
            or not codex_hooks_need_review(context, setup_wizard._load_progress(context.local, context.root))):
        return None
    return _tr(context, 'Codex skips the updated Gaston hooks until you review them. Its edits to private files such as .env are not blocked until then.',
                        'Codex ignore les hooks Gaston mis à jour jusqu’à votre vérification. D’ici là, ses modifications de fichiers privés comme .env ne sont pas bloquées.')


def _offer_codex_hooks(context):
    import setup_wizard
    codex_hooks(context, setup_wizard._load_progress(context.local, context.root))


def _codex_hooks_answered(context):
    from native_hooks import codex_review_fingerprint
    answer = _read(context.local/ANSWERS).get('codex_hooks')
    return answer is not None and answer == codex_review_fingerprint(context.root)


# Serena --------------------------------------------------------------------

def serena(context, *, required) -> bool:
    """New projects need Serena; existing ones may decline and keep working."""
    import serena_tools
    ready = serena_tools.setup_readiness(context.root, interactive=context.interactive, ask=context.ask,
                                         lang=context.lang, required=required)
    if context.interactive and not ready:
        _remember(context.local, 'serena', 'not_installed')
    return ready


def _serena_problem(context):
    import serena_tools
    if serena_tools.executable(context.root):
        return None
    return _tr(context, 'Serena, the code search that new projects include, is not installed for this project.',
                        'Serena, la recherche de code incluse dans les nouveaux projets, n’est pas installée pour ce projet.')


# Test tools of applications added after setup --------------------------------

def _test_tools_problem(context):
    import project_tools
    return project_tools.problem(context)


def _offer_test_tools(context):
    import project_tools
    project_tools.offer(context)


STEPS = (
    Step('isolated_checks', _isolated_checks_problem, isolated_checks,
         lambda context: ISOLATED_CHECKS_ANSWER in _read(_machine()/ANSWERS)),
    Step('codex_hooks', _codex_hooks_problem, _offer_codex_hooks, _codex_hooks_answered),
    Step('serena', _serena_problem, lambda context: serena(context, required=False),
         lambda context: 'serena' in _read(context.local/ANSWERS)),
    # Its own record says what was answered, for each kind of test.
    Step('test_tools', _test_tools_problem, _offer_test_tools, lambda _context: False),
)


def open_steps(context) -> list[tuple[Step, str]]:
    found = []
    for step in STEPS:
        try:
            problem = None if step.answered(context) else step.problem(context)
        except (OSError, ValueError, RuntimeError):
            continue  # The step's own tool reports the failure when it is used.
        if problem:
            found.append((step, problem))
    return found


@contextmanager
def central_project(root: Path):
    """The updater imports this module without the environment `dev` prepares."""
    names = {'GASTON_ENGINE_MODE': 'central', 'GASTON_ENGINE_PROJECT': str(root)}
    saved = {name: os.environ.get(name) for name in names}
    os.environ.update(names)
    try:
        yield
    finally:
        for name, value in saved.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def announce(root, *, output=print) -> None:
    """Name the open steps after an update, without asking or changing anything."""
    root = Path(root).resolve()
    local = root/'.gaston/local'
    config = _read(root/'.gaston/config.json')
    if _read(local/'setup-status.json').get('ready') is not True:
        return  # `dev` already sends an unfinished project to `dev init`.
    lang = config.get('preferences', {}).get('setup_language') or 'en'
    context = Context(root, config, local, interactive=False, lang=lang, ask=lambda *_a, **_k: False)
    with central_project(root):
        found = open_steps(context)
    if not found:
        return
    output(_tr(context, 'To finish this update, run dev. It explains each point and asks before changing anything:',
                        'Pour terminer cette mise à jour, lancez dev. Il explique chaque point et demande avant toute modification :'))
    for _, problem in found:
        output('  - ' + problem)


def offer_open_steps(root, config, local, *, lang) -> None:
    """Ask once, at an ordinary start, about what an update could not set up."""
    from session_store import Store
    from setup_wizard import yesno
    import terminal_ui as ui
    if not sys.stdin.isatty():
        return
    root = Path(root).resolve()
    context = Context(root, config, Path(local), interactive=True, lang=lang, ask=yesno)
    found = open_steps(context)
    if not found:
        return
    store = Store(root)
    try:
        with store.lead_gate():
            store.assert_idle_for_setup()
            for step, problem in found:
                ui.note(problem, indent=2, tone=None)
                step.offer(context)
    except (OSError, ValueError, RuntimeError) as exc:
        # Another conversation is open, or a tool failed. Starting still works.
        ui.note(_tr(context, f'Not finished: {exc} Run dev init to continue later.',
                             f'Non terminé : {exc} Lancez dev init pour continuer plus tard.'), indent=2)
