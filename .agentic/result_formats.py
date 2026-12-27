"""Read what test tools report, one outcome per test.

Knowing each test by name lets acceptance tell a test that this work broke from
one that already failed, and notice tests that stopped running.
"""
from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET

SUFFIXES=('.xml','.trx','.json')
PRINTED=('go','cargo','tap','minitest')

class Results:
    def __init__(self):
        # Name to outcome counts: retries, modules and parameters can repeat a name.
        self.outcomes={}
        self.total=self.failed=self.skipped=0
        # Something broke outside any single test, such as a file that cannot load.
        self.broken=0

    def add(self,name,outcome):
        self.total+=1
        self.failed+=outcome=='fail'
        self.skipped+=outcome=='skip'
        self._count(name,outcome,1)

    def _count(self,name,outcome,times):
        row=self.outcomes.setdefault(name,{})
        row[outcome]=row.get(outcome,0)+times

    def merge(self,other):
        for name,row in other.outcomes.items():
            for outcome,times in row.items():self._count(name,outcome,times)
        self.total+=other.total;self.failed+=other.failed
        self.skipped+=other.skipped;self.broken+=other.broken
        return self

    @property
    def failures(self):
        return self.failed+self.broken


def _tag(node):
    return node.tag.split('}')[-1]


def _xml(data):
    if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise ValueError('JUnit report must not contain a DTD or entity')
    try:root=ET.fromstring(data)
    except ET.ParseError as exc:raise ValueError('Invalid JUnit XML report') from exc
    if _tag(root)=='TestRun':return _trx(root)
    if _tag(root) not in ('testsuites','testsuite'):
        raise ValueError('Expected JUnit testsuite XML')
    results=Results()
    for case in root.iter():
        if _tag(case)!='testcase':continue
        tags={_tag(child) for child in case}
        name=' > '.join(part for part in dict.fromkeys((case.get('file'),case.get('classname'),case.get('name'))) if part)
        results.add(name or 'unnamed test','fail' if tags & {'error','failure'} else 'skip' if 'skipped' in tags else 'pass')
    # Some runners report suite-level setup errors without a testcase. Such an
    # error must stay visible beside tests that fail on their own.
    for suite in root.iter():
        if _tag(suite) not in ('testsuite','testsuites'):continue
        declared=sum(int(suite.get(key,'0') or 0) for key in ('failures','errors'))
        named=sum(_tag(child) in ('error','failure') for case in suite.iter() if _tag(case)=='testcase' for child in case)
        if declared>named:results.broken=1
    return results


def _trx(root):
    """Results of `dotnet test --logger trx`."""
    results=Results()
    for case in root.iter():
        if _tag(case)!='UnitTestResult':continue
        outcome=case.get('outcome','')
        results.add(case.get('testName') or 'unnamed test',
                    'pass' if outcome=='Passed' else 'skip' if outcome in ('NotExecuted','Inconclusive','Pending') else 'fail')
    summary=next((node for node in root.iter() if _tag(node)=='ResultSummary'),None)
    if summary is not None and summary.get('outcome') in ('Failed','Error','Aborted','Timeout') and not results.failed:
        results.broken=1
    return results


def _json(data):
    """Results of `jest --json` and `rspec --format json`."""
    try:report=json.loads(data)
    except ValueError as exc:raise ValueError('Invalid JSON test report') from exc
    results=Results()
    if isinstance(report,dict) and isinstance(report.get('testResults'),list):
        for suite in report['testResults']:
            cases=suite.get('assertionResults') or []
            for case in cases:
                status=case.get('status')
                results.add(f"{suite.get('name')} > {case.get('fullName') or case.get('title')}",
                            'pass' if status=='passed' else 'fail' if status=='failed' else 'skip')
            if suite.get('status')=='failed' and not any(case.get('status')=='failed' for case in cases):
                results.broken+=1
        return results
    if isinstance(report,dict) and isinstance(report.get('examples'),list):
        for case in report['examples']:
            status=case.get('status')
            results.add(f"{case.get('file_path')} > {case.get('full_description')}",
                        'pass' if status=='passed' else 'fail' if status=='failed' else 'skip')
        outside=(report.get('summary') or {}).get('errors_outside_of_examples_count',0)
        results.broken+=1 if outside else 0
        return results
    raise ValueError('Unsupported JSON test report; expected Jest or RSpec results')


def read_report(data):
    try:
        return _json(data) if data.lstrip()[:1]==b'{' else _xml(data)
    except (AttributeError,TypeError) as exc:
        raise ValueError('Unexpected test report content') from exc


def _go(text):
    results=Results();failed=set();packages=set()
    for line in text.splitlines():
        if not line.startswith('{'):continue
        try:event=json.loads(line)
        except ValueError:continue
        if not isinstance(event,dict):continue
        action=event.get('Action');package=str(event.get('Package'))
        if action not in ('pass','fail','skip'):continue
        if event.get('Test'):
            results.add(package+' > '+event['Test'],action)
            if action=='fail':failed.add(package)
        elif action=='fail':packages.add(package)
    # A package that does not build fails without naming a test.
    results.broken=len(packages-failed)
    return results


def _cargo(text):
    results=Results()
    for name,outcome in re.findall(r'^test (.+?) \.\.\. (ok|FAILED|ignored)\b',text,re.M):
        results.add(name,{'ok':'pass','FAILED':'fail','ignored':'skip'}[outcome])
    if 'test result: FAILED' in text and not results.failed:results.broken=1
    return results


def _tap(text):
    results=Results()
    for state,name in re.findall(r'^\s*(not ok|ok)\b[ \t]*\d*[ \t]*(?:-[ \t]*)?(.*)$',text,re.M):
        label,_,directive=name.partition(' # ')
        skipped=re.match(r'(?:skip|todo)',directive,re.I)
        results.add(label.strip() or 'unnamed test','skip' if skipped else 'pass' if state=='ok' else 'fail')
    if re.search(r'^Bail out!',text,re.M):results.broken=1
    return results


def _minitest(text):
    results=Results()
    for name,outcome in re.findall(r'^(\S+#.+?) = \d+\.\d+ s = ([.FES])\s*$',text,re.M):
        results.add(name,{'.':'pass','S':'skip'}.get(outcome,'fail'))
    return results


def read_printed(kind,text):
    """Results of tools that print them instead of writing a file."""
    return {'go':_go,'cargo':_cargo,'tap':_tap,'minitest':_minitest}[kind](text)


MAX_LISTED=20000


def compare(before,after):
    """What changed between two complete runs, test by test."""
    changes={'new_failures':[],'already_failing':[],'stopped_running':[],'fixed':[]}
    for name in sorted({*before,*after}):
        was,now=before.get(name,{}),after.get(name,{})
        if now.get('fail',0)>was.get('fail',0):changes['new_failures'].append(name)
        elif now.get('fail'):changes['already_failing'].append(name)
        elif was.get('fail') and now.get('pass'):changes['fixed'].append(name)
        # Parameters and modules can share a name, so count: a pass that is gone
        # and did not become a failure is a test that no longer runs.
        lost=was.get('pass',0)-now.get('pass',0)
        if lost>max(0,now.get('fail',0)-was.get('fail',0)):
            changes['stopped_running'].append(name)
    return changes
