"""The approved public command surface, readable without opening a project."""
from __future__ import annotations

import argparse


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog='dev',
        description='Gaston Agentic — dev opens the Engineering Lead; tools run through the agents.',
        epilog='Commands: dev, dev init, dev sessions, dev models, dev uninstall, dev update')
    commands = result.add_subparsers(dest='command')
    init = commands.add_parser('init', help='Configure this workspace and its tools')
    init.add_argument('--non-interactive', action='store_true')
    init.add_argument('--yes', action='store_true')
    init.add_argument('--lang', choices=['en', 'fr'], default=None)
    commands.add_parser('sessions', help='View enrolled sessions and recent activity')
    commands.add_parser('models', help='Interactively choose model, effort and Claude Advisor')
    commands.add_parser('uninstall', help='Remove Gaston Agentic from this workspace')
    return result


def interrupted_message(arguments: list[str]) -> str:
    """Closing the terminal input or pressing Ctrl-C is a choice, not a crash."""
    if arguments[:1] == ['init']:
        return 'Gaston: setup stopped. Finished steps are saved; run dev init to continue.'
    return 'Gaston: stopped.'
