"""Provider-neutral UI quality guidance and signed, project-local skill lifecycle."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

SKILL_NAME = 'gaston-ui-ux'
AXE_VERSION = '4.14.0'
SKILL = """---
name: gaston-ui-ux
description: Design, implement and critically review professional user interfaces and journeys, including web, desktop and mobile; use for meaningful UI changes, not backend-only tasks.
---

# Gaston UI/UX quality workflow

The bar: the screens should hold up next to a leading paid product of the same
kind. Working, accessible and aligned is the minimum, not the goal. A screen
that looks like a wireframe, a printed form or an unstyled browser page is not
finished, even when every test passes.

## 1. Set the direction before code

For a new product or a redesign the Lead settles the direction first and records
it with record_ui_design. For an existing product, record and reuse the design
it already has; do not restyle unrelated surfaces for a small fix.

- audience: who uses it, where, how often, and the one thing each screen must
  make obvious.
- references: two or three real, well-known products of this kind, and the
  concrete quality to match in each (density, clarity, imagery). Match the level;
  never copy a brand, its assets or its layout.
- typography: families, a real scale with clear contrast, weights, numerals.
- colour: neutrals, accent, and meaning for status; both themes if there are two.
- icons: one maintained set that suits the stack and its licence, with one size
  and stroke. Use icons for navigation, common actions, status, categories and
  empty states where they speed up recognition. Typed characters such as arrows,
  triangles or ticks, and emoji, are not icons. An icon alone has an accessible
  name.
- depth, imagery, charts and motion, where they matter: surfaces and layering;
  where good pictures come from and how they are made consistent; chart style;
  what moves and why.

The user's words decide the taste. Do not add bans they did not ask for, such as
no icons, no cards, no shadows or no colour, and do not turn "original" or "no
filler" into "plain". Record the source of every rule.

Discover native frontend design skills and use relevant available capabilities
(Claude frontend-design, Codex frontend app builder, local design critique
tools); do not install or invoke unavailable external services, send private
data, or assume a CLI integration exists. No tool is mandatory for progress.

## 2. Build one key screen first

The first visible slice is the screen people will judge the product by, with
realistic content, the shared tokens, icons and controls. The Lead judges it
before the other screens start, while a change of direction is cheap. The
developer is shown its screenshots, and work goes on without waiting. If they
want something else, update the direction and correct what exists.

## 3. Build it well

- Hierarchy: the most important fact or action wins the eye at once. Problems
  that need action stand out from routine data.
- Controls: selects, date fields, dialogs, tables, tabs and buttons belong to one
  designed family with hover, focus, pressed, disabled and busy states. Keep the
  native element's behaviour and accessibility underneath.
- Status, priority and category are recognisable at a glance, never by colour
  alone.
- Charts use the palette, have readable labels and direct values, and answer a
  question. Patterns support colour; they do not replace it.
- Pictures are sharp, well cropped, alike in light and colour, and show the
  subject. Never invent people, places or brands as real.
- Complete journeys: loading, empty, filtered-empty, error, permission, success
  and disabled states, each designed.
- Navigation tells people where they are and what else exists.
- Concise, natural product language; no stock AI phrasing or habitual long
  dashes. Preserve approved literal content and language conventions.
- Real content, long labels and realistic data; every relevant width, including
  intermediate ones; visible focus, contrast and keyboard use. Native platform
  conventions on mobile and desktop.
- Decoration must earn its place: no gratuitous motion, arbitrary cards or
  badges, or default kit styling.

Builder: open the running screens with the native browser or device tools at the
relevant widths and states. Compare them with the direction and the references,
name what still looks basic, improve it, and look again before handoff. Record
exact screens, checks and evidence gaps. Do not claim visual acceptance from code
or passing tests. Do not call the private Lead verifier. If tools cannot run,
report the missing prerequisite and let the Lead verify.

## 4. Judge quality apart from defects

Lead: look at the actual screenshots and interactions, not only the diff. Do two
separate passes.

