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
    'with fresh test results via run_native_project_tests. The verification plan uses the test command that a Go, Rust, .NET, '
    'Android, Python, PHP, Ruby or JavaScript project already shows. Where it finds none, or the wrong one, '
    'define project-owned gaston-native-tests.json with native_unit and, for server behavior, native_integration checks '
    '({"version":1,"checks":{"native_unit":{"argv":[...],"reports":[...],"timeout_seconds":120}}}). '
    'reports are JUnit, TRX, Jest or RSpec files, or stdout:go, stdout:cargo or stdout:tap for tools that only print results. '
    'For React Native/Expo and native Android device acceptance define gaston-android-e2e.json '
    'with build_argv and a self-contained APK plus real Maestro flows. For stacks without '
    'a managed acceptance adapter, define exact required project-native checks and report any '
    'unavailable acceptance evidence rather than substituting unrelated Java, Flutter or browser '
    'tests. Do not install unrelated SDKs or change framework/dependency choices merely for Gaston. '
)

NODE_SERVERS = {'express','fastify','koa','@nestjs/core','@hapi/hapi','hono','restify'}
WEB_LIBRARIES = {'react-dom','react-native-web','next','vite','@angular/core','vue','svelte',
                 '@sveltejs/kit','astro','nuxt','@remix-run/react','@playwright/test','playwright'}
# Frameworks that serve pages without an index.html in the package itself.
PAGE_FRAMEWORKS = {'next','nuxt','astro','@sveltejs/kit','@remix-run/react','@angular/core'}
BROWSER_TEST_TOOLS = {'@playwright/test','playwright'}
PLAYWRIGHT_CONFIGS = ('playwright.config.ts', 'playwright.config.js', 'playwright.config.mjs',
                      'playwright.config.cjs', 'playwright.config.mts', 'playwright.config.cts')
SKIP = {'.git','.gaston','.agentic','.agents','.claude','.serena','.venv','venv','node_modules',
        'vendor','build','dist','target','.gradle','.dart_tool','.next','.expo','__pycache__',
        'Pods','coverage','.cache','.m2','.tox','.pytest_cache','examples','example','tests','test'}


# What package managers name the folders they unpack downloads into.
HOSTED_PACKAGE = re.compile(r'.+-\d+\.\d+\.\d+[-+.\w]*')
GIT_PACKAGE = re.compile(r'.+-[0-9a-f]{40}')
CACHE_TAG = b'Signature: 8a477f597d28d172789f06886806bc55'


def _has_child(folder, pattern, entry=''):
    try:
        return any(pattern.fullmatch(child.name) and (child/entry).exists() for child in folder.iterdir())
    except OSError:
        return False


def is_dependency_copy(here, dirs, files):
    """Whether this folder is a downloaded SDK or package cache, not project source.

    Decided by the layout those tools create, never by where a project keeps
    them. Git-ignored is deliberately not a sign: an outer repository often
    ignores the real application repositories below it.
    """
    here=Path(here)
    if 'pyvenv.cfg' in files or here.name=='site-packages':
        return True
    if 'CACHEDIR.TAG' in files:
        try:
            with (here/'CACHEDIR.TAG').open('rb') as tag:
                return tag.read(len(CACHE_TAG))==CACHE_TAG
        except OSError:
            return False
    if 'bin' in dirs and 'packages' in dirs:  # Flutter SDK
        return ((here/'packages/flutter/pubspec.yaml').is_file() and
                (here/'packages/flutter_tools/pubspec.yaml').is_file() and
                any((here/'bin'/name).is_file() for name in ('flutter','flutter.bat')))
    if 'platform-tools' in dirs and ('platforms' in dirs or 'build-tools' in dirs):  # Android SDK
        return (here/'platform-tools/source.properties').is_file()
    if here.name=='hosted':  # Pub cache: hosted/<server>/<package>-<version>
        return any(_has_child(here/server,HOSTED_PACKAGE,'pubspec.yaml') for server in dirs)
    if here.name=='git':  # Pub cache: git/<package>-<commit>
        return _has_child(here,GIT_PACKAGE,'.git')
    if here.name=='caches':  # Gradle user home
        return any(re.fullmatch(r'modules-\d+',name) for name in dirs)
    if here.name=='dists':
        return here.parent.name=='wrapper'
    if 'autoload.php' in files and 'composer' in dirs:  # Composer, whatever the folder is called
        return (here/'composer/installed.json').is_file()
    if here.name=='vendor' and 'modules.txt' in files:  # go mod vendor
        return (here.parent/'go.mod').is_file()
    if here.name=='bundle' and here.parent.name=='vendor':  # Bundler
        return 'ruby' in dirs
    if here.name=='Pods':  # CocoaPods
        return 'Manifest.lock' in files
    if here.name=='deps':  # Elixir's mix
        return (here.parent/'mix.exs').is_file()
    return here.name=='mod' and (here/'cache/download').is_dir()  # Go modules


