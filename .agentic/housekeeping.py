"""Remove what Gaston itself left behind in a project.

Earlier releases wrote a SUMMARY.md for every task and kept the files of every
failed browser test. In a long project that is hundreds of Markdown files that
nobody opens. Only files that Gaston or its own browser run created are touched.
"""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import time

from project_layout import project_state

KEPT_TRACES=5
TRACE_AGE_SECONDS=24*3600


def _runs(root):
    folder=project_state(root)/'runs'
    if folder.is_symlink() or not folder.is_dir():return
    for run in folder.iterdir():
        if run.is_dir() and not run.is_symlink() and (run/'task.json').is_file():yield run


def remove_summaries(root):
    """The same text is made from the task records whenever somebody asks for it."""
    removed=0
    for run in _runs(root):
        path=run/'SUMMARY.md'
        try:
            if path.is_symlink() or not path.is_file():continue
            with path.open(encoding='utf-8',errors='replace') as text:start=text.read(20_000)
            if not start.startswith('# ') or '**Status:**' not in start:continue
            path.unlink();removed+=1
        except OSError:continue
    return removed


def tidy_traces(root):
    """Keep the newest failed browser runs; older ones describe code that has changed."""
    folder=project_state(root)/'local/browser-traces'
    if folder.is_symlink() or not folder.is_dir():return 0
    rows=[]
    for run in folder.iterdir():
        try:
            if re.fullmatch(r'run-[A-Za-z0-9_]{6,12}',run.name) and run.is_dir() and not run.is_symlink():rows.append((run.stat().st_mtime,run))
        except OSError:continue
    removed=0
    for changed,run in sorted(rows,reverse=True)[KEPT_TRACES:]:
        if time.time()-changed<TRACE_AGE_SECONDS:continue
        shutil.rmtree(run,ignore_errors=True)
        removed+=not run.exists()
    for _,run in rows:
        if run.exists():plain_names(run)
    return removed


def plain_names(run):
    """Playwright's page snapshot is evidence, not a document of the project."""
    for path in Path(run).glob('*/error-context.md'):
        try:
            if not path.is_symlink():path.replace(path.with_suffix('.txt'))
        except OSError:continue


def tidy(root):
    return {'summaries':remove_summaries(root),'browser_runs':tidy_traces(root)}