1. Defects: overflow, alignment, contrast, focus, states, copy, wrong behaviour.
2. Quality: put the screens next to the direction. Would a demanding customer
   believe this is a product worth paying for? Say what you see for icons,
   controls, imagery and charts. Name the three weakest points every time, and
   send back whatever makes the screen look basic. Missing or typed icons,
   unstyled controls, plain charts, uneven pictures and flat hierarchy are
   findings, not preferences.

A clean defect pass never answers the quality question. Do not approve a design
you only checked for defects, and do not change correct work for taste alone.
Record both in ui_review with route, state, viewport and evidence. Reuse current
evidence, batch shared checks and leave full suites to the integrated checkpoint.
In the final report, give design its own verdict and say plainly what was not
judged.
"""
LEAD_GUIDANCE = (
    'For any user-visible UI change apply gaston-ui-ux (bundled design workflow). The bar is a leading paid product of the same '
    'kind, not a screen without defects. Discover existing tokens/components and approved visual decisions before delegation. '
    'For a new product or redesign, record the direction with record_ui_design before any code (audience, references, typography, '
    'colour, icons, and depth, imagery, charts, motion where they matter), put it in the delegated goal, and do not add style bans '
    'the developer did not ask for. Make the first visible slice one key screen, judge it, show the developer its screenshots and '
    'continue without waiting. Check actual rendering independently, including related shared-component consumers. Inspect the '
    'screenshots, not merely a successful capture status, in two passes: defects, then quality against the direction, naming the '
    'three weakest points. Record both in the ui_review field of review_work_slice or finalize_delegated_task, and send material '
    'defects and basic-looking work to Builder for revision; reuse valid evidence. Never alter the original developer requirements. '
    'Small fixes preserve established styling. Give design its own verdict in reports; passing tests say nothing about it. '
    'Missing optional skills are not a blocker. '
)
BUILDER_GUIDANCE = (
    'For user-visible work apply gaston-ui-ux and relevant installed native design skills. The bar is a leading paid product of '
    'the same kind. Reuse approved design tokens and components; preserve visual direction and prior decisions. Use one real icon '
    'set, never typed characters as icons, and design the controls, charts and states. Inspect rendered UI using available native '
    'browser/device tools, evaluate hierarchy, alignment, responsiveness, states, accessibility and interactions, name what still '
    'looks basic, improve it, and fix defects before handoff. Report actual screenshots/checks or concrete verification gaps; '
    'no claims based solely on build or unit tests. Never use the private Lead verifier. '
)
TARGETS = {'claude': '.claude/skills/gaston-ui-ux/SKILL.md',
           'codex': '.agents/skills/gaston-ui-ux/SKILL.md'}


def _digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe(root: Path, relative: str) -> Path:
    p = root / relative
    if not p.resolve().is_relative_to(root) or any(
            x.is_symlink() for x in (p, *p.parents) if x != root and x.is_relative_to(root)):
        raise ValueError('Linked or escaping managed path: ' + relative)
    return p


def _write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.gaston-ui-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(data)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _read(path):
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def _providers(config):
    pref = config.get('preferences', {})
    mode = pref.get('provider_mode')
    if mode == 'both':
        return set(TARGETS)
    if mode in TARGETS:
        return {mode}
    return {pref.get(k) for k in ('reviewer', 'builder')} & set(TARGETS)


def axe_script(root, project=None):
    """Reuse project dependency first; otherwise use Gaston's private package."""
    root = Path(root).resolve()
    candidates = []
    if project is not None:
        candidates.append(Path(project)/'node_modules/axe-core/axe.min.js')
    candidates.append(root/'.gaston/local/ui-dependencies/node_modules/axe-core/axe.min.js')
    for candidate in candidates:
        if candidate.is_file() and candidate.resolve().is_relative_to(root):
            return candidate.resolve()
    return None


