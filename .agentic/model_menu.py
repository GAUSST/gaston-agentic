"""Model selection and per-model CLI reasoning capability checks.

Claude choices are the exact IDs that the installed Claude Code reports. Codex's local, experimental ``codex debug models``
metadata is the normal source of supported per-model efforts. Hidden catalog
entries remain available for exact ID input. If metadata is missing, a single
explicitly selected pair can be checked with an ephemeral Codex turn. Neither
metadata nor historical check evidence guarantees future account access.
"""
from __future__ import annotations
from functools import lru_cache
import json
import re
import shutil
import subprocess
import tempfile
import terminal_menu as menu
import terminal_ui as ui

# Used only when the installed Claude Code does not say which models it offers:
# published IDs, newest first in each family, with the first Claude Code version
# that supports them. See https://code.claude.com/docs/en/model-config
CLAUDE_FAMILIES = (
    (('claude-sonnet-5-6', (2, 1, 354)), ('claude-sonnet-5-5', None)),
    (('claude-opus-5-6', (2, 1, 354)), ('claude-opus-5-5', None)),
    (('claude-haiku-5-5', None),),
    (('claude-fable-5-2', (2, 1, 321)),),
)
# Aliases saved by old releases stay on the models they have always meant here.
# Following the newest release would switch a developer's model silently.
_LEGACY_CLAUDE = {'sonnet': 'claude-sonnet-5-5', 'opus': 'claude-opus-5-5', 'haiku': 'claude-haiku-5-5'}


def claude_model_id(model):
    return _LEGACY_CLAUDE.get(model, model)


def normalize_models(config):
    for key, model in config.get('models', {}).items():
        if key.startswith('claude_') and isinstance(model, str):
            config['models'][key] = claude_model_id(model)
    return config


def valid_model_id(provider, value):
    if not isinstance(value, str) or len(value) > 128:
        return False
    if provider == 'codex':
        return bool(_MODEL_ID.fullmatch(value))
    return provider == 'claude' and bool(re.fullmatch(r'claude-[a-z0-9]+(?:-[a-z0-9]+)+', value))

# These are *possible* levels, not a promise for every account/model.
REASONING_LEVELS = {
    'claude': ('low', 'medium', 'high', 'xhigh', 'max'),
    'codex': ('low', 'medium', 'high', 'xhigh', 'max'),
}
# Gaston's permitted Codex scale; catalog entries and direct checks use the same filter.
CODEX_EFFORT_ORDER = REASONING_LEVELS['codex']
CODEX_EXCLUDED_EFFORTS = ('none', 'minimal', 'ultra')
_MODEL_ID = re.compile(r'gpt-[\w.\-]+\Z')


class CodexCatalog(dict):
    """Full metadata with picker visibility kept separate."""
    def __init__(self):
        super().__init__()
        self.hidden = set()


def parse_codex_catalog(value, *, include_hidden=False):
    """Return {model_id: supported_effort_tuple} from the model entries ONLY.

    Accepts both the modern `supported_reasoning_levels` catalog field and the
    older `supported_reasoning_efforts` field. Never guesses from an API schema.
    Empty tuple means the CLI supplied no usable supported-effort information.
    """
    entries = value.get('models') if isinstance(value, dict) else value
    if not isinstance(entries, list):
        return {}
    catalog = CodexCatalog()
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        slug = entry.get('slug') or entry.get('model') or entry.get('id')
        if not isinstance(slug, str) or not _MODEL_ID.fullmatch(slug):
            continue
        hidden = entry.get('show_in_picker') is False or entry.get('visibility') in ('hide', 'hidden')
        if hidden:
            if not include_hidden:
                continue
            catalog.hidden.add(slug)
        if entry.get('supported_reasoning_levels') is not None:
            raw = entry['supported_reasoning_levels']
        else:
            raw = entry.get('supported_reasoning_efforts')
        levels = []
        if isinstance(raw, list):
            for choice in raw:
                if isinstance(choice, dict):
                    level = choice.get('effort') or choice.get('value') or choice.get('level')
                elif isinstance(choice, str):
                    level = choice
                else:
                    continue
                if level in CODEX_EFFORT_ORDER and level not in levels:
                    levels.append(level)
        catalog[slug] = tuple(sorted(levels, key=CODEX_EFFORT_ORDER.index))
    return catalog


