"""Git tracking for a workspace with one repository or several nested repositories.

The coordinator can live above the application repositories. Only Git repositories
inside the configured workspace are used for safety checks and review evidence.
"""
from __future__ import annotations

import difflib
import contextlib
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from stack_inventory import dependency_copy_above, in_dependency_copy, is_dependency_copy, is_dependency_folder

EXCLUDED = {'.git', '.agentic', '.gaston', '.claude', '.agents', '.codex', '.ssh', '.env', '.dart_tool', 'node_modules',
            'build', 'dist', '.gradle', '.idea', 'target', '.venv', 'venv'}
# Written by running tests or a development server. Only untracked entries are
# ignored: the same names stay visible once a project has chosen to commit them.
UNTRACKED_CACHES = {'__pycache__', '.pytest_cache', '.mypy_cache', '.ruff_cache', '.hypothesis',
                    '.nyc_output', '.next', '.nuxt', '.svelte-kit', '.angular', '.turbo',
                    '.parcel-cache', 'playwright-report', 'test-results',
                    '.cxx', '.kotlin', '.externalNativeBuild', '.phpunit.cache'}
# Build output, unless a file inside is of a kind that builds do not emit there:
# app/build/page.tsx is a route and internal/build/plan.go a package.
OUTPUT_FOLDERS = {'build', 'dist', 'target'}
HANDWRITTEN = {'.ts', '.tsx', '.jsx', '.vue', '.svelte', '.dart', '.go', '.rb', '.php', '.swift'}
INLINE_UNTRACKED_BYTES = 15 * 1024 * 1024
# Environment settings that make Git work on something other than the given folder.
GIT_REDIRECTS = ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_COMMON_DIR', 'GIT_INDEX_FILE',
                 'GIT_OBJECT_DIRECTORY', 'GIT_ALTERNATE_OBJECT_DIRECTORIES',
                 'GIT_NAMESPACE', 'GIT_CONFIG_PARAMETERS', 'GIT_CONFIG_COUNT',
                 'GIT_TEMPLATE_DIR', 'GIT_QUARANTINE_PATH')
_LARGE_DIGESTS: dict[tuple, str] = {}


def private_environment_path(relative: str | os.PathLike) -> bool:
    """Only an exact leaf .env.example is ordinary placeholder source."""
    parts=os.fspath(relative).replace('\\','/').split('/')
    return any(part.casefold().startswith('.env') and
               (i!=len(parts)-1 or part.casefold()!='.env.example')
               for i,part in enumerate(parts))


def is_excluded_path(relative: str | os.PathLike) -> bool:
    """Whether a workspace-relative Git path belongs to private/tool or generated state."""
    value = os.fspath(relative).replace('\\', '/')
    reserved = EXCLUDED.intersection(value.split('/'))
    return private_environment_path(value) or bool(reserved - OUTPUT_FOLDERS) or (
        bool(reserved) and not is_handwritten(value))


def is_handwritten(relative: str | os.PathLike) -> bool:
    """Source by its own type, wherever it is stored. Generated .d.ts files are not."""
    name = os.fspath(relative).replace('\\', '/').rsplit('/', 1)[-1]
    return name not in EXCLUDED and Path(name).suffix in HANDWRITTEN and not name.endswith('.d.ts')


def is_untracked_noise(relative: str | os.PathLike) -> bool:
    """Whether an untracked path is private, generated, or a tool cache."""
    return is_excluded_path(relative) or bool(
        UNTRACKED_CACHES.intersection(os.fspath(relative).replace('\\', '/').split('/')))


def _output_folder_pathspecs(repo: Path) -> list[str] | None:
    """Exclusions that keep handwritten source visible; None when there is none.

    Git cannot re-include a path below an exclusion, so the folders that hold
    source are described by what to leave out of them.
    """
    inside = [f':(glob)**/{name}/**' for name in sorted(OUTPUT_FOLDERS)]
    listed = _run(['ls-files', '-z', '--cached', '--others', '--exclude-standard', '--', *inside], cwd=repo)
    removed = _run(['diff', '--cached', '--no-renames', '--name-only', '-z', 'HEAD', '--', *inside], cwd=repo)
    names = {os.fsdecode(name) for result in (listed, removed) if result is not None and not result.returncode
             for name in result.stdout.split(b'\0') if name}
    if not any(not is_excluded_path(name) for name in names):
        return None
    folders: dict[str, set[str]] = {}
    for name in names:
        parts = name.split('/')
        first = next(i for i, part in enumerate(parts) if part in OUTPUT_FOLDERS)
        folders.setdefault('/'.join(parts[:first+1]), set()).add(name)
    specs = set()
    for folder, files in folders.items():
        generated = {name for name in files if is_excluded_path(name)}
        if generated == files:
            specs.add(':(exclude,literal)' + folder)
            continue
        escaped = ''.join('\\' + ch if ch in '*?[]\\' else ch for ch in folder)
        for name in generated:
            suffix = '.d.ts' if name.endswith('.d.ts') else Path(name).suffix
            if suffix and suffix not in HANDWRITTEN and not set(suffix) & set('*?[]\\'):
                specs.add(f':(exclude,glob){escaped}/**/*{suffix}')
            else:
                specs.add(':(exclude,literal)' + name)
    return sorted(specs)


