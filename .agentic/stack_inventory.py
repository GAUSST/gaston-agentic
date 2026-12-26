"""Bounded, read-only product/technology discovery; not a test adapter registry."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re

GUIDANCE = (
    'Gaston supports mixed and initially empty workspaces. Inspect actual project manifests, '
    'dependencies and native test scripts before choosing tooling. React Native/Expo is mobile, '
    'not automatically Flutter or a browser app; JavaScript is not automatically frontend; '
    'Python and PHP projects are not automatically Java backends. Use existing native runners '
    'with fresh JUnit XML via run_native_project_tests. For React Native, Node.js, Python and PHP, '
    'define project-owned gaston-native-tests.json with native_unit and, for server behavior, native_integration checks '
    '(exact argv, report paths, timeout). For React Native/Expo Android device acceptance define gaston-android-e2e.json '
    'with build_argv and a self-contained APK plus real Maestro flows. For stacks without '
    'a managed acceptance adapter, define exact required project-native checks and report any '
    'unavailable acceptance evidence rather than substituting unrelated Java, Flutter or browser '
    'tests. Do not install unrelated SDKs or change framework/dependency choices merely for Gaston. '
)

NODE_SERVERS = {'express','fastify','koa','@nestjs/core','@hapi/hapi','hono','restify'}
WEB_LIBRARIES = {'react-dom','react-native-web','next','vite','@angular/core','vue','svelte',
                 '@sveltejs/kit','astro','nuxt','@remix-run/react','@playwright/test','playwright'}
SKIP = {'.git','.gaston','.agentic','.agents','.claude','.serena','.venv','venv','node_modules',
        'vendor','build','dist','target','.gradle','.dart_tool','.next','.expo','__pycache__',
        'Pods','coverage','.cache','.m2','.tox','.pytest_cache','examples','example','tests','test'}


def read_text(path):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 200_000:
            return ''
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return ''


def package(path):
    try:
        data = json.loads(read_text(path))
    except ValueError:
        data = {}
    if not isinstance(data,dict):
        data = {}
    deps = set()
    for key in ('dependencies','devDependencies','peerDependencies'):
        if isinstance(data.get(key),dict):
            deps.update(data[key])
    scripts = data.get('scripts')
    return deps, scripts if isinstance(scripts,dict) else {}


def is_native(deps):
    return bool(deps & {'react-native','expo'})


def is_flutter(directory):
    """A Flutter application or package, not any Dart project."""
    pubspec=read_text(Path(directory)/'pubspec.yaml')[:32768]
    return bool(re.search(r'(?m)^\s*sdk\s*:\s*flutter\s*(?:#.*)?$',pubspec) or re.search(r'(?m)^flutter\s*:',pubspec))


def is_mobile_app(directory):
    """Whether android/ below this folder is generated and owned by a mobile framework."""
    return is_flutter(directory) or is_native(package(Path(directory)/'package.json')[0])


def is_web(deps,scripts):
    # React alone is also a React Native dependency. Explicit web markers still
    # allow universal Expo or a full-stack JS project to be both.
    return bool(deps & WEB_LIBRARIES or ('react' in deps and not is_native(deps))
                or 'test:e2e' in scripts and not is_native(deps) and not deps & NODE_SERVERS
                or 'web' in scripts and is_native(deps))


def discover(root, *, max_depth=7, max_dirs=10000):
    root=Path(root).resolve()
    records=[]
    covered_web=[]
    native_roots=[]
    flutter_roots=[]
    ignored_native=lambda here, owner: here.is_relative_to(owner/'android') or here.is_relative_to(owner/'ios')
    for index,(current,dirs,files) in enumerate(os.walk(root,topdown=True,followlinks=False)):
        if index>=max_dirs:
            break
        here=Path(current)
        depth=len(here.relative_to(root).parts)
        dirs[:]=sorted(d for d in dirs if d not in SKIP and not (here/d).is_symlink()) if depth<max_depth else []
        if any(ignored_native(here,p) for p in native_roots+flutter_roots):
            dirs[:]=[]
            continue
        names={name for name in files if not (here/name).is_symlink()}
        labels=set()
        if 'package.json' in names:
            deps,scripts=package(here/'package.json')
            if is_native(deps):
                labels.add('Expo' if 'expo' in deps else 'React Native')
                native_roots.append(here)
            if deps & NODE_SERVERS:
                labels.add('Node.js backend')
            elif not is_native(deps) and not is_web(deps,scripts):
                labels.add('JavaScript / TypeScript package')
            if is_web(deps,scripts):
                labels.add('Web frontend / full stack')
        if 'pubspec.yaml' in names and re.search(r'(?m)^\s*sdk\s*:\s*flutter\s*(?:#.*)?$|^flutter\s*:',read_text(here/'pubspec.yaml')):
            labels.add('Flutter')
            flutter_roots.append(here)
        if names & {'pom.xml','build.gradle','build.gradle.kts'}:
            labels.add('Java / JVM')
        if names & {'manage.py','pyproject.toml','requirements.txt','Pipfile','setup.py','setup.cfg'}:
            manifest='\n'.join(read_text(here/name) for name in ('pyproject.toml','requirements.txt','Pipfile'))
            if 'manage.py' in names or re.search(r'(?i)\bdjango\b',manifest):
                labels.add('Django')
            elif re.search(r'(?i)\bfastapi\b',manifest):
                labels.add('FastAPI')
            elif re.search(r'(?i)\bflask\b',manifest):
                labels.add('Flask')
            else:
                labels.add('Python')
        if 'composer.json' in names or 'artisan' in names or 'index.php' in names:
            composer=read_text(here/'composer.json')
            labels.add('Laravel' if 'artisan' in names or '"laravel/framework"' in composer
                        else 'Symfony' if '"symfony/framework-bundle"' in composer else 'PHP')
        if 'index.html' in names and not any(here.is_relative_to(path) for path in covered_web):
            if not labels:
                labels.add('Static website')
        if labels & {'Web frontend / full stack','Static website'}:
            covered_web.append(here)
        if labels:
            records.append({'path':here.relative_to(root).as_posix(),'technologies':sorted(labels)})
    return records
