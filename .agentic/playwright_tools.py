"""Optional, explicitly approved Playwright MCP + Playwright Test bootstrap.

Playwright MCP enables interactive AI browser inspection. Playwright Test runs
repeatable tests. Neither establishes that a project has a test suite. All
installations require one category-level approval; previously ready toolsets are skipped.
"""
from __future__ import annotations
from project_layout import project_root, project_state, project_state_name, runtime_script, runtime_manifest, central_mode

import json
import os
import sys
from pathlib import Path
import re
import shutil
import subprocess
from setup_i18n import CURRENT_LANGUAGE


def speak(english: str, french: str) -> str:
    return french if CURRENT_LANGUAGE.get() == 'fr' else english


HARNESS = Path(project_state_name()) / 'local/playwright-tests'
MCP_HARNESS = Path(project_state_name()) / 'local/playwright-mcp'


def node_major():
    if not shutil.which('node'):
        return None
    try:
        p=subprocess.run(['node','--version'], capture_output=True, text=True,
                         timeout=10, check=False)
        match=re.match(r'v?(\d+)',p.stdout.strip())
        return int(match.group(1)) if p.returncode==0 and match else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def test_workspace(root: Path) -> Path:
    """Reuse a configured existing web test workspace before creating a new one.

    Search bounded, conventional locations only: never scan application node_modules.
    An application setup must have both Playwright Test installed and an actual
    Playwright configuration to be treated as ready.
    """
    import workspace_checks
    root=Path(root).resolve()
    local=root/HARNESS
    if (local/'node_modules/@playwright/test/package.json').is_file():
        return local
    for relative in ('.','frontend','web','client','app','apps/web','apps/frontend'):
        folder=(root/relative).resolve()
        if not folder.is_relative_to(root):
            continue
        if workspace_checks.installed_package(root,folder,'@playwright/test/package.json') is None:
            continue
        if any((folder/('playwright.config.'+ext)).is_file()
               for ext in ('js','cjs','mjs','ts','mts','cts')):
            return folder
    for relative in workspace_checks.browser_test_folders(root):
        folder=(root/relative).resolve()
        if workspace_checks.installed_package(root,folder,'@playwright/test/package.json'):return folder
    return local


def package_manifest(root: Path) -> Path | None:
    """package.json of the Playwright Test that the selected workspace runs."""
    import workspace_checks
    return workspace_checks.installed_package(root,test_workspace(root),'@playwright/test/package.json')


def package_installed(root: Path) -> bool:
    return package_manifest(root) is not None


def test_files(root: Path) -> list[Path]:
    folder=test_workspace(root)
    if not folder.is_dir():
        return []
    locations=[folder/'tests'] if folder == Path(root).resolve()/HARNESS else [folder/'tests',folder/'e2e',folder/'playwright']
    results=[]
    for location in locations:
        if location.is_dir():
            results.extend(f for f in location.rglob('*') if f.is_file() and
                           re.search(r'\.(spec|test)\.(js|mjs|cjs|ts|mts|cts)$',f.name))
    return sorted(set(results))


def browser_gate(root: Path) -> dict | None:
    """Only genuine test files become a gate, using the owning workspace."""
    files=test_files(root)
    if not files:
        return None
    folder=test_workspace(root)
    return {'name':'web_e2e', 'cwd':str(folder.relative_to(Path(root).resolve())),
            'command':['npm','exec','--','playwright','test'],
            'timeout_seconds':1200}


def chromium_installed(root: Path) -> bool:
    """Check the executable selected by the existing/new test workspace."""
    folder=test_workspace(root)
    if not package_installed(root) or not shutil.which('node'):
        return False
    try:
        result = subprocess.run(
            ['node', '-e', "console.log(require('@playwright/test').chromium.executablePath())"],
            cwd=folder, capture_output=True, text=True, timeout=12, check=False)
        if result.returncode:
            return False
        return Path(result.stdout.strip()).is_file()
    except (OSError, subprocess.TimeoutExpired):
        return False