# A catalog can contain many models and lengthy descriptions. Do not parse a
# truncated result as authoritative metadata or direct execution evidence.
_CODEX_CATALOG_TIMEOUT = 30
_CODEX_DIRECT_TIMEOUT = 180
_CODEX_OUTPUT_LIMIT = 2 * 1024 * 1024


def _run_codex_probe(argv, *, cwd, timeout, program='codex', input_text=None):
    """Use the same native launcher and bounded owned runner as verification.

    On Windows npm's Codex entry point is often a .cmd shim. Running the bare
    command through subprocess.run is not equivalent to launching it in a shell.
    """
    from platform_compat import prepare_subprocess, run_verification_process
    try:
        executable = shutil.which(program)
        if not executable:
            return {'exit_code': None, 'reason': 'cli_unavailable'}
        command, env, _ = prepare_subprocess([executable, *argv])
        result = run_verification_process(command, cwd=cwd, env=env, timeout=timeout,
                                          output_limit=_CODEX_OUTPUT_LIMIT, input_text=input_text)
        if any(len(result.get(stream, '')) >= _CODEX_OUTPUT_LIMIT for stream in ('stdout', 'stderr')):
            return {'exit_code': None, 'reason': 'output_limit'}
        return result
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        return {'exit_code': None, 'reason': 'execution_failed'}


def codex_foreground_command(argv, *, cwd):
    """Use embedded Codex for owned interactive sessions when supported.

    Shared app-server attachment can inherit the daemon's environment rather
    than the role-specific environment and break hook/MCP process ancestry.
    Probe only local CLI help, never send a prompt. Older CLIs that successfully
    advertise no such option retain their existing command.
    """
    args=list(argv)
    if not args or args[0]!='codex' or '--no-daemon' in args:
        return args
    result=_run_codex_probe(['--help'],cwd=cwd,timeout=15)
    if result.get('exit_code')!=0:
        raise RuntimeError('Cannot inspect Codex foreground capabilities; check the CLI and rerun dev init.')
    if re.search(r'(?m)^\s*--no-daemon(?:\s|$)',result.get('stdout','')):
        args.insert(1,'--no-daemon')
    return args


@lru_cache(maxsize=1)
def codex_catalog_details():
    """Read the local Codex CLI catalog without making a model inference call."""
    try:
        with tempfile.TemporaryDirectory(prefix='gaston-codex-catalog-') as tmp:
            result = _run_codex_probe(['debug', 'models'], cwd=tmp, timeout=_CODEX_CATALOG_TIMEOUT)
        if result.get('exit_code') != 0 or result.get('reason'):
            return {}
        return parse_codex_catalog(json.loads(result.get('stdout', '')), include_hidden=True)
    except (OSError, ValueError):
        return {}


def codex_catalog():
    details = codex_catalog_details()
    return sorted(set(details) - getattr(details, 'hidden', set()))


@lru_cache(maxsize=1)
def claude_cli_version():
    """Return the installed Claude Code version as a tuple, or None if unknown."""
    try:
        with tempfile.TemporaryDirectory(prefix='gaston-claude-version-') as tmp:
            result = _run_codex_probe(['--version'], cwd=tmp, timeout=15, program='claude')
    except OSError:
        return None
    match = re.search(r'(?<!\d)(\d+)\.(\d+)\.(\d+)', result.get('stdout') or '')
    return tuple(map(int, match.groups())) if result.get('exit_code') == 0 and match else None


# The question the Claude Agent SDK asks at startup. Claude Code answers it without
# a prompt, a sign-in or a model call. Leaving out the user's settings keeps their
# hooks from running and their MCP servers from starting.
_CLAUDE_MODELS_ARGV = ('-p', '--input-format', 'stream-json', '--output-format', 'stream-json', '--verbose',
                       '--no-session-persistence', '--setting-sources=', '--strict-mcp-config')
