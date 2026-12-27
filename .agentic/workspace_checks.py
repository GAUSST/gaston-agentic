"""Discover project verification checks at setup AND at agent execution time.

Discovery is read-only. It never installs packages or assumes that a command
returning zero proves a business invariant. Customized checks are preserved.
"""
from __future__ import annotations
from project_layout import project_state, project_state_name, project_root

import json
import os
from pathlib import Path
import re

from setup_wizard import discover_stacks, SKIP_SCAN_DIRS
import stack_inventory

MANAGED = 'workspace-discovery'
GENERATED = {'backend_verify', 'flutter_analyze', 'flutter_tests', 'mobile_e2e', 'web_e2e'}
# Every form in which a generated check was saved: command, timeout and area.
GENERATED_FORMS = {
    'backend_verify': [(command,1200,'backend') for command in (
        ['./mvnw','-B','verify'],['mvn','-B','verify'],['./gradlew','check'],['gradle','check'])],
    'flutter_analyze': [(['flutter','analyze'],600,'mobile')],
    'flutter_tests': [(['flutter','test'],1200,'mobile')],
    'mobile_e2e': [(command,1800,'mobile') for command in (
        ['maestro','test','.maestro'],['patrol','test'],['flutter','test','integration_test'])],
    'web_e2e': [(['npm','exec','--offline','--','playwright','test'],1200,'web'),
                (['npm','exec','--','playwright','test'],1200,'web')],
}
CONFIGS = stack_inventory.PLAYWRIGHT_CONFIGS
TEST_PATTERN = re.compile(r'\.(?:spec|test)\.(?:ts|tsx|js|jsx|mts|cts|mjs|cjs)$')


def installed_package(root: Path, folder: Path, entry: str) -> Path | None:
    """Find a package file the way Node does: nearest node_modules first.

    npm, pnpm and Yarn workspaces install shared packages beside the workspace
    root, not in each application. The search never leaves the Gaston workspace.
    """
    root, current = Path(root).resolve(), Path(folder).resolve()
    while current.is_relative_to(root):
        if (current/'node_modules'/entry).exists():
            return current/'node_modules'/entry
        if current == root:
            break
        current = current.parent
    return None


def web_layout(root: Path, *, max_depth=7, max_dirs=10000) -> tuple[list[str], dict[str, str]]:
    """Find the web applications, and the test packages inside them with their application.

    Applications are package-based projects and standalone static sites. A test
    package with no application around it is listed as a project of its own.
    """
    root = Path(root).resolve()
    # Paths, so each folder only looks up its own ancestors. Comparing it with
    # every project found so far takes minutes once a workspace holds thousands
    # of generated HTML folders.
    found: set[Path] = set()
    applications: set[Path] = set()
    suites: dict[Path, Path] = {}
    count = 0
    for current, dirs, files in os.walk(root, topdown=True, followlinks=False):
        here = Path(current)
        depth = len(here.relative_to(root).parts)
        count += 1
        if count > max_dirs:
            break
        entries = {*dirs, *files}
        dirs[:] = sorted(d for d in dirs if d not in SKIP_SCAN_DIRS and
                         not (here/d).is_symlink()) if depth < max_depth else []
        if here != root and stack_inventory.is_dependency_copy(here, dirs, files):
            dirs[:] = []
            continue
        if 'web' in dirs and stack_inventory.is_flutter(here):
            dirs.remove('web')
        if 'package.json' not in files:
            # Avoid nested public/index.html and fixtures inside known web apps.
            if ('index.html' in files and not (here/'index.html').is_symlink()
                    and here not in found and found.isdisjoint(here.parents)):
                found.add(here)
                applications.add(here)
            continue
        # React Native is not a browser app unless real web markers also exist.
        deps,scripts=stack_inventory.package(here/'package.json')
        if not (any((here/config).is_file() for config in CONFIGS)
                or stack_inventory.is_web(deps,scripts)
                and not stack_inventory.is_component_library(stack_inventory.read_manifest(here/'package.json'),entries)):
            continue
        if stack_inventory.is_browser_suite(deps,scripts,entries):
            owner=next((parent for parent in here.parents if parent in applications),None)
            if owner is not None:
                suites[here]=owner
                continue
        elif stack_inventory.hosts_pages(deps,scripts,entries):
            applications.add(here)
            # The walk skips these folders, which also hold unrelated fixtures.
            for tests in (here/'test',here/'tests'):
                if (tests/'package.json').is_file() and not tests.is_symlink():
                    deps,scripts=stack_inventory.package(tests/'package.json')
                    if stack_inventory.is_browser_suite(deps,scripts,set(os.listdir(tests))):
                        suites[tests]=here
        found.add(here)
    def name(path): return path.relative_to(root).as_posix()
    return (sorted(map(name,found), key=lambda s:(len(Path(s).parts),s)),
            {name(suite):name(owner) for suite,owner in sorted(suites.items())})