def is_dependency_folder(here):
    """The same decision for a folder that no scan is visiting."""
    try:
        children=list(Path(here).iterdir())
    except OSError:
        return False
    return is_dependency_copy(here,{c.name for c in children if c.is_dir()},{c.name for c in children if c.is_file()})


def dependency_copy_above(root, relative, seen=None):
    """The copy that a workspace-relative folder is, or is inside; None otherwise.

    Callers that ask about many folders pass one dict as seen, so that shared
    parents are read once.
    """
    seen={} if seen is None else seen
    here=Path(root).resolve()
    for part in Path(relative).parts:
        here=here/part
        if here not in seen:
            seen[here]=is_dependency_folder(here)
        if seen[here]:
            return here
    return None


def in_dependency_copy(root, relative, seen=None):
    return dependency_copy_above(root,relative,seen) is not None


def read_text(path):
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 200_000:
            return ''
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return ''


def read_manifest(path):
    try:
        data=json.loads(read_text(path))
    except ValueError:
        return {}
    return data if isinstance(data,dict) else {}


def package(path):
    data = read_manifest(path)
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


# Flutter creates and builds these; web/ is only the page that loads the app.
FLUTTER_PLATFORMS = ('android','ios','linux','macos','web','windows')


def is_mobile_app(directory):
    """Whether android/ below this folder is generated and owned by a mobile framework."""
    return is_flutter(directory) or is_native(package(Path(directory)/'package.json')[0])


def is_web(deps,scripts):
    # React alone is also a React Native dependency. Explicit web markers still
    # allow universal Expo or a full-stack JS project to be both.
    return bool(deps & WEB_LIBRARIES or ('react' in deps and not is_native(deps))
                or 'test:e2e' in scripts and not is_native(deps) and not deps & NODE_SERVERS
                or 'web' in scripts and is_native(deps))


def is_component_library(data, entries):
    """Components that other applications import: there is no page to open in a browser."""
    peers=data.get('peerDependencies')
    return (isinstance(peers,dict) and not set(peers).isdisjoint({'react','vue','svelte','@angular/core'})
            and not package_names(data) & (PAGE_FRAMEWORKS | BROWSER_TEST_TOOLS)
            and entries.isdisjoint({'index.html','public','app','pages',*PLAYWRIGHT_CONFIGS}))


def package_names(data):
    return {name for key in ('dependencies','devDependencies') if isinstance(data.get(key),dict) for name in data[key]}


GRADLE_FILES = ('build.gradle','build.gradle.kts','settings.gradle','settings.gradle.kts')
ANDROID_BUILD = re.compile(r'com\.android\.(?:application|library|test|dynamic-feature|tools\.build)'
                           r'|plugins\.(?:com\.)?android|^\s*android\s*\{',re.I|re.M)
SERVER_BUILD = re.compile(r'org\.springframework\.boot|spring-?boot|ktor-?server|io\.ktor\.plugin|plugins\.ktor'
                          r'|quarkus|micronaut|helidon|dropwizard|vertx',re.I)


def _gradle_text(folder):
    return '\n'.join(read_text(folder/name) for name in GRADLE_FILES)


def is_android_build(folder, root):
    """Whether a Gradle folder belongs to an Android app rather than a Java backend.

    Android projects have several modules, and some hold only shared Kotlin
    code. A module follows the build around it unless it is a server itself.
    """
    here,root=Path(folder),Path(root)
    while here.is_relative_to(root):
        text=_gradle_text(here)
        if not any((here/name).is_file() for name in GRADLE_FILES):
            return False
        if SERVER_BUILD.search(text) and not ANDROID_BUILD.search(text):
            return False
        if ANDROID_BUILD.search(text):
            return True
        if any((here/name).is_file() for name in ('settings.gradle','settings.gradle.kts')):
            # The root build file can be nearly empty; its modules say what it builds.
            try:
                modules=[_gradle_text(child) for child in sorted(here.iterdir()) if child.is_dir() and not child.is_symlink()]
            except OSError:
                return False
            return any(map(ANDROID_BUILD.search,modules)) and not (here/'src').is_dir()
        here=here.parent
    return False


# Languages without a managed runner of their own. Their tests run through the
# command the project declares in gaston-native-tests.json.
TEST_CONTRACT='gaston-native-tests.json'
LANGUAGE_FILES = {'Go':{'go.mod'},'Rust':{'Cargo.toml'},'Elixir':{'mix.exs'},'C / C++':{'CMakeLists.txt','meson.build'},
                  'Swift / Apple':{'Package.swift'},'Ruby':{'Gemfile'}}
LANGUAGE_SUFFIXES = {'.NET':('.sln','.slnx','.csproj','.fsproj','.vbproj'),'Ruby':('.gemspec',),
                     'Swift / Apple':('.xcodeproj','.xcworkspace')}
# Each of these builds the packages below it, so they are not separate projects.
NESTED_WITH_PARENT = frozenset({'Rust','Elixir','C / C++','Swift / Apple','Ruby','.NET','Android'})