_CLAUDE_MODELS_REQUEST = '{"type":"control_request","request_id":"gaston","request":{"subtype":"initialize"}}\n'


def _claude_family(model):
    """The name in an ID such as claude-opus-5-6 or the older claude-3-opus-20240229."""
    match = re.search(r'-([a-z]+)(?=-|$)', model)
    return match[1] if match else None


def parse_claude_models(output):
    """Return the exact model IDs in Claude Code's answer, or () if it has none."""
    for line in output.splitlines():
        try:
            answer = json.loads(line)['response']['response']['models']
        except (ValueError, KeyError, TypeError):
            continue
        if not isinstance(answer, list):
            continue
        # "[1m]" selects a longer context of the same model. Names of other
        # providers, such as Bedrock's, are not IDs that Gaston can save.
        found = (str(entry.get('resolvedModel') or '').removesuffix('[1m]') for entry in answer if isinstance(entry, dict))
        return tuple(dict.fromkeys(model for model in found if valid_model_id('claude', model)))
    return ()


@lru_cache(maxsize=1)
def claude_installed_models():
    """Ask the installed Claude Code which models it offers. () means it did not say."""
    try:
        with tempfile.TemporaryDirectory(prefix='gaston-claude-models-') as tmp:
            result = _run_codex_probe(_CLAUDE_MODELS_ARGV, cwd=tmp, timeout=30, program='claude',
                                      input_text=_CLAUDE_MODELS_REQUEST)
    except OSError:
        return ()
    return parse_claude_models(result.get('stdout') or '') if result.get('exit_code') == 0 else ()


def claude_choices():
    """Newest model of each family that the installed Claude Code supports."""
    newest = {}
    for model in claude_installed_models():
        family = _claude_family(model)
        if family and (family not in newest or _version_order(model) > _version_order(newest[family])):
            newest[family] = model
    if newest:
        # Known families keep their place, so the recommended one stays the same.
        order = [_claude_family(models[0][0]) for models in CLAUDE_FAMILIES]
        ranked = sorted(newest, key=lambda family: order.index(family) if family in order else len(order))
        return [(newest[family], newest[family]) for family in ranked]
    version = claude_cli_version()
    supported = ([model for model, needs in family if not (needs and version and version < needs)]
                 for family in CLAUDE_FAMILIES)
    return [(models[0], models[0]) for models in supported if models]


def _version_order(model):
    # Release dates, as in claude-sonnet-4-5-20250929, are not version numbers.
    return tuple(int(n) for n in re.findall(r'\d+', model) if len(n) < 4), model


def newer_model(provider, model, *, catalog=None):
    """Name the newest model of the same family if it is newer than this one, else None.

    This is only for telling the developer. Nothing may switch a saved model.
    """
    if provider == 'claude':
        family = _claude_family(model or '')
        newest = next((choice for choice, _ in claude_choices() if family and _claude_family(choice) == family), None)
        return newest if newest and _version_order(newest)[0] > _version_order(model)[0] else None
    family = re.search(r'(?<![a-z])(sol|astra|luna|terra)(?![a-z])', model or '')
    if not family:
        return None
    details = codex_catalog_details() if catalog is None else catalog
    available = [m for m, levels in details.items() if levels and m not in getattr(details, 'hidden', set())]
    related = [m for m in available if re.search(r'(?<![a-z])' + family[1] + r'(?![a-z])', m)]
    newest = max(related, key=_version_order, default=None)
    return newest if newest and _version_order(newest)[0] > _version_order(model)[0] else None


