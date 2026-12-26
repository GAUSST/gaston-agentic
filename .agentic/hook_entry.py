"""Fixed entry point for Gaston's provider hooks. Dispatches to the active release.

Codex approves a hook by its exact command. A command that named the release
folder therefore needed a new approval after every Gaston update. Gaston copies
this file to one path that never changes (see native_hooks.stable_hook_script),
so an approval stays valid while signed updates replace the engine behind it.

Runs before every tool call from that copied location: standard library only,
and no import from the engine until its files match its signed manifest.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import sys

TAG = re.compile(r'v[0-9]+\.[0-9]+\.[0-9]+')


def _verified(engine, tag, manifest_hash=None):
    """Return an engine folder whose files match its manifest, or refuse it."""
    record = engine/'manifest.json'
    if engine.is_symlink() or engine.parent.is_symlink() or record.is_symlink():
        raise RuntimeError('linked engine path')
    raw = record.read_bytes()
    if manifest_hash is not None and hashlib.sha256(raw).hexdigest() != manifest_hash:
        raise RuntimeError('manifest checksum mismatch')
    manifest = json.loads(raw)
    if tag is not None and manifest.get('release') != tag:
        raise RuntimeError('release version mismatch')
    for name, expected in manifest['files'].items():
        if name.startswith('.agentic/') and name.endswith('.py'):
            path = engine/name[len('.agentic/'):]
            if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise RuntimeError('changed file ' + name)
    return engine


def active_engine(home):
    """Find the release this conversation started with, else the active one."""
    versions = home/'versions'
    # `dev` exports its release to the agents it starts. An update during a
    # conversation must not switch the hooks to another release than the engine
    # that conversation talks to.
    tag = os.environ.get('GASTON_ACTIVE_VERSION', '')
    pointer = home/'current.json'
    if pointer.is_symlink():
        raise RuntimeError('linked version pointer')
    state = json.loads(pointer.read_text(encoding='utf-8')) if pointer.exists() else None
    if TAG.fullmatch(tag) and (versions/tag/'gaston_engine/native_hooks.py').is_file():
        same = state is not None and state.get('tag') == tag
        return _verified(versions/tag/'gaston_engine', tag, state['manifest_sha256'] if same else None)
    if state is not None:
        if not TAG.fullmatch(str(state.get('tag'))):
            raise RuntimeError('invalid version pointer')
        return _verified(versions/state['tag']/'gaston_engine', state['tag'], state['manifest_sha256'])
    # No update yet: the engine that the installer put next to this Python.
    from importlib import metadata
    manifest = metadata.distribution('gaston-agentic-cli').locate_file('gaston_engine/manifest.json')
    return _verified(Path(manifest).resolve().parent, None)


def main():
    # <home>/versions/<fixed folder>/gaston_engine/native_hooks.py
    home = Path(__file__).resolve().parents[3]
    try:
        engine = active_engine(home)
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, ImportError) as exc:
        print('Gaston hooks cannot verify the installed Gaston version (' + str(exc)
              + '). Run dev update, or reinstall Gaston.', file=sys.stderr)
        try:
            event = json.loads(sys.stdin.read(512*1024)).get('hook_event_name')
        except (ValueError, AttributeError):
            event = None
        # Without its guard a tool call must not run. Refusing the other events
        # would only keep the conversation from starting or ending.
        return 2 if event == 'PreToolUse' else 1
    script = str(engine/'native_hooks.py')
    # Same module search path and arguments as running the engine's file itself.
    sys.path[0] = str(engine)
    sys.argv[0] = script
    runpy.run_path(script, run_name='__main__')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
