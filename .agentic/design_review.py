"""Decide which changes people see, and what a design review of them must contain.

A machine cannot tell whether a screen looks good. It can notice that screens
changed, ask for a judgement of their quality next to the defect check, and
report that judgement separately from test results.
"""
from __future__ import annotations

from pathlib import Path
import hashlib
import json
import random
import re
import time

import ui_quality

POLICY = 1
CHANGES = ('new_or_redesigned', 'small_change', 'no_visual_change')
# What a direction must settle before the first screen, and how it may be spelled.
DIRECTION = {'audience': ('audience',), 'references': ('references',), 'signature': ('signature',), 'typography': ('typography',),
             'colour': ('colour', 'color'), 'icons': ('icons',),
             'motion': ('motion',)}
QUALITY_TEXTS = ('comparison', 'icons', 'controls', 'imagery_and_charts', 'motion')
WEAKEST = 3
MARKUP = ('.css', '.scss', '.sass', '.less', '.styl', '.html', '.htm', '.vue', '.svelte', '.astro', '.xaml', '.axaml',
          '.storyboard', '.xib', '.cshtml', '.razor', '.erb', '.haml', '.twig', '.ejs', '.hbs', '.pug', '.jsp', '.blade.php')
_JSX = re.compile(r'</[A-Za-z]|/>|</>')
_REACT = re.compile(r'''(?:from|require\()\s*['"](?:react|react-native|preact)['"]''')
CODE = {'.jsx': _JSX, '.tsx': _JSX,
        '.dart': re.compile(r'package:flutter/(?:material|cupertino|widgets)\.dart'),
        '.kt': re.compile(r'androidx\.compose|android\.(?:widget|view)\.'),
        '.java': re.compile(r'android\.(?:widget|view)\.|javafx\.|javax\.swing'),
        '.swift': re.compile(r'import\s+(?:SwiftUI|UIKit|AppKit)')}
NOT_SCREENS = {'test', 'tests', '__tests__', 'spec', 'specs', 'e2e', 'testing', 'fixtures', '__mocks__', 'coverage',
               'reports', 'test-results', 'playwright-report', 'node_modules', 'vendor'}
_TEST_NAME = re.compile(r'(?:[._-](?:test|spec|stories)\.[a-z]+|_test\.dart|Test\.(?:kt|java|swift))$')
# Models return to the same page again and again, whatever the product is. A few
# points dealt by chance start each product somewhere else; they are not a style.
STARTING_POINTS = {
    'opening': (
        'The subject at real scale, so large that only part of it fits the view, with the headline in its quiet area.',
        'A close detail of a material filling most of the view, with one short line set at its edge.',
        'A tall picture on one side from top to bottom, and a wide calm field with very large type beside it.',
        'Two pictures of clearly unequal size that touch or overlap, with the headline crossing from one to the other.',
        'One object cut free from its background, large on a field of one strong colour.',
        'The name or promise set across the full width, with the picture showing through, behind or between its letters.',
        'A picture that opens from a small window to its full frame while the headline settles beside it.',
        'The same subject at three moments, side by side across the full width, under one large line.',
        'A bright scene with much sky, wall or water, where small precise text is placed like a label on a map.'),
    'story': (
        'Sideways: a strip of large pictures and short texts that moves across as the page moves down.',
        'One large picture that changes in place while short captions replace each other.',
        'A large picture with its parts explained where they are, not in a list beside it.',
        'Contrasting scales: one full-width moment, then a dense group, then a single large fact.',
        'A spread like a well-made magazine, with columns of unequal width and pictures across the gap.',
        'One continuous line or object that runs through all sections and changes on the way.',
        'Layers that lift off one after another to show what is underneath.'),
    'type': (
        'A wide typeface with presence for the headline, and a quiet text face for the rest.',
        'A sturdy slab or old-style face with character, large and tightly set.',
        'A soft, slightly rounded face at a very large size with short lines.',
        'A lively book serif at a large size, with its italic for one role only.',
        'A light or regular weight set very large, where size and space make the order instead of boldness.',
        'A geometric face with large figures as the main ornament.',
        'A humanist sans with drawn, uneven strokes that feels made by hand.'),
    'light': (
        'Bright daylight: light ground, with strong colour coming from the subject itself.',
        'One strong colour across most of the page, with text in its darkest or lightest shade.',
        'The colour of one real material of the product, sampled from it, and its natural neighbours.',
        'Colours change from section to section following the time or the process.',
        'Dark and rich, lit like a stage, with the light falling only on the subject.'),
    'action': (
        'The request is one sentence with gaps to fill in.',
        'The action starts inside the content, at the item it concerns, and opens there.',
        'A single step first, such as a date or a choice, and the rest after it.',
        'A slim bar that keeps the current choice and price while the visitor reads.',
        'A full view of its own, set as carefully as the opening, with a picture.')}