def git_exclusion_pathspecs(repo: Path) -> list[str]:
    """Git pathspecs excluding reserved directories and private state at every depth."""
    # Git exclusion pathspecs always win over inclusions. Match the complement
    # of the exact placeholder filename instead of excluding all .env* files.
    example='.env.example'
    private_names=[example[:i] for i in range(4,len(example))]
    private_names += [example[:i]+'[!'+example[i]+']*' for i in range(4,len(example))]
    private_names += [example+'?*']
    env_patterns=[pattern for name in private_names for pattern in
                  (f':(exclude,glob,icase)**/{name}', f':(exclude,glob,icase)**/{name}/**')]
    outputs = _output_folder_pathspecs(repo)
    return [pattern for name in sorted(EXCLUDED - (OUTPUT_FOLDERS if outputs is not None else set()))
            for pattern in (f':(exclude,glob)**/{name}', f':(exclude,glob)**/{name}/**')] + (outputs or []) + env_patterns + [
                ':(exclude,glob,icase)**/.env.example/**']


def _run(args, *, cwd: Path, timeout=30, **options):
    try:
        return subprocess.run(['git', *args], cwd=cwd, capture_output=True,
                              check=False, timeout=timeout, **options)
    except (OSError, subprocess.TimeoutExpired):
        return None


@contextlib.contextmanager
def _rules_only_git(root: Path):
    """Let Git interpret .gitignore files in a folder that is not a repository.

    Git insists on some repository, so it gets an empty temporary one outside
    the project. Nothing is written to the project, and the developer's own
    global ignore list is left out so that every machine sees the same files.
    """
    env = {key: value for key, value in os.environ.items() if key not in GIT_REDIRECTS}
    with tempfile.TemporaryDirectory(prefix='gaston-rules-') as scratch:
        made = _run(['init', '-q', '--bare', '--template=', scratch], cwd=root, env=env)
        if made is None or made.returncode:
            yield None
            return

        def run(args, **options):
            return _run(['--git-dir='+scratch, '--work-tree='+str(root), '-c', 'core.excludesFile='+scratch+'/none',
                         '-c', 'core.quotePath=false', *args], cwd=root, env=env, **options)
        yield run


def ignored_entries(root: Path, unborn=()) -> set[Path]:
    """Files and folders that a project outside Git ignores through its .gitignore files.

    An ignored folder is returned as one entry. A failure returns fewer entries:
    the review then sees more files than needed, never fewer.
    """
    root = Path(root).resolve()
    if shutil.which('git') is None:
        return set()
    # These are never evidence, so Git does not need to look inside them.
    skipped = [f'--exclude={name}/' for name in sorted((EXCLUDED | UNTRACKED_CACHES) - OUTPUT_FOLDERS)]
    listing = ['ls-files', '--others', '--ignored', '--exclude-per-directory=.gitignore', '--directory', '-z', *skipped]
    found = set()

    def collect(base, result):
        if result is not None and not result.returncode:
            found.update(base/os.fsdecode(name).rstrip('/') for name in result.stdout.split(b'\0') if name)
    with _rules_only_git(root) as run:
        if run:
            collect(root, run(listing))
    for repo in unborn:
        collect(repo, _run(listing, cwd=repo))
    # The rules of an outer folder never decide about a repository below it.
    return {path for path in found if not any(repo.is_relative_to(path) for repo in unborn)}


def ignored_names(root: Path, names) -> set[str]:
    """Which of these workspace-relative paths the project's ignore rules cover.

    Files that are committed, or were in the first snapshot of a project
    without Git, count as chosen by the project even if a rule covers them.
    """
    root = Path(root).resolve()
    groups: dict[Path | None, list[str]] = {}
    for name in names:
        path = root/name
        if path == root or path.parent.resolve() != path.parent:
            continue  # Git does not look through links either.
        folder = path.parent
        while folder != root and not folder.is_dir():
            folder = folder.parent
        groups.setdefault(_nearest_git_folder(folder, root), []).append(name)
    if not groups or shutil.which('git') is None:
        return set()
    ignored = set()

    def ask(base, members, run):
        by_path = {(root/name).relative_to(base).as_posix(): name for name in members if root/name != base}
        if not by_path:
            return
        result = run(['check-ignore', '--stdin', '-z'], input=b'\0'.join(map(os.fsencode, by_path)))
        if result is not None and result.returncode == 0:
            ignored.update(by_path[item] for raw in result.stdout.split(b'\0') if raw
                           and (item := os.fsdecode(raw)) in by_path)
    for repo, members in groups.items():
        if repo is not None:
            ask(repo, members, lambda args, repo=repo, **options: _run(args, cwd=repo, **options))
            continue
        with _rules_only_git(root) as run:
            if run:
                ask(root, members, run)
        import workspace_snapshot as snapshot
        try:
            ignored -= set(snapshot.load(root)) if snapshot.enrolled(root) else set()
        except ValueError:
            pass
    return ignored


def _holds_committed_files(folder: Path, root: Path) -> bool:
    repo = _nearest_git_folder(folder, root)
    if repo is None or folder == repo:
        return False
    result = _run(['ls-files', '-z', '--', ':(literal)'+folder.relative_to(repo).as_posix()], cwd=repo)
    return bool(result is not None and not result.returncode and result.stdout)