def desktop_display_available() -> bool:
    return os.name=='nt' or sys.platform=='darwin' or bool(os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY'))


def desktop_display_environment() -> dict:
    """Only forward display transport to explicitly headed local processes."""
    return {key:os.environ[key] for key in ('DISPLAY','WAYLAND_DISPLAY','XAUTHORITY','XDG_RUNTIME_DIR')
            if os.environ.get(key)}


def local_mcp_command(root: Path):
    """Use the private installed package's declared executable, without npm."""
    node=shutil.which('node')
    root=Path(root).resolve()
    package=root/MCP_HARNESS/'node_modules/@playwright/mcp'
    try:
        if not node or not package.resolve().is_relative_to(root):return None
        metadata=json.loads((package/'package.json').read_text(encoding='utf8'))
        entry=metadata.get('bin')
        if isinstance(entry,dict):entry=entry.get('playwright-mcp')
        if not isinstance(entry,str) or Path(entry).is_absolute():return None
        target=(package/entry).resolve()
        if not target.is_relative_to(package.resolve()) or not target.is_file():return None
        return [node,str(target)]
    except (OSError,ValueError,TypeError,AttributeError):return None


def setup_readiness(root: Path) -> dict[str, bool]:
    """Check the same private MCP used by enrolled Leads, not provider registrations."""
    return {
        'Node.js 20+': (node_major() or 0) >= 20,
        'npm': bool(shutil.which('npm')),
        'npx': bool(shutil.which('npx')),
        'Playwright Test': package_installed(root),
        'Playwright Chromium': chromium_installed(root),
        'Private Lead Playwright MCP': bool(local_mcp_command(root)),
    }


def environment_ready(root: Path, active_agents=()) -> bool:
    """Only skip when Test, Chromium, and Lead MCP are all ready."""
    return all(setup_readiness(root).values())


def describe(root: Path, active_agents: tuple[str,...]):
    node=node_major()
    print(speak('  Node.js:', '  Node.js :'), f'v{node}' if node else speak('missing', 'absent'),
          speak('(20+ needed for Playwright MCP)', '(20+ requis pour Playwright MCP)'))
    print('  npm:', speak('available','disponible') if shutil.which('npm') else speak('missing','absent'))
    print('  Playwright Test:', speak('installed','installé') if package_installed(root) else speak('not installed','non installé'))
    print(speak('  Executable Playwright tests:', '  Tests Playwright exécutables :'), len(test_files(root)))
    print(speak('  Private Lead Playwright MCP:', '  MCP Playwright privé du Lead :'), speak('installed','installé') if local_mcp_command(root) else speak('not installed','non installé'))


def configure(root: Path, *, active_agents=(), interactive=True,
              allow_test_setup=True, allow_browser_download=True, approved=False):
    """Perform a single category-approved setup. No nested yes/no prompts."""
    from setup_wizard import visible_run
    root=Path(root).resolve()
    active_agents=tuple(a for a in active_agents if a in ('codex','claude'))
    from terminal_ui import section, result as display_result
    section(speak('Playwright web testing', 'Tests web Playwright'))
    describe(root, active_agents)
    if not interactive or not approved or environment_ready(root, active_agents):
        return
    version=node_major()
    if version is None or version < 20 or not shutil.which('npx') or not shutil.which('npm'):
        print(speak('  Node.js 20+, npm and npx must be installed before web E2E setup can finish.',
                    '  Node.js 20+, npm et npx sont nécessaires pour terminer la configuration web E2E.'))
        return
    # Both providers use the same private MCP; install only during approved setup.
    if allow_test_setup and not local_mcp_command(root):
        # Keep MCP's Playwright dependency version separate from Playwright Test.
        # Direct Node execution needs no npm bin links, preserving safe uninstall.
        folder=root/MCP_HARNESS
        folder.mkdir(parents=True,exist_ok=True)
        package=folder/'package.json'
        if not package.exists():
            package.write_text(json.dumps({'name':'gaston-agentic-browser-mcp','private':True},indent=2)+'\n')
        result=visible_run(['npm','install','--save-exact','--no-bin-links','--no-audit','--no-fund','@playwright/mcp'],
                           label='Install private Playwright MCP',timeout=600,cwd=folder)
        if result.returncode or not local_mcp_command(root):
            print(speak('  Private Playwright MCP unavailable; browser setup is incomplete.',
                        '  MCP Playwright privé indisponible ; configuration incomplète.'))
    if allow_test_setup and not package_installed(root):
        folder=root/HARNESS
        folder.mkdir(parents=True,exist_ok=True)
        package=folder/'package.json'
        if not package.exists():
            package.write_text(json.dumps({'name':'gaston-agentic-browser-tests','private':True,
                                           'type':'module','scripts':{'test':'playwright test'}},indent=2)+'\n')
        (folder/'tests').mkdir(exist_ok=True)
        config=folder/'playwright.config.mjs'
        if not config.exists():
            config.write_text("import { defineConfig } from '@playwright/test';\n"
                              "export default defineConfig({\n"
                              "  testDir: './tests',\n"
                              "  reporter: [['list']],\n"
                              "  use: { baseURL: process.env.PLAYWRIGHT_BASE_URL || 'http://127.0.0.1:3000', trace: 'retain-on-failure' },\n"
                              "});\n",encoding='utf-8')
        result=visible_run(['npm','install','--save-dev','--no-audit','--no-fund','@playwright/test'],
                           label='Install Playwright Test',timeout=600,cwd=folder)
        if result.returncode or not package_installed(root):
            print(speak('  Playwright Test is not installed; rerun ./dev init after fixing the prerequisites.',
                        '  Playwright Test est absent ; relancez ./dev init après correction des prérequis.'))
            return
    if allow_browser_download and package_installed(root) and not chromium_installed(root):
        folder=test_workspace(root)
        result=visible_run(['npm','exec','--','playwright','install','chromium'],
                           label='Install Chromium for Playwright',timeout=900,cwd=folder)
        if result.returncode or not chromium_installed(root):
            print(speak('  Chromium installation could not be verified; browser tests are not ready.',
                        '  Installation de Chromium non vérifiée ; tests navigateur non prêts.'))
    display_result(speak('Web E2E tools configured', 'Outils web E2E configurés') if environment_ready(root, active_agents)
           else speak('Web E2E setup incomplete', 'Configuration web E2E incomplète'),
           'OK' if environment_ready(root, active_agents) else 'WARNING', indent=4)


def run_tests(root: Path) -> int:
    root=Path(root).resolve()
    if not package_installed(root):
        print('Playwright Test is unavailable. Ask the Engineering Lead to configure missing test prerequisites, or rerun ./dev init.')
        return 2
    specs=test_files(root)
    if not specs:
        print('No Playwright test specs found. Add real tests under .agentic/local/playwright-tests/tests/.')
        return 2
    try:
        p=subprocess.run(['npm','exec','--','playwright','test'],cwd=test_workspace(root),
                         timeout=1200,check=False)
    except (OSError,subprocess.TimeoutExpired) as exc:
        print('Playwright Test could not complete:',exc)
        return 2
    return p.returncode