_SCREEN_WORDS = re.compile(r'\b(?:screens?|dashboards?|web ?sites?|landing|front-?end|ui|ux|user interfaces?|redesign|'
                           r'(?:web|mobile|desktop|android|ios|flutter|react native) apps?|(?:home|web) ?pages?)\b', re.I)


def is_screen(root, name) -> bool:
    path = Path(name)
    if path.is_absolute() or '..' in path.parts or NOT_SCREENS.intersection(path.parts[:-1]) or _TEST_NAME.search(path.name):
        return False
    try:
        target = ui_quality._safe(Path(root).resolve(), name)
        if not target.is_file():
            return False
        lower = path.name.lower()
        if lower.endswith(MARKUP) or (path.suffix == '.xml' and any(p.startswith('layout') for p in path.parts[:-1]) and 'res' in path.parts):
            return True
        pattern = CODE.get(path.suffix)
        if pattern is None and path.suffix not in ('.js', '.ts', '.mjs'):
            return False
        with target.open('rb') as stream:
            text = stream.read(512*1024).decode('utf-8', 'replace')
        return bool(pattern.search(text)) if pattern else bool(_REACT.search(text) and _JSX.search(text))
    except (OSError, ValueError):
        return False


def _record(folder, name):
    return ui_quality._read(Path(folder)/name)


def screens(root, folder) -> list[str]:
    """Changed files of this task that draw something, unless the policy came later."""
    folder = Path(folder)
    task = _record(folder, 'task.json')
    if task.get('design_review_policy') != POLICY:
        return []
    changed = _record(folder, 'build.json').get('changed_files', [])
    changed = {name for name in changed if isinstance(name, str)} if isinstance(changed, list) else set()
    visible, unchanged = set(), set()
    for source in task.get('source_tasks', []) or []:
        if isinstance(source, str) and re.fullmatch(r'[a-z0-9-]{8,120}', source):
            files = _record(folder.parent/source, 'build.json').get('changed_files', [])
            quiet = _record(folder.parent/source, 'ui-review.json').get('status') == 'no_visual_change'
            (unchanged if quiet else visible).update(name for name in files if isinstance(name, str))
    # Another part of the same plan may have changed what the file shows.
    return sorted(name for name in changed-(unchanged-visible) if is_screen(root, name))


def _designs(root):
    from project_layout import project_state
    root = Path(root).resolve()
    try:
        return ui_quality._read(ui_quality._safe(root, project_state(root).relative_to(root).as_posix()+'/local/ui-design.json'))
    except (OSError, ValueError):
        return {}


def missing_direction(decisions) -> list[str]:
    decisions = decisions if isinstance(decisions, dict) else {}
    return [topic for topic, names in DIRECTION.items() if not any(name in decisions for name in names)]


def _directions(root, names) -> dict[str, str | None]:
    """The recorded project whose direction governs each screen, nearest first."""
    data = _designs(root)
    result = {}
    for name in names:
        owners = [key for key, value in data.items() if Path(name).is_relative_to(Path(key)) and not missing_direction(value)]
        result[name] = max(owners, key=lambda key: len(Path(key).parts)) if owners else None
    return result


def starting_points(root, project) -> dict | None:
    """Deal a product its own starting points once, until its direction is settled."""
    from project_layout import project_state
    key = Path(project).as_posix()
    if not missing_direction(_designs(root).get(key)):
        return None
    root = Path(root).resolve()
    path = ui_quality._safe(root, project_state(root).relative_to(root).as_posix()+'/local/ui-design-start.json')
    dealt = ui_quality._read(path)
    if not isinstance(dealt.get(key), dict):
        dealt[key] = {topic: random.choice(choices) for topic, choices in STARTING_POINTS.items()}
        ui_quality._write(path, (json.dumps(dealt, indent=2)+'\n').encode())
    return dealt[key]


def _judged_against(root, names) -> dict[str, str]:
    """Identify the exact decisions behind a judgement, so that a later change is noticed."""
    data = _designs(root)
    return {name: hashlib.sha256(json.dumps([key, data[key]], sort_keys=True).encode()).hexdigest() if key is not None else ''
            for name, key in _directions(root, names).items()}


def _named(names, limit=6):
    return ', '.join(names[:limit])+(f' and {len(names)-limit} more' if len(names) > limit else '')