def installed_packages(root: Path, names) -> set[str]:
    """Which of these paths belong to downloaded packages that the project does not commit."""
    root = Path(root).resolve()
    seen: dict[Path, bool] = {}
    committed: dict[Path, bool] = {}
    found = set()
    for name in names:
        copy = dependency_copy_above(root, Path(name).parent, seen)
        if copy is None:
            continue
        if copy not in committed:
            committed[copy] = _holds_committed_files(copy, root)
        if not committed[copy]:
            found.add(name)
    return found


def not_project_work(root: Path, names) -> set[str]:
    """Paths that nobody writes or reviews: installed packages and what the project ignores."""
    names = {name for name in names if isinstance(name, str) and name and not Path(name).is_absolute()
             and '..' not in Path(name).parts}
    return installed_packages(root, names) | ignored_names(root, names)


def written_in_output_folder(root: Path, names, *, need_rules=False) -> set[str]:
    """Source that a project keeps in a folder with a name usually used for build output.

    A name cannot settle this for .js or .mjs files, which builds also emit.
    It counts when somebody states that they wrote the file and the project
    does not ignore it. need_rules also asks for a .gitignore to rely on.
    """
    from code_quality import is_source
    root = Path(root).resolve()
    names = {name for name in names if isinstance(name, str) and is_excluded_path(name) and is_source(name)
             and not name.endswith('.d.ts') and not private_environment_path(name)
             and not EXCLUDED.intersection(name.split('/')) - OUTPUT_FOLDERS
             and not Path(name).is_absolute() and '..' not in name.split('/')
             and not (root/name).is_symlink()
             and (not need_rules or any((parent/'.gitignore').is_file() for parent in (root/name).parents
                                        if parent.is_relative_to(root)))}
    return names - not_project_work(root, names) if names else set()


def _stated_sources_file(root: Path) -> Path:
    from project_layout import project_state
    return project_state(root)/'local'/'output-folder-sources.json'


def stated_sources(root: Path) -> set[str]:
    """Source in output folders that somebody said they wrote, and the project does not ignore."""
    from task_runtime import read_record
    root = Path(root).resolve()
    path = _stated_sources_file(root)
    if not path.is_file():
        return set()
    names = read_record(path).get('files')
    names = {name for name in names if isinstance(name, str)} if isinstance(names, list) else set()
    return names - not_project_work(root, names) if names else set()


def remember_stated_sources(root: Path, names, *, need_rules=False, unchanged=False) -> set[str]:
    """Follow these files like other source from now on. Returns the ones that qualify.

    A folder counts as named only if it is, or lies in, an output folder.
    unchanged says that nobody edited them yet, so that a project without Git
    can take their current content as the state before the work.
    """
    from orchestration import mutation_guard, put
    from task_runtime import read_record
    root = Path(root).resolve()
    stated = set()
    for name in names:
        if not isinstance(name, str) or not OUTPUT_FOLDERS.intersection(name.split('/')):
            continue
        folder = root/name
        if not folder.is_dir() or folder.is_symlink():
            stated.add(name)
            continue
        for current, dirs, files in os.walk(folder, followlinks=False):
            here = Path(current).relative_to(root)
            dirs[:] = [d for d in dirs if not is_untracked_noise(d) or d in OUTPUT_FOLDERS]
            stated.update((here/file).as_posix() for file in files)
    found = written_in_output_folder(root, stated, need_rules=need_rules)
    path = _stated_sources_file(root)
    if not found or path.is_symlink():
        return found
    with mutation_guard(root):
        saved = read_record(path).get('files')
        saved = {name for name in saved if isinstance(name, str)} if isinstance(saved, list) else set()
        if found - saved:
            if unchanged:
                import workspace_snapshot as snapshot
                snapshot.adopt(root, found - saved)
            put(path, {'files': sorted(saved | found)})
    return found


def _stated_changes(root: Path, repo: Path) -> list[Path]:
    """Stated sources of a repository that differ from its last commit."""
    names = [(root/name).relative_to(repo).as_posix() for name in stated_sources(root)
             if (root/name).is_relative_to(repo) and _nearest_git_folder((root/name).parent, root) == repo]
    if not names:
        return []
    specs = [':(literal)'+name for name in sorted(names)]
    changed = _run(['diff', '--no-renames', '--name-only', '-z', 'HEAD', '--', *specs], cwd=repo)
    new = _run(['ls-files', '--others', '--exclude-standard', '-z', '--', *specs], cwd=repo)
    if any(result is None or result.returncode for result in (changed, new)):
        raise ValueError(f'Cannot inspect Git changes in {repo}')
    return sorted({repo/os.fsdecode(name) for result in (changed, new) for name in result.stdout.split(b'\0') if name})


def same_content_as_before(root: Path, before: dict[str, str], after: dict[str, str]) -> dict[str, str]:
    """Forget earlier entries that are only out of view now, for example newly ignored.

    Without this, adding a .gitignore would look like a change to every file it covers.
    """
    root = Path(root).resolve()

    def unchanged(name, value):
        path = root/name
        try:
            return (entry_digest(path, root) if os.path.lexists(path) else 'deleted') == value
        except OSError:
            return False
    return {name: value for name, value in before.items() if name in after or not unchanged(name, value)}


def _nearest_git_folder(folder: Path, root: Path) -> Path | None:
    while not (folder / '.git').exists():
        if folder == root:
            return None
        folder = folder.parent
    return folder