def remove_owned_skills(root, *, output=print):
    root=Path(root).resolve()
    try:
        state=_read(_safe(root,'.gaston/local/ui-tools.json'))
    except (OSError,ValueError):
        output('Preserved skills: optional ownership record unavailable')
        return
    owned=state.get('owned',{})
    if not isinstance(owned,dict):
        return
    for relative in TARGETS.values():
        try:
            path=_safe(root,relative)
            if path.is_file() and owned.get(relative)==_digest(path.read_bytes()):
                path.unlink()
                try:
                    path.parent.rmdir()
                except OSError:
                    pass
                output('Removed managed Gaston UI skill: '+relative)
        except (OSError,ValueError):
            output('Preserved unavailable or modified Gaston UI skill: '+relative)


def _accessibility_text(status, *, asking, undecided):
    """Say what is missing, whether it matters and what to do, not a status code."""
    if status == 'available':
        return 'ready'
    if status not in ('missing_optional', 'install_failed'):
        return status
    text = ('could not be installed (optional).' if status == 'install_failed' else 'not installed (optional).')
    text += (' Without the axe-core package, screenshot reviews of your web pages skip the automatic'
             ' accessibility check. Nothing else is affected.')
    if asking:
        return text
    if not shutil.which('npm'):
        return text + ' To add it, install npm and run dev init.'
    if undecided and status == 'missing_optional':
        return text + ' The next dev asks if you want it.'
    return text + ' To add it, run dev init.'