def is_current(root, prior, revision):
    if prior.get('revision_fingerprint') != revision or not revision:
        return False
    if prior.get('status') == 'no_visual_change':
        return True
    if prior.get('status') not in ('reviewed', 'evidence_gaps'):
        return False
    # Good enough for the old direction says nothing about a new one.
    judged = prior.get('judged_against', {})
    if judged != _judged_against(root, judged):
        return False
    return all(ui_quality.review_is_current(root, {**prior, 'status': 'reviewed', 'surfaces': [surface]}, revision)
               for surface in prior.get('surfaces', []) if surface.get('evidence_hashes'))


def open_work(root, folder, review, revision) -> list[str]:
    """What is still needed before the visible part of this task can be accepted."""
    names = screens(root, folder)
    if not names:
        return []
    if review is None:
        if is_current(root, _record(folder, 'ui-review.json'), revision):
            return []
        return ['ui_review: this task changes what people see ('+_named(names)+'). Look at the running screens and give '
                'change, surfaces, findings and, for new_or_redesigned, quality. Use change=no_visual_change with a reason '
                'if nothing looks different']
    if not isinstance(review, dict):
        return ['ui_review must be an object']
    change = review.get('change')
    if change not in CHANGES:
        return ['ui_review.change must be one of: '+', '.join(CHANGES)]
    if change != 'new_or_redesigned':
        return []
    problems = []
    without = [name for name, key in _directions(root, names).items() if key is None]
    if without:
        problems.append('record_ui_design has no complete design direction for '+_named(without)+'. It needs decisions named: '
                        +', '.join(DIRECTION)+'. Judge the screens against it')
    surfaces = review.get('surfaces')
    seen = isinstance(surfaces, list) and any(isinstance(s, dict) and s.get('evidence') for s in surfaces)
    if seen:
        try:
            quality(review.get('quality'))
        except ValueError as exc:
            problems.append('ui_review.quality: '+str(exc))
    return problems


def quality(value) -> dict:
    """Validate the judgement of how good the screens are, apart from defects."""
    if not isinstance(value, dict):
        raise ValueError('say how good the screens are: verdict, '+', '.join(QUALITY_TEXTS)+f' and the {WEAKEST} weakest points')
    if value.get('verdict') not in ('meets_direction', 'below_direction'):
        raise ValueError('verdict must be meets_direction or below_direction')
    empty = [key for key in QUALITY_TEXTS if not isinstance(value.get(key), str) or not value[key].strip()]
    if empty:
        raise ValueError('describe what you saw for: '+', '.join(empty))
    weakest = value.get('weakest')
    if not isinstance(weakest, list) or len(weakest) < WEAKEST:
        raise ValueError(f'name at least the {WEAKEST} weakest points, also when the result is good')
    for item in weakest:
        if (not isinstance(item, dict) or item.get('decision') not in ('send_back', 'keep')
                or not all(isinstance(item.get(key), str) and item[key].strip() for key in ('point', 'reason'))):
            raise ValueError('each weakest point needs point, decision (send_back or keep) and reason')
    if value['verdict'] == 'below_direction' and all(item['decision'] == 'keep' for item in weakest):
        raise ValueError('screens below the direction need at least one point to send back')
    return {key: value[key] for key in ('verdict', *QUALITY_TEXTS, 'weakest')}


def record(root, folder, review, revision):
    """Store the review for this revision. Returns None when none was given."""
    if review is None:
        return None
    if isinstance(review, dict) and review.get('change') == 'no_visual_change':
        reason = review.get('reason')
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError('ui_review.reason: say why nothing looks different')
        if not isinstance(revision, str) or not revision:
            raise ValueError('UI review requires a current implementation revision')
        if review.get('findings'):
            raise ValueError('A change with visual findings is not no_visual_change')
        result = {'revision_fingerprint': revision, 'reviewed_at': time.time(), 'change': 'no_visual_change',
                  'reason': reason.strip(), 'surfaces': [], 'findings': [], 'status': 'no_visual_change'}
    else:
        # Validate first: review_record writes, and a refused review must not replace a good one.
        judged = quality(review['quality']) if isinstance(review, dict) and review.get('quality') is not None else None
        result = ui_quality.review_record(root, folder, review, revision)
        result['change'] = review.get('change')
        if judged:
            result['quality'] = judged
            result['judged_against'] = _judged_against(root, screens(root, folder))
            if any(item['decision'] == 'send_back' for item in judged['weakest']):
                result['status'] = 'changes_required'
    ui_quality._write(Path(folder)/'ui-review.json', (json.dumps(result, indent=2)+'\n').encode())
    return result