def repositories(root: Path, project: dict | None = None) -> list[Path]:
    """Discover Git roots within workspace; respects configured source directories.

    Also discovers top-level and second-level nested repositories, such as
    backend/ and services/payments/. Never traverses outside the workspace.
    A downloaded SDK is often a Git clone; it is not one of the project's
    repositories unless the developer selected it as the main application.
    """
    root = Path(root).resolve()
    if shutil.which('git') is None:
        return []
    project = project or {}
    candidates = [root]
    for name in ('java_root', 'flutter_root'):
        value = project.get(name)
        if isinstance(value, str) and value and value != '-':
            candidate = (root / value).resolve()
            if candidate.is_relative_to(root) and candidate.is_dir():
                candidates.append(candidate)
    selected = {_nearest_git_folder(candidate, root) for candidate in candidates}
    # Include later-added nested project repos (e.g. apps/mobile, services/api).
    # Config is refreshed before work and contains paths discovered at task time.
    for group in (project.get('discovered_roots') or {}).values():
        if not isinstance(group, list):
            continue
        for relative in group:
            if not isinstance(relative, str):
                continue
            candidate = (root / relative).resolve()
            if candidate.is_relative_to(root) and candidate.is_dir():
                candidates.append(candidate)
    # Scan nested roots such as apps/mobile/android/ and services/api/backend/.
    # Only probe folders containing .git or configured source roots; never run
    # an expensive git command for every unrelated source directory.
    for current, dirs, files in os.walk(root, followlinks=False):
        here = Path(current)
        depth = len(here.relative_to(root).parts)
        if here != root and is_dependency_copy(here, dirs, files):
            dirs[:] = []
            continue
        if depth > 7:
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if d not in EXCLUDED and not d.startswith('.')
                   and not (here / d).is_symlink()]
        if (here / '.git').exists():
            candidates.append(here)
    # Sources below the same .git share one repository, so ask Git only once.
    # A source without .git inside the workspace cannot belong to one of its repositories.
    holders = {holder for candidate in candidates
               if (holder := _nearest_git_folder(candidate, root)) is not None}
    seen: dict[Path, bool] = {}
    holders = {holder for holder in holders
               if holder in selected or not in_dependency_copy(root, holder.relative_to(root), seen)}
    output: set[Path] = set()
    for candidate in sorted(holders):
        probe = _run(['rev-parse', '--show-toplevel'], cwd=candidate, timeout=6)
        if probe and probe.returncode == 0:
            actual = Path(os.fsdecode(probe.stdout.strip())).resolve()
            if actual.is_relative_to(root) and actual.is_dir():
                output.add(actual)
    return sorted(output, key=lambda p: str(p.relative_to(root)))


def tracked_roots(root: Path, project: dict | None = None) -> tuple[list[Path], list[str]]:
    """Return found repos and selected source roots without a covering repo."""
    root = Path(root).resolve()
    repos = repositories(root, project)
    missing = []
    for key in ('java_root', 'flutter_root'):
        value = (project or {}).get(key)
        if not value or value == '-':
            continue
        candidate = (root / value).resolve()
        if not candidate.is_relative_to(root) or not any(candidate.is_relative_to(repo) for repo in repos):
            missing.append(str(value))
    seen: dict[Path, bool] = {}
    for group in (project or {}).get('discovered_roots', {}).values():
        if not isinstance(group, list):
            continue
        for relative in group:
            if not isinstance(relative, str):
                continue
            candidate = (root / relative).resolve()
            if (candidate.is_relative_to(root) and candidate.is_dir() and
                    not any(candidate.is_relative_to(repo) for repo in repos) and
                    # Earlier versions saved the folders of SDK copies as applications.
                    not in_dependency_copy(root, candidate.relative_to(root), seen)):
                if relative not in missing:
                    missing.append(relative)
    return repos, missing


def _check_git_write_scope(root: Path, directory: Path) -> Path:
    """Never let inherited Git overrides redirect a local setup write."""
    root=Path(root).resolve()
    directory=Path(directory).resolve()
    if not directory.is_relative_to(root) or not directory.is_dir():
        raise ValueError('Git setup directory is outside the workspace')
    if any(os.environ.get(key) for key in GIT_REDIRECTS):
        raise ValueError('Git environment redirects repository setup; use a normal project terminal')
    if (directory/'.git').is_symlink():
        raise ValueError('Refusing linked Git metadata')
    return directory


def initialize_local_repository(root: Path, directory: Path) -> None:
    """Create only a local repository, after explicit caller consent.

    Do not initialize a parent checkout, nest inside an existing repository,
    overwrite damaged metadata, configure a remote, or stage source files.
    """
    directory=_check_git_write_scope(root,directory)
    probe=_run(['rev-parse','--show-toplevel'],cwd=directory,timeout=10)
    if probe is None:
        raise ValueError('Cannot inspect existing Git repository')
    if probe.returncode==0:
        actual=Path(os.fsdecode(probe.stdout.strip())).resolve()
        if actual==directory:return
        raise ValueError('Directory is already covered by another Git repository')
    if (directory/'.git').exists():
        raise ValueError('Existing Git metadata is unreadable; preserve it')
    if repositories(directory):
        raise ValueError('Directory contains another Git repository; choose its application root')
    # Use an empty template so global templates cannot install hooks for a new
    # empty setup repository. Do not change any existing Git configuration.
    result=_run(['init','--template=','.'],cwd=directory)
    if result is None or result.returncode:
        raise ValueError('Local git init failed; check Git and directory permissions')
    probe=_run(['rev-parse','--show-toplevel'],cwd=directory,timeout=10)
    if probe is None or probe.returncode or Path(os.fsdecode(probe.stdout.strip())).resolve()!=directory:
        raise ValueError('Git did not initialize the selected local directory')