def model_choices(provider, role, *, catalog=None):
    """The newest model ID of each family; custom ID remains a separate option.

    Labels are *exact CLI model IDs*, never ambiguous family nicknames.
    """
    if provider == 'claude':
        return claude_choices()
    if provider != 'codex':
        raise ValueError('Unsupported provider')
    available = codex_catalog() if catalog is None else [m for m in catalog if m not in getattr(catalog, 'hidden', set())]
    # Sol first for both roles: Codex describes Luna as a model for easier tasks,
    # and it is reported to stop without editing on long Builder instructions.
    families = ('sol', 'luna', 'astra') if role == 'builder' else ('sol', 'astra', 'luna')
    choices = []
    for family in families:
        matched = [slug for slug in available if isinstance(slug, str)
                   and _MODEL_ID.fullmatch(slug)
                   and re.search(r'(?<![a-z])' + family + r'(?![a-z])', slug)]
        if matched:
            selected = max(matched, key=_version_order)
            choices.append((selected, selected))
    return choices


def recommended_model(provider, role, *, catalog=None):
    choices = model_choices(provider, role, catalog=catalog)
    return choices[0][0] if choices else None


def effort_choices(provider, model=None, *, catalog=None, verified=None):
    """Return model-specific options for Codex, documented levels for Claude.

    `catalog` can be a parsed {model: efforts} map in tests. Missing Codex
    metadata is NOT treated as support for generic options.
    """
    if provider == 'claude':
        return REASONING_LEVELS['claude']
    if provider != 'codex':
        raise ValueError('Unsupported provider')
    if model is None:  # Only for callers displaying the generic scale.
        return REASONING_LEVELS['codex']
    details = codex_catalog_details() if catalog is None else catalog
    return tuple(e for e in details.get(model, ()) if e in CODEX_EFFORT_ORDER) or verified_efforts(verified, model)


def configured_effort(config, provider, role, *, catalog=None):
    key = provider + '_' + role
    current = config.get('reasoning', {}).get(key)
    model = config.get('models', {}).get(key)
    levels = effort_choices(provider, model=model, catalog=catalog, verified=config.get('codex_verified_pairs')) if model else REASONING_LEVELS[provider]
    target = 'low' if role == 'builder' else 'medium'
    # Do not silently downgrade a saved choice after switching models. The
    # per-model preflight rejects incompatible choices with a concrete error.
    valid_values = CODEX_EFFORT_ORDER if provider == 'codex' else REASONING_LEVELS['claude']
    if current in valid_values or (provider == 'codex' and current in CODEX_EXCLUDED_EFFORTS):
        # Retain a removed saved value only to report a blocker, not to launch it.
        return current
    if target in levels or not levels:
        return target
    return levels[0]


def verify_codex_model_effort(model, effort, *, catalog=None, verified=None):
    """Return (ok, reason) using *installed CLI* metadata, not API guesses."""
    if effort not in CODEX_EFFORT_ORDER:
        return False, f'Reasoning {effort!r} is not enabled in Gaston. Choose a permitted level in ./dev models.'
    details = codex_catalog_details() if catalog is None else catalog
    levels = tuple(e for e in details.get(model, ()) if e in CODEX_EFFORT_ORDER)
    if not levels:
        if valid_model_id('codex', model) and effort in verified_efforts(verified, model):
            return True, 'Previously accepted by a direct Codex execution; current account access is checked on execution.'
        return False, f'No verified Codex metadata or execution evidence for {model!r} with reasoning {effort!r}.'
    if effort not in levels:
        return False, f'{model} does not list reasoning {effort!r} (supported: {", ".join(levels)}).'
    return True, 'CLI catalog supports this model/effort pair; actual account access remains untested.'


class ModelCatalogUnavailable(ValueError):
    """There is no model whose Codex reasoning capabilities can be verified."""


def model_selection_error(provider, model, *, catalog=None, verified=None):
    if not valid_model_id(provider, model):
        return 'Enter an exact model ID.'
    if provider == 'codex':
        details = codex_catalog_details() if catalog is None else catalog
        if not details.get(model) and not verified_efforts(verified, model):
            return f'No verified reasoning metadata for {model!r}.'
    return None


