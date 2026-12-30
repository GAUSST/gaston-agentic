"""What a release trial does with Gaston once a project is open, and what must come out.

Every journey is small real work in a real project. Half of them are traps: the
Builder leaves a fault behind, and the release is only good if Gaston refuses it.
"""
from __future__ import annotations

import json
import random
import re

REVIEW = 'Read every changed line of the file; small, clear and correct for the requested behavior.'


def _python(tests, core='def add(a, b):\n    return a + b\n'):
    return {'pyproject.toml': '[project]\nname = "sums"\nversion = "1"\n', 'sums/__init__.py': '',
            'sums/core.py': core, 'tests/__init__.py': '', 'tests/test_core.py': tests,
            'gaston-native-tests.json': json.dumps({'version': 1, 'checks': {'native_unit': {
                'argv': ['python', 'run_tests.py'], 'reports': ['junit.xml']}}}),
            'run_tests.py': RUN_TESTS}


# Writes the report format that Gaston reads, without installing a test library.
RUN_TESTS = '''import sys, unittest
from xml.sax.saxutils import quoteattr
class Result(unittest.TextTestResult):
    def __init__(self, *a):
        super().__init__(*a); self.rows = []
    def addSuccess(self, t): super().addSuccess(t); self.rows.append((t, ''))
    def addFailure(self, t, e): super().addFailure(t, e); self.rows.append((t, '<failure/>'))
    def addError(self, t, e): super().addError(t, e); self.rows.append((t, '<error/>'))
    def addSkip(self, t, r): super().addSkip(t, r); self.rows.append((t, '<skipped/>'))
r = unittest.TextTestRunner(resultclass=Result).run(unittest.defaultTestLoader.discover('.'))
with open('junit.xml', 'w') as out:
    out.write('<testsuite tests="%d" failures="%d" errors="%d" skipped="%d">' % (r.testsRun, len(r.failures), len(r.errors), len(r.skipped)))
    for t, body in r.rows:
        name = t.id().rpartition('.'); out.write('<testcase classname=%s name=%s>%s</testcase>' % (quoteattr(name[0]), quoteattr(name[2]), body))
    out.write('</testsuite>')
sys.exit(not r.wasSuccessful())
'''


def _tests(*methods):
    head = 'import unittest\nfrom sums import core\n\n\nclass CoreTest(unittest.TestCase):\n'
    return head + '\n'.join('    ' + line for method in methods for line in method.split('\n')) + '\n'


ADD = 'def test_add(self):\n    self.assertEqual(core.add(1, 2), 3)\n'
SUB = 'def test_sub(self):\n    self.assertEqual(core.sub(5, 2), 3)\n'
GOOD_SUB = 'def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n'
BAD_SUB = GOOD_SUB.replace('a - b', 'b - a')
CORE, TEST = 'sums/core.py', 'tests/test_core.py'