def create_empty_baseline(root: Path, directory: Path) -> None:
    """Record an empty initial commit without staging or committing user files."""
    directory=_check_git_write_scope(root,directory)
    probe=_run(['rev-parse','--show-toplevel'],cwd=directory,timeout=10)
    if probe is None or probe.returncode or Path(os.fsdecode(probe.stdout.strip())).resolve()!=directory:
        raise ValueError('Git baseline requires the exact local repository root')
    if baseline_ready([directory]):
        return
    index=_run(['ls-files','-z'],cwd=directory,timeout=10)
    if index is None or index.returncode:
        raise ValueError('Cannot inspect the initial Git index')
    if index.stdout:
        raise ValueError('Existing staged files are preserved; review and commit them yourself')
    # Explicitly identify an automated empty baseline if Git identity is not
    # configured. Never change global/local identity or signing settings.
    identity=[]
    for var in ('GIT_AUTHOR_IDENT','GIT_COMMITTER_IDENT'):
        ident=_run(['var',var],cwd=directory,timeout=10)
        if ident is None or ident.returncode:
            identity=['-c','user.name=Gaston local baseline','-c','user.email=gaston-baseline@localhost']
            break
    if baseline_ready([directory]):
        return
    result=_run([*identity,'commit','--allow-empty','--only','-m',
                 'Initialize local Gaston review baseline'],cwd=directory)
    if result is None or result.returncode or not baseline_ready([directory]):
        raise ValueError('Initial empty Git commit failed; check Git identity, signing or hooks')


def baseline_ready(repos: list[Path]) -> bool:
    return bool(repos) and all(
        (p := _run(['rev-parse', '--verify', 'HEAD'], cwd=repo, timeout=10)) is not None
        and p.returncode == 0 for repo in repos)


def _coverage(root,project=None):
    """Separate usable Git HEADs from genuine unborn repositories."""
    repos,missing=tracked_roots(root,project)
    ready=[];unborn={}
    for repo in repos:
        if baseline_ready([repo]):
            ready.append(repo);continue
        branch=_run(['symbolic-ref','--quiet','HEAD'],cwd=repo,timeout=10)
        status=_run(['status','--porcelain=v1','-z','--untracked-files=no'],cwd=repo)
        index=_run(['ls-files','--stage','-z'],cwd=repo)
        if any(x is None or x.returncode for x in (branch,status,index)):
            raise ValueError('Cannot inspect existing Git repository: '+repo.relative_to(root).as_posix())
        unborn[repo]=hashlib.sha256(index.stdout).hexdigest()
    for name in missing:
        target=(root/name).resolve()
        if not target.is_relative_to(root) or not target.is_dir():
            raise ValueError('Selected source root is not a directory inside workspace: '+name)
    return ready,unborn,missing


def prepare_tracking(root,project=None):
    """Establish a private initial baseline only where Git cannot provide one."""
    import workspace_snapshot as snapshot
    root=Path(root).resolve()
    repos,unborn,missing=_coverage(root,project)
    if not repos or unborn or missing or snapshot.enrolled(root):
        snapshot.initialize(root,repos,unborn)
        return 'filesystem' if not repos else 'mixed'
    return 'git'


def _tracking(root,project=None,*,ignored_too=False):
    """Usable repositories, and the state of whatever they do not cover.

    ignored_too also reads what the project ignores, for proving that nothing
    at all changed instead of listing what to review.
    """
    import workspace_snapshot as snapshot
    root=Path(root).resolve()
    repos,unborn,missing=_coverage(root,project)
    if not snapshot.enrolled(root):
        # A scaffolding tool may run git init inside a tracked project. Without
        # a commit there, its files are simply new files of the outer repository.
        unborn={repo:index for repo,index in unborn.items()
                if not any(repo.is_relative_to(outer) for outer in repos)}
    if not repos or unborn or missing or snapshot.enrolled(root):
        before=snapshot.load(root)
        after=snapshot.scan(root,repos,unborn,known=before,ignored_too=ignored_too,stated=stated_sources(root))
        return repos,(before,after,{repo.relative_to(root).as_posix():value for repo,value in unborn.items()})
    return repos,None


def clean(root: Path, project: dict | None = None) -> bool:
    import workspace_snapshot as snapshot
    root=Path(root).resolve()
    repos,local=_tracking(root,project)
    if local:
        before,after,indices=local
        if snapshot.delta(root,before,after,repos) or any(value!=hashlib.sha256(b'').hexdigest() for value in indices.values()):
            return False
    covered = _covered(root, repos, local)
    for repo in repos:
        # Untracked entries are listed one by one: a collapsed folder name cannot
        # show that it only contains caches or another reviewed repository.
        state = _run(['status', '--porcelain', '-z', '--untracked-files=no',
                      '--', '.', *git_exclusion_pathspecs(repo)], cwd=repo)
        new = _untracked(repo, covered)
        if state is None or state.returncode or new is None:
            raise ValueError(f'Cannot inspect Git working tree: {repo}')
        if state.stdout or new or _stated_changes(root, repo):
            return False
    return True

