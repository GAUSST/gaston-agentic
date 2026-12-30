"""The lint, type, format and build checks that a project already has.

They catch every occurrence of a mistake for a fraction of the cost of a
review, so the finished work must pass them. A problem that was there before
the work is reported and not blamed on it, one line of output at a time.
"""
from __future__ import annotations

from collections import Counter
import os
from pathlib import Path
import re

import native_stack
import native_test_runner
import stack_inventory

SCRIPTS={'typecheck':('typecheck','type-check','types','tsc','check-types'),'lint':('lint','lint:check'),
         'format':('format:check','prettier:check','lint:format'),'build':('build',)}
LOCKED=('.venv/Scripts/python.exe','.venv/bin/python','venv/Scripts/python.exe','venv/bin/python')
_COLOUR=re.compile(r'\x1b\[[0-9;?]*[A-Za-z]')
_PROBLEM=re.compile(r'(?i)\b(?:error|fail(?:ed|ure)?|warning|cannot|missing|unexpected|invalid)\b|[✖✕×✗]|^.{1,300}\.\w{1,5}:#')
_SOURCE_LINE=re.compile(r'^(?:\.{0,2}/|[A-Za-z]:\\|[\w@.-]+/)?[^\s:()]+\.\w{1,6}$')


def _checks_only(script):
    """A script that rewrites files or never ends is not a check."""
    return isinstance(script,str) and bool(script.strip()) and not re.search(r'(?:^|\s)(?:--fix|--write|--watch|-w|serve|dev)\b',script)


def _node(folder):
    scripts=stack_inventory.package(folder/'package.json')[1] if (folder/'package.json').is_file() else {}
    return {kind:name for kind,names in SCRIPTS.items() if (name:=next((n for n in names if _checks_only(scripts.get(n))),None))}


def commands(root,project):
    """{name: argv} of what this project's own files configure. Tests have their own gates."""
    folder=Path(root)/project;found={}
    def text(name):return stack_inventory.read_text(folder/name) or ''
    def has(*names):return next((n for n in names if (folder/n).exists()),None)
    found.update({name:['npm','run',name] for name in _node(folder).values()})
    settings=text('pyproject.toml');python=has(*LOCKED) or ('python' if os.name=='nt' else 'python3')
    if '[tool.ruff' in settings or has('ruff.toml','.ruff.toml'):found['ruff']=[python,'-m','ruff','check','--output-format','concise','.']
    if '[tool.mypy' in settings or has('mypy.ini','.mypy.ini') or '[mypy]' in text('setup.cfg'):found['mypy']=[python,'-m','mypy','.']
    if has('.flake8'):found['flake8']=[python,'-m','flake8']
    if has('phpstan.neon','phpstan.neon.dist') and has('vendor/bin/phpstan'):found['phpstan']=['vendor/bin/phpstan','analyse','--no-progress','--error-format=raw']
    if has('pint.json') and has('vendor/bin/pint'):found['pint']=['vendor/bin/pint','--test']
    if has('.rubocop.yml'):found['rubocop']=['bundle','exec','rubocop','--format','emacs']
    if has('go.mod'):found['go vet']=['go','vet','./...']
    if has('clippy.toml','.clippy.toml') or '[lints' in text('Cargo.toml'):found['clippy']=['cargo','clippy','--offline','--quiet']
    return found


def judges_code(root,project,technologies=()):
    """Whether anything other than tests and a build looks at the code."""
    return any(name not in SCRIPTS['build']+SCRIPTS['format']+('pint','go vet') for name in commands(root,project)) or bool(
        # Their compilers check the types.
        set(technologies)&{'Go','Rust','.NET','Java / JVM','Android','Swift / Apple','Flutter'})


def applies(root,project):
    """A project whose own files configure at least one check."""
    folder=(Path(root)/project).resolve()
    return folder.is_relative_to(Path(root).resolve()) and folder.is_dir() and bool(commands(root,project))


def _output(root,result):
    name=result.get('log_path')
    if isinstance(name,str):
        try:return (Path(root)/name).read_text(encoding='utf-8',errors='replace')[:4_000_000]
        except OSError:pass
    return '\n'.join(result.get(k) or '' for k in ('stdout','stderr'))


def problems(output):
    """Each reported problem without line numbers, so that it can be recognised after other edits."""
    found=Counter();source=''
    for line in _COLOUR.sub('',output).splitlines():
        line=line.strip()
        if _SOURCE_LINE.match(line):source=line;continue
        plain=re.sub(r'\d+','#',re.sub(r'\s+',' ',line))[:300]
        if plain and _PROBLEM.search(plain):
            row=re.match(r'#:# ',plain)
            found[(source+' ' if row and source else '')+plain]+=1
    return found


def add(outcomes,root,name,result):
    """Record one finished check and each problem that it names."""
    passed=result.get('exit_code')==0
    outcomes[name]={'pass':1} if passed else {'fail':1}
    if not passed:
        for text,count in list(problems(_output(root,result)).items())[:2000]:outcomes[f'{name}: {text}']={'fail':count}


def save(root,outcomes):
    results=type('Outcomes',(),{'outcomes':outcomes})()
    return native_test_runner.save_outcomes(root,results)


def finished(root,project,results,outcomes):
    wrong=[n for n,r in results.items() if r.get('exit_code')!=0]
    unable=[n for n in wrong if results[n].get('exit_code') is None]
    return {'status':'blocked' if unable else 'fail' if wrong else 'pass','project':project,'checks':results,'outcomes_file':save(root,outcomes),
            **({'reason':('Could not run: ' if unable else 'Did not pass: ')+', '.join(unable or wrong)} if wrong else {})}