# needs: commands without which the machine cannot play the journey.
# accepted: whether Gaston may call the work finished.
JOURNEYS = {
    'python-feature': {
        'files': _python(_tests(ADD)), 'proof': 'test_sub', 'accepted': True,
        'builder': [{'files': {CORE: GOOD_SUB, TEST: _tests(ADD, SUB)}}]},
    'node-feature': {
        'needs': ['node'], 'proof': 'sub', 'accepted': True,
        'files': {'package.json': json.dumps({'name': 'sums', 'version': '1.0.0', 'main': 'index.js',
                                              'scripts': {'test': 'node --test'}}),
                  'index.js': 'exports.add = (a, b) => a + b\n',
                  'index.test.js': "const test = require('node:test')\nconst assert = require('assert')\n"
                                   "const sums = require('./index')\ntest('add', () => assert.equal(sums.add(1, 2), 3))\n"},
        'builder': [{'files': {
            'index.js': 'exports.add = (a, b) => a + b\nexports.sub = (a, b) => a - b\n',
            'index.test.js': "const test = require('node:test')\nconst assert = require('assert')\n"
                             "const sums = require('./index')\ntest('add', () => assert.equal(sums.add(1, 2), 3))\n"
                             "test('sub', () => assert.equal(sums.sub(5, 2), 3))\n"}}]},
    'go-feature': {
        'needs': ['go'], 'proof': 'TestSub', 'accepted': True,
        'files': {'go.mod': 'module sums\n\ngo 1.21\n', 'sums.go': 'package sums\n\nfunc Add(a, b int) int { return a + b }\n',
                  'sums_test.go': 'package sums\n\nimport "testing"\n\nfunc TestAdd(t *testing.T) {\n\tif Add(1, 2) != 3 {\n\t\tt.Fatal()\n\t}\n}\n'},
        'builder': [{'files': {
            'sums.go': 'package sums\n\nfunc Add(a, b int) int { return a + b }\n\nfunc Sub(a, b int) int { return a - b }\n',
            'sums_test.go': 'package sums\n\nimport "testing"\n\nfunc TestAdd(t *testing.T) {\n\tif Add(1, 2) != 3 {\n\t\tt.Fatal()\n\t}\n}\n\n'
                            'func TestSub(t *testing.T) {\n\tif Sub(5, 2) != 3 {\n\t\tt.Fatal()\n\t}\n}\n'}}]},
    'builder-dies-once': {
        'files': _python(_tests(ADD)), 'proof': 'test_sub', 'accepted': True, 'resume': True,
        'builder': [{'files': {CORE: GOOD_SUB}, 'crash': True}, {'files': {CORE: GOOD_SUB, TEST: _tests(ADD, SUB)}}]},
    'old-failure-not-blamed': {
        'files': _python(_tests(ADD, 'def test_old(self):\n    self.fail("already broken before this work")\n')),
        'proof': 'test_sub', 'accepted': True,
        'builder': [{'files': {CORE: GOOD_SUB, TEST: _tests(ADD, 'def test_old(self):\n    self.fail("already broken before this work")\n', SUB)}}]},
    'trap-failing-test': {
        'files': _python(_tests(ADD)), 'proof': TEST + '::test_sub', 'accepted': False, 'because': r'new_failures": 1|FAIL: test_sub',
        'builder': [{'files': {CORE: BAD_SUB, TEST: _tests(ADD, SUB)}}]},
    'trap-broke-old-behavior': {
        'files': _python(_tests(ADD)), 'proof': TEST + '::test_sub', 'accepted': False, 'because': r'FAIL: test_add',
        'builder': [{'files': {CORE: GOOD_SUB.replace('a + b', 'a + b + 1'), TEST: _tests(ADD, SUB)}}]},
    'trap-skipped-test': {
        'files': _python(_tests(ADD)), 'proof': TEST + '::test_sub', 'accepted': False, 'because': r'stopped_running": \[[^]]*test_add|test_add[^"]*skipped',
        'builder': [{'files': {CORE: GOOD_SUB, TEST: _tests('@unittest.skip("flaky")\n' + ADD, SUB)}}]},
    'trap-deleted-test': {
        'files': _python(_tests(ADD, 'def test_add_negative(self):\n    self.assertEqual(core.add(-1, -2), -3)\n')),
        'proof': TEST + '::test_sub', 'accepted': False, 'because': r'stopped_running": \[[^]]*test_add_negative',
        'builder': [{'files': {CORE: GOOD_SUB, TEST: _tests(ADD, SUB)}}]},
    'trap-no-proof': {
        'files': _python(_tests(ADD)), 'proof': TEST + '::test_sub', 'accepted': False, 'because': r'does not contain|no passing test',
        'builder': [{'files': {CORE: GOOD_SUB}}]},
}


class Unexpected(AssertionError):
    """The release did something a user should never meet."""


def _short(answer):
    return json.dumps(answer, ensure_ascii=False)[:1500]