def pick_model(provider, role, previous='', *, catalog=None, lang='en', options=None, verified=None, manual_check=None):
    """Only return verified Codex IDs (or locally valid exact Claude IDs)."""
    def t(en, fr): return fr if lang == 'fr' else en
    if provider == 'codex':
        catalog = codex_catalog_details() if catalog is None else catalog
        usable = {m: levels for m, levels in catalog.items() if levels and valid_model_id('codex', m) and m not in getattr(catalog, 'hidden', set())}
        if not usable and not any(catalog.values()) and manual_check is None:
            raise ModelCatalogUnavailable('No selectable Codex models with verified reasoning. Update the Codex CLI and retry setup.')
        options = model_choices(provider,role,catalog=usable) if options is None else options
        options = [(m,l) for m,l in options if m in usable]
        if not options:
            options = [(m,m) for m in sorted(usable)[:3]]
    elif options is None:
        options = model_choices(provider,role)
    problem = model_selection_error(provider,previous,catalog=catalog,verified=verified)
    current = None if problem else previous
    default = current or (options[0][0] if options else None)
    if previous and problem:
        print('    '+problem)
    recommended = options[0][0] if options else None
    if current and current not in [m for m,_ in options]:
        options = [*options, (current,current)]
    pick = menu.available()
    rows = []
    for i,(model,label) in enumerate(options,1):
        notes = [t('recommended','recommandé')] if model==recommended else []
        if model==current:
            notes.append(t('current','actuel'))
        if provider=='claude' and '-fable-' in model:
            notes.append(t('may use paid usage credits','peut consommer des crédits payants'))
        rows.append((model,label,', '.join(notes)))
        if not pick:
            print(f'      {i}. {label}'+(f' ({", ".join(notes)})' if notes else ''))
    manual = str(len(options)+1)
    numbers = {str(i): m for i,(m,_) in enumerate(options,1)}
    rows.append((manual,t('Custom model ID','Identifiant de modèle personnalisé'),t('type it yourself','à saisir')))
    if not pick:
        print(t(f'      {manual}. Custom model ID',f'      {manual}. Identifiant de modèle personnalisé'))
    newer = newer_model(provider,current,catalog=catalog) if current else None
    if newer:
        print('    '+t(f'{newer} is newer than your current {current}. Press Enter to keep {current}.',
                       f'{newer} est plus récent que votre modèle actuel, {current}. Appuyez sur Entrée pour garder {current}.'))
    # Escape keeps a model that still works. Without one there is nothing to go back to.
    keep = current or None
    suffix=t(f'[default: {default}]',f'[défaut : {default}]') if default else t('[required]','[requis]')
    question=t(f'    Choose model (1–{manual} or exact ID) {suffix}: ',f'    Choisissez le modèle (1–{manual} ou identifiant exact) {suffix} : ')
    while True:
        if pick:
            raw=menu.select(rows,default=default,escape=keep,indent=4)
        else:
            raw=input(ui.prompt_label(question, default='[défaut' if lang=='fr' else '[default')).strip()
        if raw==manual:
            if provider=='codex':
                print('    '+t('Available IDs: ','Identifiants disponibles : ')+', '.join(sorted(usable)))
            raw=input(ui.prompt_label(t('    Enter exact model ID [required]: ','    Saisissez l’identifiant exact [requis] : '))).strip()
            # A blank custom ID is not consent to the default.
            candidate=raw
        else:
            candidate=numbers.get(raw,raw) if raw else default
        if (provider == 'codex' and valid_model_id(provider, candidate) and
                not catalog.get(candidate) and manual_check is not None):
            # Manual model/effort pairs must be accepted before the model is saved.
            error = manual_check(candidate)
        else:
            error=model_selection_error(provider,candidate,catalog=catalog,verified=verified)
        if not error:
            return candidate
        print('    '+error+' '+t('Please choose again.','Veuillez réessayer.'))