def languages(entries):
    return ({label for label,names in LANGUAGE_FILES.items() if names & entries} |
            {label for label,suffixes in LANGUAGE_SUFFIXES.items() if any(name.endswith(suffixes) for name in entries)})


def is_browser_suite(deps, scripts, entries):
    """A package that tests web pages but holds none.

    Ask this only below a web application: the package then belongs to that
    application. On its own, the same package is a project the developer keeps
    for its tests.
    """
    if not (deps & BROWSER_TEST_TOOLS or 'test:e2e' in scripts or not entries.isdisjoint(PLAYWRIGHT_CONFIGS)):
        return False
    if deps & PAGE_FRAMEWORKS or is_native(deps) or 'index.html' in entries:
        return False
    # Vue and React projects can keep their page in public/ or src/.
    return not (deps & (WEB_LIBRARIES-BROWSER_TEST_TOOLS | {'react'}) and entries & {'src','public','app','pages'})


def hosts_pages(deps, scripts, entries):
    """Whether a package is a web application itself, not only a browser test suite."""
    return 'index.html' in entries or is_web(deps-BROWSER_TEST_TOOLS,{k:v for k,v in scripts.items() if k!='test:e2e'})


def discover(root, *, max_depth=7, max_dirs=10000):
    root=Path(root).resolve()
    records=[]
    # Sets keep the cost of a folder independent of how many were found before it.
    covered_web=set()
    web_applications=set()
    generated_native=set()
    parents={}
    for index,(current,dirs,files) in enumerate(os.walk(root,topdown=True,followlinks=False)):
        if index>=max_dirs:
            break
        here=Path(current)
        depth=len(here.relative_to(root).parts)
        entries={name for name in (*dirs,*files) if not (here/name).is_symlink()}
        dirs[:]=sorted(d for d in dirs if d not in SKIP and not (here/d).is_symlink()) if depth<max_depth else []
        if here in generated_native or here!=root and is_dependency_copy(here,dirs,files):
            dirs[:]=[]
            continue
        names={name for name in files if not (here/name).is_symlink()}
        labels=set()
        if 'package.json' in names:
            deps,scripts=package(here/'package.json')
            web=(is_web(deps,scripts) and not is_component_library(read_manifest(here/'package.json'),entries))
            if web and is_browser_suite(deps,scripts,entries) and not web_applications.isdisjoint(here.parents):
                web=False
            elif web and hosts_pages(deps,scripts,entries):
                web_applications.add(here)
            if is_native(deps):
                labels.add('Expo' if 'expo' in deps else 'React Native')
                generated_native.update((here/'android',here/'ios'))
            if deps & NODE_SERVERS:
                labels.add('Node.js backend')
            elif not is_native(deps) and not web and not (is_web(deps,scripts) and is_browser_suite(deps,scripts,entries)):
                labels.add('JavaScript / TypeScript package')
            if web:
                labels.add('Web frontend / full stack')
        if 'pubspec.yaml' in names and re.search(r'(?m)^\s*sdk\s*:\s*flutter\s*(?:#.*)?$|^flutter\s*:',read_text(here/'pubspec.yaml')):
            labels.add('Flutter')
            generated_native.update(here/name for name in FLUTTER_PLATFORMS)
        if names & {'pom.xml','build.gradle','build.gradle.kts'}:
            labels.add('Android' if 'pom.xml' not in names and is_android_build(here,root) else 'Java / JVM')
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
        # public/index.php is the entry point of the application around it.
        if ('composer.json' in names or 'artisan' in names or 'index.php' in names and
                not any(parents.get(p,set()) & {'PHP','Laravel','Symfony'} for p in here.parents)):
            composer=read_text(here/'composer.json')
            labels.add('Laravel' if 'artisan' in names or '"laravel/framework"' in composer
                        else 'Symfony' if '"symfony/framework-bundle"' in composer else 'PHP')
        if 'index.html' in names and here not in covered_web and covered_web.isdisjoint(here.parents):
            if not labels:
                labels.add('Static website')
        found=languages(entries)
        if labels and not entries & {'config.ru','Rakefile'}:
            found.discard('Ruby')  # A Gemfile beside an app usually only installs its release tools.
        labels|=found
        if 'pubspec.yaml' in names and 'Flutter' not in labels and not any('Flutter' in parents.get(p,()) for p in here.parents):
            labels.add('Dart')
        labels-={label for label in labels & NESTED_WITH_PARENT if any(label in parents.get(p,()) for p in here.parents)}
        if TEST_CONTRACT in names and not labels:
            labels.add('Project tests')
        if labels:
            parents[here]=labels
            if 'Static website' in labels:
                web_applications.add(here)
        if labels & {'Web frontend / full stack','Static website'}:
            covered_web.add(here)
        if labels:
            records.append({'path':here.relative_to(root).as_posix(),'technologies':sorted(labels)})
    return records