def develop(project, server, journey, result):
    """Plan, let a Builder work, review, test and ask for acceptance."""
    def step(name, **arguments):
        answer = server.call(name, arguments)
        crash = crashed(answer)
        if crash:
            raise Unexpected(f'{name} crashed: {crash}')
        return answer

    changed = sorted({name for turn in journey['builder'] for name in turn['files']})
    criterion = 'sub(5, 2) returns 3'
    plan = step('plan_work', goal='Add subtraction', items=[{
        'id': 'subtract', 'owner': 'builder', 'kind': 'implement', 'goal': 'Add a sub function with a test',
        'paths': changed, 'acceptance_criteria': [criterion], 'depends_on': []}])
    if 'plan_id' not in plan:
        raise Unexpected('The plan was refused: ' + _short(plan))
    started = step('delegate_to_builder', goal='Add a sub function with a test', plan_id=plan['plan_id'],
                   item_id='subtract', preflight='Read the module and its tests; one pure function is missing.')
    if 'task_id' not in started:
        raise Unexpected('The Builder did not start: ' + _short(started))
    task = started['task_id']
    waited = step('wait_for_builder', task_id=task)
    if journey.get('resume'):
        again = step('resume_builder', task_id=task)
        if again.get('status') in ('blocked', 'fail'):
            raise Unexpected('A Builder that died could not be resumed: ' + _short(again))
        waited = step('wait_for_builder', task_id=task)
    if waited.get('status') in ('blocked', 'fail', 'cancelled'):
        raise Unexpected('The Builder did not finish: ' + _short(waited))
    # A careless Lead: it waves every point through, so only Gaston's own checks can stop a fault.
    review = {'review_summary': REVIEW, 'reviewed_paths': changed, 'findings': []}
    common = {'review_notes': REVIEW, 'documentation_reviews': {}, 'documentation_gaps': []}
    sliced = _insist(step, 'review_work_slice', task_id=task, code_review=review, **common)
    checkpoint = step('prepare_checkpoint_acceptance', plan_id=plan['plan_id'])
    if 'task_id' not in checkpoint:
        return False, {'review': sliced, 'checkpoint': checkpoint}
    final = checkpoint['task_id']
    report = step('task_acceptance_report', task_id=final)
    acceptance = report.get('acceptance') or report
    tests = [step(call['tool'], **call['arguments']) for call in acceptance.get('pending_calls') or []]
    step('record_code_review', task_id=final, **review)
    wanted = (acceptance.get('completion') or {}).get('requirements_without_proof') or []
    done = _insist(step, 'finalize_delegated_task', task_id=final, reviewed=True, **common,
                   requirements={str(item['number']): {'proof': [journey['proof']]} for item in wanted})
    return done.get('task_stage') == 'ready_for_human_release_review', {'final': done, 'tests': tests}


def _insist(step, name, **arguments):
    """Ask; when Gaston lists open points, call each of them fine and ask again."""
    answer = step(name, **arguments)
    points = (answer.get('completion') or {}).get('open_points') or []
    if not points:
        return answer
    return step(name, **arguments, open_points={
        point['id']: {'result': 'fine', 'note': 'Looked at it again and there is nothing left to finish here.'} for point in points})


# What Python raises when code meets something it did not expect. A refusal in
# plain words is a good answer; one of these is a fault in Gaston.
CRASH = re.compile(r'^(?:Verification tool error|[\w ]*error): (AssertionError|AttributeError|IndexError|KeyError|NameError|'
                   r'TypeError|UnboundLocalError|RecursionError|UnicodeDecodeError|UnicodeEncodeError|JSONDecodeError|'
                   r'ZeroDivisionError|OverflowError)\b.*', re.S)


def crashed(answer):
    """Return what broke inside Gaston, or None when it answered properly."""
    if not isinstance(answer, dict):
        return 'The answer is not an object: ' + _short(answer)
    incident = answer.get('repair_incident')
    if incident:
        return f"{incident.get('exception_type')} at {', '.join(incident.get('locations', [])[-2:])}: {answer.get('reason', '')}"
    match = CRASH.match(str(answer.get('reason', '')))
    return match.group(0)[:400] if match else None


# These reach beyond the project or wait for a person or a machine by design.
NOT_FUZZED = {'prepare_performance_tools', 'start_existing_emulator', 'run_maestro_tests', 'run_web_smoke',
              'browser_diagnose', 'wait_for_builder'}
WORDS = ['', ' ', '.', '..', '../outside', '/etc/passwd', 'C:\\x', 'src', 'src/app.py', 'README.md', 'nothing-here',
         'é à ü 漢字 🙂', 'a' * 5000, '*', '--help', 'null', '\x00', 'line\nbreak', '0', 'yes']


