"""Deterministic audit of the complete manifest-owned toolkit, not project state."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

MANIFEST = '.agentic/manifest.json'
HISTORICAL_HEADING = re.compile(r'^#{1,6}\s+.*\bv\d{2,}\b', re.M | re.I)


# Developer-owned documents, source-checkout maintainer instructions and
# historical release notes are not generated application prompts. The few
# operational filename references below are protections, not read requests.
_OPTIONAL_PROVIDER_DOCUMENT = re.compile(r'\b(?:agents?|claude)\.md\b',re.I)
_PROTECTION_REFERENCES = {
    '.agentic/orchestration.py': {
        "ROOT_PROTECTED={'dev','AGENTS.md','CLAUDE.md','.gitignore','README.md'}",
    },
    '.agentic/lead_workspace_ops.py': {
        "rel.suffix.lower() not in ('.md','.txt') or rel.name.upper() in ('AGENTS.MD','CLAUDE.MD')):",
    },
    '.agentic/uninstall.py': {
        "'.github/workflows/native-cli-validation.yml', '.github/workflows/release.yml', 'dev', 'gaston_cli.py', 'pyproject.toml', 'README.md', 'AGENTS.md', 'CLAUDE.md', '.gitignore', '.gitattributes',",
    },
    'docs/LEAD_WORKSPACE_OPERATIONS.md': {
        "| \x60workspace_document\x60 | Create, append, or replace a uniquely matched passage in workspace \x60docs/\x60 Markdown/txt files | Developer-requested; no AGENTS/CLAUDE.md or application/source edits |",
    },
}


def instruction_reference_failures(rel, text):
    """Reject obsolete provider-document dependencies throughout shipped runtime and guidance."""
    path=Path(rel)
    if (rel in {'AGENTS.md','CLAUDE.md','docs/UPDATES.md','.agentic/release_audit.py'}
            or path.name.startswith('test_') or path.suffix not in ('.py','.md')):
        return []
    allowed=_PROTECTION_REFERENCES.get(rel,set())
    return [f'Unexpected provider instruction filename in {rel}:{number}'
            for number,line in enumerate(text.splitlines(),1)
            if _OPTIONAL_PROVIDER_DOCUMENT.search(line) and line.strip() not in allowed]


# Release numbering is a maintainer policy, not an updater parsing rule.
# The already-published predecessor is immutable and remains installable.
LAST_PRE_POLICY_RELEASE = 'v1.9.11'
FIRST_BOUNDED_RELEASE = 'v2.1.2'


def version_tuple(tag):
    if not isinstance(tag,str) or not re.fullmatch(r'v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)',tag):
        raise ValueError('Expected a canonical numeric release tag')
    return tuple(map(int,tag[1:].split('.')))


def validate_new_release(tag, latest):
    """Validate a new publication without changing historical compatibility."""
    candidate, previous = version_tuple(tag), version_tuple(latest)
    if candidate <= previous:
        raise ValueError('New release must increase numerically')
    if any(component>10 for component in candidate):
        raise ValueError('Release components must be between 0 and 10 inclusive')
    if previous < version_tuple(FIRST_BOUNDED_RELEASE) and tag != FIRST_BOUNDED_RELEASE:
        raise ValueError('The next release must be '+FIRST_BOUNDED_RELEASE)


def audit(root, *, publication=False):
    """Check every declared file; semantic and provider verification remain separate."""
    import uninstall

    root = Path(root).resolve()
    manifest = json.loads((root / MANIFEST).read_text(encoding='utf-8'))
    release, build = manifest.get('release'), manifest.get('build')
    files = manifest.get('files', {})
    failures = []
    python_count = docs_count = 0
    if not isinstance(release, str) or not re.fullmatch(r'v\d+\.\d+\.\d+', release):
        failures.append('Invalid canonical release')
    if not isinstance(build, str) or not re.fullmatch(r'\d+\.\d+\.\d+', build) or not isinstance(release, str) or build != release.removeprefix('v'):
        failures.append('Canonical build does not match release')
    if publication and isinstance(release,str) and release != LAST_PRE_POLICY_RELEASE:
        try:
            candidate=version_tuple(release)
            if any(component>10 for component in candidate):
                failures.append('Release components must be between 0 and 10 inclusive')
            if candidate < version_tuple(FIRST_BOUNDED_RELEASE):
                failures.append('Release identity predates required transition to '+FIRST_BOUNDED_RELEASE)
        except ValueError:
            failures.append('Noncanonical release identity')
    if not isinstance(files, dict) or not files:
        raise ValueError('Missing or invalid manifest file map')
    for rel, expected in sorted(files.items()):
        path = root / rel
        if (not uninstall._known_manifest_path(rel) or rel == MANIFEST or rel == '.agentic/config.json'
                or any(part in {'local', 'runs', 'tasks', 'custom', '__pycache__'} for part in Path(rel).parts)
                or path.resolve() != path or path.is_symlink() or not path.is_file()):
            failures.append('Missing or non-distributable path: ' + rel)
            continue
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != expected:
            failures.append('Manifest hash mismatch: ' + rel)
        if path.suffix in ('.py','.md'):
            failures.extend(instruction_reference_failures(rel,data.decode('utf-8')))
        if path.suffix == '.py':
            python_count += 1
            try:
                compile(data, rel, 'exec')
            except (SyntaxError, ValueError) as exc:
                failures.append(f'{rel}: {exc}')
        elif path.suffix == '.md':
            docs_count += 1
            if rel not in ('docs/LESSONS.md','docs/UPDATES.md') and HISTORICAL_HEADING.search(data.decode('utf-8')):
                failures.append('Historical release heading in operational guidance: ' + rel)
    if 'AGENTS.md' not in files or 'CLAUDE.md' not in files:
        failures.append('Missing source-checkout maintainer documentation')
    elif (root / 'CLAUDE.md').read_text(encoding='utf-8').splitlines().count('@AGENTS.md') != 1:
        failures.append('Claude must import the canonical shared contract exactly once')
    for retired in ('docs/RELEASE_V28.md', 'docs/TEST_PLAN_FROM_CURRENT_STATE.md', '.agentic/lead_readonly_shell.py', '.agentic/docker_gateway.py', '.agentic/test_docker_gateway.py'):
        if retired in files:
            failures.append('Retired toolkit file still distributed: ' + retired)
    return {'status': 'pass' if not failures else 'fail', 'release': release, 'build': build,
            'manifest_files': len(files), 'python_files': python_count, 'markdown_files': docs_count,
            'failures': failures}


if __name__ == '__main__':
    result = audit(Path(__file__).resolve().parent.parent, publication=True)
    print(json.dumps(result, indent=2))
    raise SystemExit(0 if result['status'] == 'pass' else 1)