def verdict(root, folder) -> dict | None:
    """The design result on its own, so that passing tests cannot stand in for it."""
    review = _record(folder, 'ui-review.json')
    names = screens(root, folder)
    if not review:
        return {'status': 'not_judged', 'text': 'not judged yet'} if names else None
    status = review.get('status')
    if status == 'no_visual_change':
        return {'status': status, 'text': 'nothing looks different. '+str(review.get('reason', ''))}
    if status == 'changes_required':
        return {'status': status, 'text': 'not good enough yet, corrections are open'}
    surfaces = [s for s in review.get('surfaces', []) if isinstance(s, dict)]
    gaps = [f"{s.get('surface')}: {s.get('evidence_gap')}" for s in surfaces if not s.get('evidence_hashes') or s.get('evidence_gap')]
    judged = review.get('quality')
    if isinstance(judged, dict):
        text = 'the Lead judged the real screens against the design direction and found them good enough'
        kept = [item['point'] for item in judged['weakest'] if item['decision'] == 'keep']
        if kept:
            text += '. Weakest points: '+'; '.join(kept)
    elif len(gaps) == len(surfaces):
        return {'status': 'not_judged', 'text': 'not judged, nobody saw the real screens. '+'; '.join(gaps)}
    else:
        text = 'small change, checked on the real screens'
    if gaps:
        text += '. Not seen: '+'; '.join(gaps)
    pictures = list(dict.fromkeys(str(Path(root)/name) for surface in surfaces for name in surface.get('evidence_hashes', {})))
    return {'status': 'judged_with_gaps' if gaps else 'judged', 'text': text,
            **({'show_the_developer': pictures[:6]} if pictures else {})}


def summary_lines(root, folder, stage) -> list[str]:
    result = verdict(root, folder)
    if not result or (result['status'] == 'not_judged' and stage in ('planning', 'implementing', 'queued for builder', 'lead implementing')):
        return []
    return ['**Design:** '+result['text']]


def first_look(root, folder, review) -> dict | None:
    """The first judged screens of a product, once, for the developer to see while work goes on."""
    if not review or review.get('change') != 'new_or_redesigned' or review.get('status') not in ('reviewed', 'evidence_gaps'):
        return None
    from project_layout import project_state
    root = Path(root).resolve()
    owners = sorted({key for key in _directions(root, screens(root, folder)).values() if key is not None})
    path = ui_quality._safe(root, project_state(root).relative_to(root).as_posix()+'/local/ui-design-shown.json')
    shown = ui_quality._read(path)
    new = [key for key in owners if key not in shown]
    pictures = list(dict.fromkeys(str(root/name) for surface in review['surfaces'] for name in surface.get('evidence_hashes', {})))
    if not new or not pictures:
        return None
    ui_quality._write(path, (json.dumps({**shown, **{key: time.time() for key in new}}, indent=2)+'\n').encode())
    return {'projects': new, 'screenshots': pictures[:6],
            'next_step': 'Tell the developer now, in two or three sentences, what the design direction is and where these screenshots are. '
                         'Do not wait for an answer: continue with the plan. If they ask for a change, update record_ui_design and '
                         'correct what is already built.'}


def plan_note(root, texts, paths=()) -> str | None:
    """A reminder while it is still cheap. Words are a hint, so this never blocks."""
    if not any(isinstance(text, str) and _SCREEN_WORDS.search(text) for text in texts):
        return None
    data = _designs(root)
    paths = [path for path in paths if isinstance(path, str)]
    if any(not missing_direction(value) and (not paths or any(
            Path(path).is_relative_to(Path(key)) or Path(key).is_relative_to(Path(path)) for path in paths)) for key, value in data.items()):
        return None
    begun = [(key, missing_direction(value)) for key, value in data.items() if value and any(
        Path(path).is_relative_to(Path(key)) or Path(key).is_relative_to(Path(path)) for path in paths)]
    if begun:
        key, topics = begun[0]
        return ('The recorded design of '+key+' does not say anything about '+', '.join(topics)+'. If this work changes screens, add '
                'what the product already has or should get with record_ui_design. Ignore this if nothing visible changes.')
    return ('This work seems to include screens, and no design direction is recorded for them. Before the Builder starts, record one '
            'with record_ui_design (decisions: '+', '.join(DIRECTION)+'; add depth, imagery and charts where they matter), '
            'and make the first visible slice one key screen. Call record_ui_design without decisions first: it deals starting points. '
            'Existing products: record the design they already have. '
            'Ignore this if nothing visible changes.')