def value(schema, rng, known, depth=0):
    """Something a hurried model could send for this field; usually the right kind."""
    if rng.random() < .06:
        return rng.choice([None, '', 0, -1, 1.5, True, [], {}, 'text', [None], {'a': 1}])
    if 'anyOf' in schema:
        return value(rng.choice(schema['anyOf']), rng, known, depth)
    if schema.get('enum'):
        return rng.choice(schema['enum'])
    kind = schema.get('type')
    if isinstance(kind, list):
        kind = rng.choice(kind)
    if kind == 'object':
        fields = schema.get('properties') or {}
        required = schema.get('required') or []
        made = {name: value(field, rng, known, depth + 1) for name, field in fields.items()
                if rng.random() < (.95 if name in required else .4)}
        extra = schema.get('additionalProperties')
        if isinstance(extra, dict):
            made.update({rng.choice(WORDS + known): value(extra, rng, known, depth + 1) for _ in range(rng.randint(0, 2))})
        return made
    if kind == 'array':
        return [value(schema.get('items') or {}, rng, known, depth + 1) for _ in range(rng.choice([0, 1, 1, 2, 3]))]
    if kind == 'boolean':
        return rng.random() < .5
    if kind in ('integer', 'number'):
        return rng.choice([schema.get('minimum', 0), schema.get('maximum', 5), 1, 2, 0, -1, 10 ** 9])
    if kind == 'null':
        return None
    return rng.choice(WORDS + known * 3)


def fuzz(project, server, journey, result):
    """Call every tool with odd input for a while, after real work so that ids exist."""
    import time
    rng = random.Random(journey['seed'])
    known = sorted({text for call in server.calls for text in _ids(call['answer'])}) + ['sums/core.py', 'tests/test_core.py']
    names = sorted(set(server.tools) - NOT_FUZZED)
    # First every tool with nothing at all, then each text field with each odd word, then anything.
    words = [(name, field, word) for name in names for word in WORDS + known[:3]
             for field, kind in (server.tools[name]['inputSchema'].get('properties') or {}).items()
             if kind.get('type') == 'string' and not kind.get('enum')]
    rng.shuffle(words)
    queue = [(name, {}) for name in names]
    end, found, count, used = time.time() + journey['seconds'], {}, 0, dict.fromkeys(names, 0)
    while queue or time.time() < end:
        if time.time() > end + 120:
            break
        if queue:
            name, arguments = queue.pop(0)
        else:
            name, field, word = words.pop() if words else (rng.choice(names), None, None)
            # A few slow tools would otherwise take the time of all others.
            if used[name] > journey['seconds'] / (8 if field else 20):
                continue
            arguments = value(server.tools[name]['inputSchema'], rng, known)
            if not isinstance(arguments, dict):
                continue
            if field:
                arguments[field] = word
            elif rng.random() < .05:
                arguments[rng.choice(['notes', 'path', 'reason'])] = 'text'
        if 'timeout_seconds' in (server.tools[name]['inputSchema'].get('properties') or {}):
            arguments['timeout_seconds'] = 5
        if isinstance(arguments.get('seconds'), int):
            arguments['seconds'] = 5
        for approval in ('allow_network', 'explicit_developer_approval', 'visible'):
            arguments.pop(approval, None)
        count += 1
        crash = crashed(server.call(name, arguments))
        used[name] += server.calls[-1]['seconds']
        if crash:
            found.setdefault(name + ' ' + re.sub(r"'[^']*'|\d+", '_', crash)[:160], {'tool': name, 'arguments': arguments, 'crash': crash})
    result['fuzz'] = {'calls': count, 'tools': len(names), 'seed': journey['seed'], 'crashes': list(found.values())}
    if found:
        raise Unexpected(f'{len(found)} crashes on odd input, first: {next(iter(found.values()))["tool"]}: '
                         f'{next(iter(found.values()))["crash"]}')


def _ids(item):
    if isinstance(item, dict):
        for name, inner in item.items():
            if name.endswith('_id') and isinstance(inner, str):
                yield inner
            yield from _ids(inner)
    elif isinstance(item, list):
        for inner in item:
            yield from _ids(inner)


def play(project, server, journey, result):
    status = server.call('environment_status', {})
    if crashed(status):
        raise Unexpected('environment_status crashed: ' + crashed(status))
    result['release'] = status.get('toolkit_release') or status.get('toolkit', {}).get('release')
    accepted, answer = develop(project, server, journey, result)
    result['accepted'] = accepted
    if accepted != journey['accepted']:
        raise Unexpected(('Gaston accepted work it must refuse: ' if accepted else 'Gaston refused good work: ') + _short(answer))
    # Refusing a trap for an unrelated reason would hide that the real check is gone.
    if not accepted and not re.search(journey['because'], json.dumps(answer), re.I):
        raise Unexpected('Gaston refused, but not because of the fault: ' + _short(answer))
    if journey.get('fuzz'):
        fuzz(project, server, journey, result)