def _file_digest(path: Path) -> str:
    """SHA-256 of a regular file. Unchanged large files are not read again."""
    info = path.stat()
    key = (str(path), info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    if key in _LARGE_DIGESTS:
        return _LARGE_DIGESTS[key]
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(chunk)
    if info.st_size > INLINE_UNTRACKED_BYTES:
        _LARGE_DIGESTS[key] = digest.hexdigest()
    return digest.hexdigest()


def tree_entries(folder: Path, base: Path):
    """Every entry below folder except private and generated ones; links are not followed."""
    for current, dirs, files in os.walk(folder, followlinks=False):
        here = Path(current)
        # Output folders are searched too: handwritten source may be inside.
        dirs[:] = sorted(d for d in dirs if d in OUTPUT_FOLDERS or not is_untracked_noise((here/d).relative_to(base)))
        for name in sorted([*dirs, *files]):
            if not is_untracked_noise((here/name).relative_to(base)):
                yield here/name


def entry_digest(path: Path, base: Path) -> str:
    """Identity of any changed entry, without following a link to its target."""
    if path.is_symlink():
        return 'symlink:' + os.readlink(path)
    if path.is_file():
        return _file_digest(path)
    if path.is_dir():
        digest = hashlib.sha256()
        for child in tree_entries(path, base):
            digest.update(os.fsencode(child.relative_to(path)) + b'\0')
            kind = 'directory' if child.is_dir() and not child.is_symlink() else entry_digest(child, base)
            digest.update(os.fsencode(kind) + b'\0')
        return 'directory:' + digest.hexdigest()
    return 'non-regular'


def _covered(root: Path, repos: list[Path], local) -> set[Path]:
    """Nested repositories that already contribute their own evidence."""
    return set(repos) | {root/name for name in (local[2] if local else {})}


def _untracked(repo: Path, covered=()) -> list[tuple[bytes, Path]] | None:
    """New entries that Git does not ignore. Paths are never resolved through links."""
    result = _run(['ls-files', '--others', '--exclude-standard', '-z'], cwd=repo)
    if result is None or result.returncode:
        return None
    items = []
    listed = [os.fsdecode(x) for x in sorted(result.stdout.split(b'\0')) if x]
    listed = [name for name in listed if not is_untracked_noise(name)]
    packages = installed_packages(repo, listed)
    for name in (os.fsencode(name) for name in listed if name not in packages):
        target = repo / os.fsdecode(name)
        # Git lists a nested repository as one directory instead of its files.
        if not target.is_symlink() and target.is_dir():
            if target.resolve() not in covered and not is_dependency_folder(target):
                items += [(os.fsencode(child.relative_to(repo)), child) for child in tree_entries(target, repo)
                          if child.is_symlink() or child.is_file()]
            continue
        items.append((name, target))
    return items

def fingerprint(root: Path, project: dict | None = None, *, review_documents=()) -> str | None:
    """Hash application changes only; private Gaston/runtime state is never evidence."""
    root = Path(root).resolve()
    try:repos,local=_tracking(root,project)
    except (OSError,ValueError):return None
    digest = hashlib.sha256(b'agentic-git-workspace-v3\0')
    if local:
        import workspace_snapshot as snapshot
        _,after,indices=local
        digest.update(b'\0filesystem-v1\0'+snapshot.fingerprint(after,review_documents=review_documents,indices=indices).encode('ascii'))
    for repo in repos:
        digest.update(str(repo.relative_to(root)).encode() + b'\0')
        head = _run(['rev-parse', 'HEAD'], cwd=repo)
        excludes = git_exclusion_pathspecs(repo)
        review_excludes=[]
        if review_documents:
            from acceptance_audit import review_only_document
            names=_run(['diff','--no-renames','--name-only','-z','HEAD','--','.',*excludes],cwd=repo)
            if names is None or names.returncode:return None
            for raw in names.stdout.split(b'\0'):
                name=os.fsdecode(raw)
                if name and not is_excluded_path(name) and (repo/name).relative_to(root).as_posix() in review_documents and review_only_document(name) and not (repo/name).is_symlink() and not (repo/name).is_dir():
                    review_excludes.append(':(exclude,literal)'+name)
        diff = _run(['diff', '--no-ext-diff', '--binary', 'HEAD',
                     '--', '.', *excludes, *review_excludes], cwd=repo)
        changes = _untracked(repo, _covered(root, repos, local))
        if head is None or diff is None or head.returncode or diff.returncode or changes is None:
            return None
        digest.update(head.stdout)
        digest.update(diff.stdout)
        for name, path in changes:
            relative=(repo/os.fsdecode(name)).relative_to(root).as_posix()
            if is_excluded_path(relative):
                continue
            if relative in review_documents and review_only_document(relative) and not (repo/os.fsdecode(name)).is_symlink():continue
            digest.update(b'\0untracked\0' + name)
            try:
                if path.is_file() and not path.is_symlink() and path.stat().st_size <= INLINE_UNTRACKED_BYTES:
                    digest.update(path.read_bytes())
                else:
                    digest.update(b'\0entry\0' + os.fsencode(entry_digest(path, root)))
            except OSError:
                return None
        try:
            for path in _stated_changes(root, repo):
                value = entry_digest(path, root) if os.path.lexists(path) else 'deleted'
                digest.update(b'\0stated\0' + os.fsencode(path.relative_to(root)) + b'\0' + os.fsencode(value))
        except (OSError, ValueError):
            return None
    return digest.hexdigest()

def _changed_entries(root: Path, repo: Path, covered) -> list[Path]:
    """Both sides of every change: a moved file also reports the path it left."""
    changed = _run(['diff', '--no-renames', '--name-only', '-z', 'HEAD', '--', '.', *git_exclusion_pathspecs(repo)], cwd=repo)
    others = _untracked(repo, covered)
    if changed is None or others is None or changed.returncode:
        raise ValueError(f'Cannot inspect Git changes in {repo}')
    paths = {repo / os.fsdecode(name) for name in changed.stdout.split(b'\0') if name}
    paths.update(path for _, path in others)
    return sorted({path for path in paths if not is_excluded_path(path.relative_to(root))} | set(_stated_changes(root, repo)))


def existing_changes(root: Path, project: dict | None = None) -> dict[str, str]:
    """Snapshot application edits only, excluding Gaston and generated private state."""
    root = Path(root).resolve()
    repos,local=_tracking(root,project)
    covered = _covered(root, repos, local)
    baseline: dict[str, str] = {}
    if local:
        import workspace_snapshot as snapshot
        before,after,_=local
        baseline.update(snapshot.delta(root,before,after,repos))
    for repo in repos:
        for path in _changed_entries(root, repo, covered):
            # Never follow symlinks when reading pre-existing user content.
            value = entry_digest(path, root) if os.path.lexists(path) else 'deleted'
            baseline[path.relative_to(root).as_posix()] = value
    return dict(sorted(baseline.items()))

def lead_rollback_snapshot(root: Path, scope: list[str]) -> dict:
    """Read scoped Git evidence without staging, resetting or changing source.

    Check index and worktree separately: a staged change can be hidden by a
    worktree edit that restores HEAD bytes. Untracked files retain byte hashes.
    Refuse incomplete coverage, ignored source and failed Git inspection.
    """
    root = Path(root).resolve()
    paths = [root / name for name in scope]
    repos,local=_tracking(root,ignored_too=True)
    if (not paths or any(not path.resolve().is_relative_to(root) for path in paths)
            or (local is None and any(not any(path.is_relative_to(repo) for repo in repos) for path in paths))):
        raise ValueError('Cannot prove rollback without a baseline covering the full Lead scope')
    changes = existing_changes(root)
    files = {name: value for name, value in changes.items()
             if any((root / name).is_relative_to(path) for path in paths)}
    records = {}
    clean = not files
    index_clean = True
    for repo in repos:
        selected = [path for path in paths if path.is_relative_to(repo) or repo.is_relative_to(path)]
        if not selected:
            continue
        specs = ['.' if repo.is_relative_to(path) else ':(literal)' + path.relative_to(repo).as_posix()
                 for path in selected]
        specs += git_exclusion_pathspecs(repo)
        head = _run(['rev-parse', 'HEAD'], cwd=repo)
        index = _run(['diff', '--cached', '--no-ext-diff', '--no-textconv', '--no-renames',
                      '--ignore-submodules=none', '--binary', 'HEAD', '--', *specs], cwd=repo)
        worktree = _run(['diff', '--no-ext-diff', '--no-textconv', '--no-renames',
                         '--ignore-submodules=none', '--binary', 'HEAD', '--', *specs], cwd=repo)
        ignored = _run(['ls-files', '--others', '--ignored', '--exclude-standard', '-z',
                        '--', *specs], cwd=repo)
        if any(result is None or result.returncode for result in (head, index, worktree, ignored)):
            raise ValueError('Cannot inspect scoped rollback evidence in ' + repo.relative_to(root).as_posix())
        if ignored.stdout:
            raise ValueError('Ignored non-tool files in Lead scope prevent reliable rollback proof')
        records[repo.relative_to(root).as_posix()] = {
            'head': head.stdout.strip().decode('ascii'),
            'index_sha256': hashlib.sha256(index.stdout).hexdigest(),
            'worktree_sha256': hashlib.sha256(worktree.stdout).hexdigest(),
        }
        index_clean = index_clean and not index.stdout
        clean = clean and not index.stdout and not worktree.stdout
    result={'scope': sorted(scope), 'repositories': records, 'files': files,
            'clean': clean, 'index_clean': index_clean}
    if local:
        import workspace_snapshot as snapshot
        _,after,indices=local
        if any(snapshot.excluded(name) for name in scope):
            raise ValueError('Excluded path prevents filesystem rollback proof')
        relevant={name:value for name,value in indices.items() if any((root/name).is_relative_to(path) or path.is_relative_to(root/name) for path in paths)}
        result['filesystem']=snapshot.fingerprint(after,indices=relevant,scope=paths,root=root)
        result['index_clean']=index_clean and all(value==hashlib.sha256(b'').hexdigest() for value in relevant.values())
        result['clean']=clean and result['index_clean']
    return result


def changed_existing_files(root: Path, baseline: dict[str, str]) -> list[str]:
    """Report application files changed by this task, ignoring private runtime paths."""
    root = Path(root).resolve()
    changed = []
    stated = stated_sources(root)
    for relative, before in baseline.items():
        if is_excluded_path(relative) and relative not in stated:
            continue
        path = root / relative
        after = entry_digest(path, root) if os.path.lexists(path) else 'deleted'
        if before != after:
            changed.append(relative)
    return changed

def safe_test_only_baseline(root: Path, project: dict | None = None) -> dict | None:
    """Capture narrow, pre-existing untracked tests without treating other edits as trusted.

    The Builder is instructed not to alter these files; comparing hashes after
    execution detects interference. Never auto-stage, stash, delete or commit.
    """
    root = Path(root).resolve()
    repos, missing = tracked_roots(root, project)
    if not repos or missing or not baseline_ready(repos):
        return None
    manifest = {}
    for repo in repos:
        tracked = _run(['diff', '--no-renames', '--name-only', '-z', 'HEAD', '--', '.', *git_exclusion_pathspecs(repo)], cwd=repo)
        if tracked is None or tracked.returncode or tracked.stdout:
            return None
        files = _untracked(repo)
        if files is None:
            return None
        for raw_name, path in files:
            relative = os.fsdecode(raw_name).replace('\\', '/')
            # Production code, unexpected test resources, and ambiguous files
            # always require explicit human review.
            parts = Path(relative).parts
            if (path.is_symlink() or not path.is_file() or len(parts) < 5 or parts[:3] != ('src', 'test', 'java')
                    or path.suffix != '.java'
                    or path.stat().st_size > 128 * 1024):
                return None
            manifest[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return manifest or None


def baseline_unchanged(root: Path, baseline: dict) -> bool:
    root = Path(root).resolve()
    for relative, original_hash in baseline.items():
        path = (root / relative).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            return False
        if hashlib.sha256(path.read_bytes()).hexdigest() != original_hash:
            return False
    return True


def review_evidence(root: Path, project: dict | None = None, *, max_diff=750000,
                    max_manifest=50000) -> tuple[str, str]:
    """Collect application changes only; private Gaston state is not review material."""
    root = Path(root).resolve()
    repos,local=_tracking(root,project)
    patches, manifests = [], []
    if local:
        import workspace_snapshot as snapshot
        before,after,_=local
        patch,manifest=snapshot.review(root,before,after,snapshot.delta(root,before,after,repos))
        patches.append(patch);manifests.append(manifest)
    for repo in repos:
        label = repo.relative_to(root).as_posix()
        excludes = git_exclusion_pathspecs(repo)
        diff = _run(['diff', '--no-ext-diff', '--binary', 'HEAD', '--', '.', *excludes], cwd=repo)
        status = _run(['status', '--porcelain', '--untracked-files=normal',
                       '--', '.', *excludes], cwd=repo)
        files = _untracked(repo, _covered(root, repos, local))
        if diff is None or status is None or diff.returncode or status.returncode or files is None:
            raise ValueError(f'Cannot collect changes in {repo}')
        patches.append(f'### REPOSITORY: {label}\n' + diff.stdout.decode('utf-8', 'replace'))
        manifests.append(f'### REPOSITORY: {label}\n' + status.stdout.decode('utf-8', 'replace'))
        # Tracked or new, these are not part of the listings above.
        for path in _stated_changes(root, repo):
            name = path.relative_to(repo).as_posix()
            known = _run(['diff', '--no-ext-diff', '--binary', 'HEAD', '--', ':(literal)'+name], cwd=repo)
            if known is None or known.returncode:
                raise ValueError(f'Cannot collect changes in {repo}')
            if known.stdout:
                patches.append(known.stdout.decode('utf-8', 'replace'))
            else:
                files.append((os.fsencode(name), path))
            manifests.append(f'changed {label}/{name}\n')
        # A standard git diff HEAD excludes new untracked files. Include text
        # sources in the bounded review artifact to avoid silently missing them.
        for name, path in files:
            if path.is_symlink():
                patches.append(f'--- /dev/null\n+++ {label}/{os.fsdecode(name)}\n+symbolic link to {os.readlink(path)}\n')
                continue
            if not path.is_file() or path.stat().st_size > 128 * 1024:
                continue
            raw = path.read_bytes()
            if b'\0' in raw or path.suffix.lower() in {'.env', '.pem', '.key', '.p12', '.pfx'}:
                continue
            rel = os.fsdecode(name)
            content = raw.decode('utf-8', 'replace').splitlines(keepends=True)
            patches.append(''.join(difflib.unified_diff([], content,
                            fromfile='/dev/null', tofile=f'{label}/{rel}')))
    return '\n'.join(patches)[:max_diff], '\n'.join(manifests)[:max_manifest]

def changed_paths(root: Path, project: dict | None = None) -> list[str]:
    """List application source changes only, excluding private/runtime state."""
    root = Path(root).resolve()
    repos,local=_tracking(root,project)
    covered = _covered(root, repos, local)
    changes = set()
    if local:
        import workspace_snapshot as snapshot
        before,after,_=local
        changes.update(snapshot.delta(root,before,after,repos))
    for repo in repos:
        changes.update(path.relative_to(root).as_posix() for path in _changed_entries(root, repo, covered))
    return sorted(changes)