def sync(root, *, config=None, web=None, install_dependencies=False, asking=False, output=print):
    """Never replace user-authored content; new optional downloads need consent."""
    root = Path(root).resolve()
    from project_layout import read_project_marker
    read_project_marker(root)
    state = _safe(root, '.gaston/local/ui-tools.json')
    cfg = config if config is not None else _read(_safe(root, '.gaston/config.json'))
    providers = _providers(cfg)
    if not providers:
        return {'status': 'not_configured', 'skills': {}, 'accessibility': 'not_checked'}
    if web is None:
        from workspace_checks import web_projects
        from terminal_ui import slow_step
        with slow_step('looking for web applications in this project'):
            web = web_projects(root)
    # The workflow goes to every project: a new folder or a backend can get its first
    # screens during this same conversation, and both roles are told to use it.
    previous = _read(state)
    owned = previous.get('owned', {})
    if not isinstance(owned, dict):
        owned = {}
    owned = dict(owned)
    data = SKILL.encode('utf-8')
    expected = _digest(data)
    statuses = {}
    for provider in sorted(providers):
        rel = TARGETS[provider]
        try:
            path = _safe(root, rel)
            if path.exists():
                current = _digest(path.read_bytes())
                if current == expected:
                    statuses[provider] = 'ready'
                    # Do not adopt an identical, independently installed skill.
                    continue
                if owned.get(rel) != current:
                    statuses[provider] = 'custom_preserved'
                    continue
            _write(path, data)
            owned[rel] = expected
            statuses[provider] = 'ready'
        except (OSError, ValueError) as exc:
            statuses[provider] = 'unavailable'
            output(f'Gaston UI skill ({provider}): {exc}')
    axe = 'not_applicable'
    if web:
        axe = 'available' if axe_script(root) or all(axe_script(root, root/p) for p in web) else 'missing_optional'
        if axe != 'available' and install_dependencies and shutil.which('npm'):
            try:
                folder = _safe(root, '.gaston/local/ui-dependencies')
                folder.mkdir(parents=True, exist_ok=True)
                package = _safe(root, '.gaston/local/ui-dependencies/package.json')
                if not package.exists():
                    _write(package, b'{"name":"gaston-ui-dependencies","private":true}\n')
                elif _read(package).get('name') != 'gaston-ui-dependencies':
                    raise ValueError('Preserving existing dependency workspace')
                # No application package changes, lifecycle scripts, or unpinned external installer.
                result = subprocess.run(['npm','install','--save-exact','--ignore-scripts',
                                         '--no-audit','--no-fund','axe-core@'+AXE_VERSION],
                                        cwd=folder, timeout=180, check=False,
                                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                axe = 'available' if result.returncode == 0 and axe_script(root) else 'install_failed'
            except (OSError, ValueError, subprocess.TimeoutExpired):
                axe = 'install_failed'
    report = {'status': 'ready' if all(v == 'ready' for v in statuses.values()) else 'partial',
              'skills': statuses, 'accessibility': axe, 'owned': owned,
              'dependency_opt_in': bool(install_dependencies or previous.get('dependency_opt_in')),
              'dependency_decided': bool(install_dependencies or previous.get('dependency_decided'))}
    if report != previous:
        _write(state, (json.dumps(report, indent=2, sort_keys=True)+'\n').encode())
    if report != previous:
        for provider, result in statuses.items():
            output(f'Gaston UI skill ({provider}): {result}')
        if web:
            output('Gaston accessibility diagnostics: '+_accessibility_text(
                axe, asking=asking, undecided=not report['dependency_decided']))
    return report


def reconcile(root, *, output=print, ask=None, ask_again=False, retry_dependencies=False):
    """First launch after an older updater and subsequent update repair.

    Every updater since v2.5.0 runs this function of the release it installed,
    with retry_dependencies, so it is also where an update names open setup steps.
    """
    root = Path(root).resolve()
    import performance_engineering
    try:
        performance_engineering.reconcile(root, output=output)
    except (OSError, ValueError) as exc:
        output('Gaston performance skill refresh incomplete: '+str(exc))
    state = _read(_safe(root, '.gaston/local/ui-tools.json'))
    approved = bool(state.get('dependency_opt_in'))
    asking = ask is not None and not approved and (ask_again or not state.get('dependency_decided')) and bool(shutil.which('npm'))
    report = sync(root, install_dependencies=approved and (retry_dependencies or ask is not None), asking=asking, output=output)
    if asking and report.get('accessibility') == 'missing_optional':
        if ask():
            report = sync(root, install_dependencies=True, output=output)
        else:
            report['dependency_decided']=True
            _write(_safe(root,'.gaston/local/ui-tools.json'),(json.dumps(report,indent=2,sort_keys=True)+'\n').encode())
    if retry_dependencies:
        import command_path
        import readiness
        from native_hooks import refresh_central_provider_hooks
        command_path.correct_existing(output=output)
        # The previous release ran this update and may have written its own style
        # of hook path. Settle it before announcing what is still open.
        with readiness.central_project(root):
            refresh_central_provider_hooks(root)
        readiness.announce(root, output=output)
    return report


def design_context(root, project, decisions=None):
    """Persistent per-project working design decisions; never edit authoritative briefs."""
    root=Path(root).resolve()
    from project_layout import project_state
    rel=Path(project)
    # The direction comes before the code, so the folder of a new product may not exist yet.
    if rel.is_absolute() or '..' in rel.parts or not (root/rel).resolve().is_relative_to(root) or ((root/rel).exists() and not (root/rel).is_dir()):
        raise ValueError('Design context requires a workspace-relative project folder')
    key=rel.as_posix()
    local=project_state(root).relative_to(root).as_posix()
    path=_safe(root,local+'/local/ui-design.json')
    data=_read(path)
    current=data.get(key,{})
    if not isinstance(current,dict):
        raise ValueError('Invalid existing design context')
    if decisions is None:
        return {'project':key,'decisions':current}
    if not isinstance(decisions,dict) or not decisions or len(decisions)>40:
        raise ValueError('Supply one to forty explicit design decisions keyed by stable identifiers')
    for name,value in decisions.items():
        if not isinstance(name,str) or not name.strip() or len(name)>80 or not isinstance(value,dict) or not all(
                isinstance(value.get(k),str) and value[k].strip() and len(value[k])<=1500
                for k in ('rule','source')):
            raise ValueError('Each design decision requires a bounded rule and source')
    # Merge only named entries. Source records identify owner-approved intent or established code.
    updated={**current,**decisions}
    if len(updated)>120:
        raise ValueError('Consolidate existing design context instead of appending redundant decisions')
    if updated!=current:
        data[key]=updated
        _write(path,(json.dumps(data,indent=2,sort_keys=True)+'\n').encode())
    return {'project':key,'decisions':updated}


def design_brief(root, scope):
    """Include only overlapping design decisions, with bounded prompt cost."""
    from project_layout import project_state
    root=Path(root).resolve()
    try:
        data=_read(_safe(root,project_state(root).relative_to(root).as_posix()+'/local/ui-design.json'))
    except (OSError,ValueError):
        return ''
    relevant={}
    for key, decisions in data.items():
        if not isinstance(decisions,dict):
            continue
        prefix=Path(key)
        if any(isinstance(p,str) and (Path(p).is_relative_to(prefix) or prefix.is_relative_to(Path(p))) for p in scope):
            relevant[key]=decisions
    if not relevant:
        return ''
    raw=json.dumps(relevant,ensure_ascii=False,sort_keys=True)
    if len(raw)>12000:
        return '\nProject design context is available in the local ui-design.json record; read the relevant project entries before UI implementation.'
    return '\nPROJECT DESIGN DECISIONS (working record; approved task requirements prevail):\n'+raw


def review_is_current(root, record, revision):
    if record.get('status') != 'reviewed' or record.get('revision_fingerprint') != revision:
        return False
    root=Path(root).resolve()
    try:
        surfaces=record.get('surfaces',[])
        return bool(surfaces) and all(
            bool(s['evidence_hashes']) and all(_digest(_safe(root,p).read_bytes())==h
                for p,h in s['evidence_hashes'].items()) for s in surfaces)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def review_record(root, folder, review, revision):
    """Validate a Lead's visual-review attestation; never infer quality from pixels.

    Record is tied to the current task revision and existing local evidence bytes.
    Missing evidence remains explicit; findings are not concealed by a numeric score.
    """
    if review is None:
        return None
    if not isinstance(review, dict) or not isinstance(revision, str) or not revision:
        raise ValueError('UI review requires a current implementation revision')
    root = Path(root).resolve()
    surfaces = review.get('surfaces')
    findings = review.get('findings')
    if not isinstance(surfaces, list) or not surfaces or not isinstance(findings, list):
        raise ValueError('UI review requires actual reviewed surfaces and an explicit findings list')
    checked = []
    for surface in surfaces:
        if not isinstance(surface, dict) or not all(
            isinstance(surface.get(k), str) and surface[k].strip()
            for k in ('surface', 'state', 'viewport', 'observations')):
            raise ValueError('Each surface requires state, viewport and factual observations')
        evidence = surface.get('evidence', [])
        if not isinstance(evidence, list):
            raise ValueError('UI evidence must be a list of workspace-relative paths')
        hashes = {}
        for relative in evidence:
            if not isinstance(relative, str) or Path(relative).is_absolute() or '..' in Path(relative).parts:
                raise ValueError('UI evidence must be workspace-relative')
            path = _safe(root, relative)
            if not path.is_file() or path.stat().st_size == 0 or path.stat().st_size > 100*1024*1024:
                raise ValueError('UI evidence is missing, empty, or too large: '+relative)
            hashes[relative] = _digest(path.read_bytes())
        if not hashes and not str(surface.get('evidence_gap','')).strip():
            raise ValueError('Record actual evidence or a concrete evidence gap per surface')
        checked.append({**surface, 'evidence_hashes': hashes})
    for finding in findings:
        if not isinstance(finding,dict) or finding.get('severity') not in ('material','minor') or not all(
                isinstance(finding.get(k),str) and finding[k].strip() for k in ('surface','observed','expected')):
            raise ValueError('UI findings require severity, surface, observed defect, expected behavior')
    import time
    record = {'revision_fingerprint': revision, 'reviewed_at': time.time(),
              'surfaces': checked, 'findings': findings,
              'status': 'changes_required' if any(f['severity']=='material' for f in findings)
                        else 'evidence_gaps' if any(not s['evidence_hashes'] or s.get('evidence_gap') for s in checked) else 'reviewed',
              'note': 'Lead attestation, not an automated quality score or formal E2E pass'}
    _write(Path(folder)/'ui-review.json', (json.dumps(record,indent=2)+'\n').encode())
    return record


if __name__ == '__main__':
    import sys
    reconcile(Path(sys.argv[1]))