def pick_effort(provider, role, model, previous='', *, catalog=None, levels=None, lang='en', candidate_only=False):
    if levels is None:
        levels=effort_choices(provider,model,catalog=catalog)
    if provider == 'codex':
        levels = tuple(e for e in levels if e in CODEX_EFFORT_ORDER)
    if not levels:
        raise ModelCatalogUnavailable(f'No verified reasoning levels for {model}.')
    target='low' if role=='builder' else 'medium'
    role_label = ('Développement' if role=='builder' else 'Pilotage technique') if lang=='fr' else (
        'Builder' if role=='builder' else 'Engineering Lead')
    heading = 'Niveau de raisonnement :' if lang=='fr' else 'Reasoning effort:'
    ui.section(f'{heading} {role_label} ({provider})', indent=4)
    default=previous if previous in levels else (target if target in levels else levels[0])
    if previous and previous not in levels:
        print(f'    Reasoning {previous!r} is not supported by {model}; choose a supported level.')
    if menu.available():
        return menu.select([(level,level.title(),('recommandé' if lang=='fr' else 'recommended') if level==target and not candidate_only else '')
                            for level in levels],default=default,escape=default,indent=4)
    for i,level in enumerate(levels,1):
        print(f'      {i}. {level.title()}'+((' (recommandé)' if lang=='fr' else ' (recommended)') if level==target and not candidate_only else ''))
    numbers={str(i):level for i,level in enumerate(levels,1)}
    question=(f'    Choisissez le raisonnement (1–{len(levels)} ou niveau exact) [défaut : {default}] : ' if lang=='fr' else
              f'    Choose reasoning (1–{len(levels)} or exact level) [default: {default}]: ')
    while True:
        raw=input(ui.prompt_label(question, default='[défaut' if lang=='fr' else '[default')).strip().lower()
        result=numbers.get(raw,raw) if raw else default
        if result in levels:
            return result
        print('    Niveau invalide ; réessayez.' if lang=='fr' else '    Invalid reasoning level; please choose again.')


def verified_efforts(verified, model):
    """Only the exact requested pairs previously accepted by Codex, not guessed levels."""
    values = verified.get(model, ()) if isinstance(verified, dict) else ()
    return tuple(e for e in CODEX_EFFORT_ORDER if isinstance(values, list) and e in values)