def web_projects(root: Path, **limits) -> list[str]:
    """The web applications of this workspace."""
    return web_layout(root,**limits)[0]


def browser_test_folders(root: Path) -> list[str]:
    """Every folder whose Playwright tests can run: applications and their test packages."""
    applications,suites=web_layout(root)
    return applications+list(suites)


def _test_files(here: Path, *, whole_package: bool = False) -> bool:
    """Require a real test filename, not just a blank config or directory.

    A test package may keep its tests anywhere. In an application, files outside
    these folders can be unit tests of another runner.
    """
    for folder in ((here,) if whole_package else ())+(here/'tests',here/'e2e',here/'playwright'):
        if folder.is_dir():
            for current, dirs, files in os.walk(folder,followlinks=False):
                dirs[:] = [d for d in dirs if d not in SKIP_SCAN_DIRS and
                            not (Path(current)/d).is_symlink()]
                if any(TEST_PATTERN.search(f) for f in files):
                    return True
    return False


def has_browser_tests(root: Path, folder: str, suites=None) -> bool:
    here=Path(root)/folder
    suites=web_layout(root)[1] if suites is None else suites
    return any((here/name).is_file() for name in CONFIGS) and _test_files(here,whole_package=folder in suites)


def _legacy_generated(check: dict) -> bool:
    """Replace only known installer-generated entries; preserve custom gates."""
    name=check.get('name')
    command=check.get('command')
    if check.get('managed_by') == MANAGED:
        return True
    if name == 'backend_verify' and isinstance(command,list):
        return command[:2] in (["mvn","-B"],["./mvnw","-B"]) or command[:1] in (["gradle"],["./gradlew"])
    return ((name in ('flutter_analyze','flutter_tests','mobile_e2e') and
             command in (['flutter','analyze'],['flutter','test'],
                         ['maestro','test','.maestro'],['patrol','test'],
                         ['flutter','test','integration_test'])) or
            (name == 'web_e2e' and command == ['npm','exec','--','playwright','test']))


def _gate(name: str, cwd: str, command: list[str], timeout: int, *, area: str):
    return {'name':name,'cwd':cwd,'command':command,'timeout_seconds':timeout,
            'managed_by':MANAGED,'areas':[area]}


def _unique_name(base: str, index: int, cwd: str) -> str:
    return base if index == 0 else f'{base}__{index}'


def discover(root: Path, cfg: dict) -> tuple[list[dict], dict]:
    """Generate deterministic gates for every discovered application repository."""
    root=Path(root).resolve()
    stacks=discover_stacks(root)
    web,suites=web_layout(root)
    e2e=cfg.get('preferences',{}).get('mobile_e2e','maestro')
    generated=[]
    for idx, rel in enumerate(stacks['java']):
        here=root/rel
        if (here/'mvnw').is_file(): command=['./mvnw','-B','verify']
        elif (here/'pom.xml').is_file(): command=['mvn','-B','verify']
        elif (here/'gradlew').is_file(): command=['./gradlew','check']
        elif (here/'build.gradle').is_file() or (here/'build.gradle.kts').is_file(): command=['gradle','check']
        else: continue
        generated.append(_gate(_unique_name('backend_verify',idx,rel),rel,command,1200,area='backend'))
    for idx,rel in enumerate(stacks['flutter']):
        generated.extend((
            _gate(_unique_name('flutter_analyze',idx,rel),rel,['flutter','analyze'],600,area='mobile'),
            _gate(_unique_name('flutter_tests',idx,rel),rel,['flutter','test'],1200,area='mobile'),
        ))
        if e2e in ('maestro','patrol','integration_test'):
            commands={'maestro':['maestro','test','.maestro'],
                      'patrol':['patrol','test'],
                      'integration_test':['flutter','test','integration_test']}
            generated.append(_gate(_unique_name('mobile_e2e',idx,rel),rel,commands[e2e],1800,area='mobile'))
    for rel in [*web,*suites]:
        # Don't register a browser gate if no tests exist; the Lead must flag
        # coverage as missing, and the Lead should author meaningful tests.
        if not has_browser_tests(root,rel,suites):
            continue
        # --offline blocks npm from downloading or installing at verification time.
        generated.append(_gate('web_e2e' if not any(g['name']=='web_e2e' for g in generated)
                               else f'web_e2e__{len([g for g in generated if g["name"].startswith("web_e2e")])}',
                               rel,['npm','exec','--offline','--','playwright','test'],1200,area='web'))
    # Keep the existing sandbox harness, but don't let it replace real app tests.
    harness=project_state(root)/'local/playwright-tests'
    if not web and not any(g['name']=='web_e2e' for g in generated) and _test_files(harness):
        generated.append(_gate('web_e2e', project_state_name() + '/local/playwright-tests',
                              ['npm','exec','--offline','--','playwright','test'],1200,area='web'))
    # A list of applications only. Test packages belong to one and are kept apart.
    project={'java':stacks['java'], 'flutter':stacks['flutter'], 'web':web}
    return generated, project


def _edited_copy_check(root: Path, check: dict) -> bool:
    """Whether someone changed a check that Gaston once made for a dependency copy.

    Such folders no longer get checks, so an edited one has no replacement and stays.
    """
    if check.get('managed_by') != MANAGED or not isinstance(check.get('cwd'),str):
        return False
    base=str(check.get('name','')).split('__')[0]
    if check in [_gate(check['name'],check['cwd'],command,timeout,area=area)
                 for command,timeout,area in GENERATED_FORMS.get(base,())]:
        return False
    return stack_inventory.in_dependency_copy(root,check['cwd'])


def removed_copy_checks(root: Path, before: dict, after: dict) -> list[dict]:
    """Generated checks that a refresh dropped because they tested a dependency copy."""
    kept={(c.get('name'),c.get('cwd')) for c in after.get('checks',[])}
    seen: dict[Path, bool] = {}
    removed=[]
    for check in before.get('checks',[]):
        cwd=check.get('cwd')
        if (check.get('managed_by') != MANAGED or not isinstance(cwd,str)
                or (check.get('name'),cwd) in kept):
            continue
        if stack_inventory.in_dependency_copy(root,cwd,seen):
            removed.append(check)
    return removed


def removal_notice(removed: list[dict], lang: str = 'en') -> str:
    folders=len({check['cwd'] for check in removed})
    if lang == 'fr':
        return (f'{len(removed)} vérification(s) générée(s) par Gaston retirée(s) : elles visaient {folders} '
                'dossier(s) de SDK ou de paquets téléchargés. Vos propres vérifications sont conservées.')
    return (f'Removed {len(removed)} check{"s" if len(removed) != 1 else ""} that Gaston had generated for '
            f'{folders} folder{"s" if folders != 1 else ""} of downloaded SDKs or packages. '
            'Checks you wrote or edited are kept.')


def refresh(root: Path, cfg: dict) -> tuple[dict, bool]:
    """Refresh managed gates and project-root metadata, preserving every user gate."""
    generated, discovered=discover(root,cfg)
    updated=dict(cfg)
    old=cfg.get('checks',[])
    # User-created checks take precedence over identically named generated gates.
    edited=[c for c in old if _edited_copy_check(root,c)]
    custom=[c for c in old if not _legacy_generated(c) or c in edited]
    kept={c['name'] for c in edited}
    used={c.get('name') for c in custom+generated}
    for gate in generated:
        # An edited check of a copy must not replace the check of a real application.
        if gate['name'] in kept:
            base=gate['name'].split('__')[0]
            gate['name']=next(name for n in range(1,len(used)+2) if (name:=f'{base}__{n}') not in used)
            used.add(gate['name'])
    names={c.get('name') for c in custom}
    updated['checks']=custom + [g for g in generated if g['name'] not in names]
    project=dict(cfg.get('project',{}))
    project['discovered_roots']=discovered
    project['stack_inventory']=stack_inventory.discover(root)
    updated['project']=project
    return updated, updated.get('project')!=cfg.get('project') or updated['checks']!=old


def runner_preflight(root: Path, check: dict) -> tuple[bool, str]:
    """Check that discovered web gates have a project-local test runner.

    CLI lookup alone is insufficient: npm can be installed even when the
    application's Playwright dependency is absent. Never install at test time.
    """
    if check.get('managed_by') != MANAGED or not check.get('name','').startswith('web_e2e'):
        return True, ''
    root=Path(root).resolve()
    here=(root/check.get('cwd','.')).resolve()
    if not here.is_relative_to(root):
        return False, 'Playwright test directory escapes workspace'
    current=here
    while current.is_relative_to(root):
        modules=current/'node_modules'
        if ((modules/'@playwright/test/package.json').is_file() or
                (modules/'.bin/playwright').is_file()):
            return True, ''
        if current == root: break
        current=current.parent
    return False, ('Playwright Test dependency not installed for this project; '
                   'Builder must set up executable project tests')