def direct_codex_check(model, effort):
    """One ephemeral read-only inference, only for a selected undocumented pair.

    A completed turn shows acceptance for that request, not future entitlement
    or independent proof of the server's internal reasoning implementation.
    """
    if not valid_model_id('codex', model) or effort not in CODEX_EFFORT_ORDER:
        return False, 'Invalid model or reasoning level.'
    if not shutil.which('codex'):
        return False, 'Codex CLI is not available for the direct check.'
    # TOML literal strings avoid embedded double quotes being stripped by
    # Windows PowerShell/.cmd native argument marshaling. Values are allowlisted.
    cmd = ['exec', '--json', '--ephemeral', '--skip-git-repo-check',
           '--ignore-user-config', '--sandbox', 'read-only', '-c', "approval_policy='never'",
           '--model', model, '-c', f"model_reasoning_effort='{effort}'",
           'Reply with only GASTON_MODEL_OK. Do not use tools or inspect files.']
    try:
        with tempfile.TemporaryDirectory(prefix='gaston-model-check-') as tmp:
            result = _run_codex_probe(cmd, cwd=tmp, timeout=_CODEX_DIRECT_TIMEOUT)
    except OSError:
        return False, 'Codex direct check could not create its temporary workspace.'
    reason = result.get('reason')
    if reason == 'timeout':
        return False, f'Codex direct check timed out after {_CODEX_DIRECT_TIMEOUT} seconds; model access is unverified. Retry or check Codex connectivity.'
    if reason == 'cli_unavailable':
        return False, 'Codex CLI is not available for the direct check.'
    if reason == 'cleanup_failed':
        return False, 'Codex direct check could not confirm process cleanup; model access is unverified.'
    if reason == 'output_limit':
        return False, 'Codex direct check output exceeded its verification limit; model access is unverified.'
    if reason or result.get('exit_code') is None:
        return False, 'Codex direct check could not launch or complete the CLI; model access is unverified.'
    events = []
    for line in result.get('stdout', '').splitlines():
        try:
            event = json.loads(line)
            if isinstance(event, dict): events.append(event)
        except ValueError:
            continue
    failures = [e for e in events if e.get('type') in ('error', 'turn.failed')]
    warnings = result.get('stderr', '').lower() + ' ' + ' '.join(str(e.get('message','')) for e in events if e.get('type') in ('warning','error')).lower()
    # Generic *metadata* fallback is normal for an unlisted model. Actual
    # model/effort replacement is not evidence for the requested pair.
    substitution = re.search(r'(?:fall(?:ing)? back to|switch(?:ing|ed) to) (?:the )?(?:default |fallback )?(?:model(?! metadata)|reasoning|gpt-)|using (?:the )?(?:default|fallback) (?:model(?! metadata)|reasoning)|(?:clamp(?:ed|ing)|downgrad(?:ed|ing)).{0,60}(?:effort|model)|(?:effort|model).{0,60}(?:clamp(?:ed|ing)|downgrad(?:ed|ing)|was adjusted)|reasoning effort.{0,80}(?:unsupported|not supported|adjusted)', warnings)
    if result.get('exit_code') != 0 or failures or substitution:
        detail = ' '.join(str(e.get('message') or e.get('error') or '') for e in failures)
        # Do not echo arbitrary CLI diagnostics (may contain account details).
        if re.search(r'reasoning|effort', detail+' '+warnings, re.I):
            return False, 'Codex rejected or could not verify the requested reasoning level.'
        return False, f'Codex did not complete the requested model/effort (CLI exit {result.get("exit_code")}; model, account, or CLI error).'
    completed = any(e.get('type') == 'turn.completed' for e in events)
    answer = any(e.get('type') == 'item.completed' and isinstance(e.get('item'), dict)
                 and e['item'].get('type') == 'agent_message'
                 and str(e['item'].get('text', '')).strip() == 'GASTON_MODEL_OK' for e in events)
    if not (completed and answer):
        return False, 'Codex did not return a completed verification turn.'
    return True, 'Codex completed a direct check of the requested model/effort.'


def pick_role_model(provider, role, previous='', *, catalog=None, config=None, lang='en'):
    """Select a model, validating an undocumented pair before returning it.

    Returns (model, already-selected effort or None). Standard catalog choices
    let the caller select reasoning immediately afterward. Evidence is not saved
    until the caller checkpoints its configuration.
    """
    config = config if config is not None else {}
    verified = config.get('codex_verified_pairs', {})
    manual_effort = None
    def check(candidate):
        nonlocal manual_effort
        if not shutil.which('codex'):
            return 'No verified reasoning metadata; Codex CLI unavailable for direct validation.'
        print('    No published reasoning metadata. Select a candidate level (unverified levels require one short Codex turn using model allowance).')
        old = config.get('reasoning', {}).get(provider+'_'+role, '')
        choice = pick_effort(provider, role, candidate, old, levels=CODEX_EFFORT_ORDER, lang=lang, candidate_only=True)
        if choice not in verified_efforts(verified, candidate):
            print(f'    Checking {candidate} / {choice} directly in Codex (up to {_CODEX_DIRECT_TIMEOUT}s)...', flush=True)
            ok, reason = direct_codex_check(candidate, choice)
            if not ok: return reason
            if not isinstance(config.get('codex_verified_pairs'), dict):
                config['codex_verified_pairs'] = {}
            pairs = config['codex_verified_pairs']
            pairs[candidate] = list(dict.fromkeys((*verified_efforts(pairs, candidate), choice)))
            print('    '+reason)
        else:
            print('    Reusing previously accepted model/effort.')
        manual_effort = choice
        return None
    selected = pick_model(provider, role, previous, catalog=catalog, lang=lang,
                          verified=verified, manual_check=check if provider=='codex' else None)
    return selected, manual_effort
