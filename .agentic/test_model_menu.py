"""Regression: outdated Claude choices and a saved model the menu did not explain."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import eng
import model_menu as mm

LEVELS = ('low', 'medium', 'high')
CATALOG = dict.fromkeys(('gpt-6.3-astra', 'gpt-6.2-sol', 'gpt-6.1-terra', 'gpt-6-sol', 'gpt-6-luna', 'gpt-5.6-terra'), LEVELS)


@contextlib.contextmanager
def claude_version(version, models=()):
    """An installed Claude Code. Without models, it does not say what it offers."""
    with patch.object(mm, 'claude_cli_version', return_value=version), \
         patch.object(mm, 'claude_installed_models', return_value=tuple(models)):
        yield


def claude_answer(*models):
    """The answer of Claude Code 2.1.358, cut down to the fields that matter."""
    return '\n'.join(('{"type":"active_goal","value":null}', 'not JSON', json.dumps(
        {'type': 'control_response', 'response': {'subtype': 'success', 'request_id': 'gaston', 'response': {
            'commands': [], 'models': [{'value': 'x', 'resolvedModel': model} for model in models]}}})))


def pick(provider, previous, answer='', **options):
    """Return the chosen model and everything the menu showed, question included."""
    shown = io.StringIO()
    with patch('builtins.input', side_effect=[answer]) as asked, contextlib.redirect_stdout(shown):
        model = mm.pick_model(provider, 'reviewer', previous, **options)
    return model, shown.getvalue() + asked.call_args.args[0]


class ClaudeChoices(unittest.TestCase):
    def ids(self, version):
        with claude_version(version):
            return [model for model, _ in mm.model_choices('claude', 'reviewer')]

    def test_choices_match_the_installed_claude_code(self):
        newest = ['claude-sonnet-5-6', 'claude-opus-5-6', 'claude-haiku-5-5', 'claude-fable-5-2']
        self.assertEqual(self.ids((2, 1, 354)), newest)
        self.assertEqual(self.ids(None), newest, 'an unknown version hides nothing')
        self.assertEqual(self.ids((2, 1, 353)), ['claude-sonnet-5-5', 'claude-opus-5-5', 'claude-haiku-5-5', 'claude-fable-5-2'])
        self.assertEqual(self.ids((2, 1, 300)), ['claude-sonnet-5-5', 'claude-opus-5-5', 'claude-haiku-5-5'])

    def test_version_is_read_from_the_cli(self):
        for result, expected in (({'exit_code': 0, 'stdout': '2.1.358 (Claude Code)\n'}, (2, 1, 358)),
                                 ({'exit_code': 1, 'stdout': '2.1.358'}, None),
                                 ({'exit_code': None, 'reason': 'cli_unavailable'}, None)):
            mm.claude_cli_version.cache_clear()
            self.addCleanup(mm.claude_cli_version.cache_clear)
            with patch.object(mm, '_run_codex_probe', return_value=result) as probe:
                self.assertEqual(mm.claude_cli_version(), expected)
            self.assertEqual(probe.call_args.kwargs['program'], 'claude')

    def test_saved_alias_keeps_the_model_it_always_meant(self):
        config = mm.normalize_models({'models': {'claude_reviewer': 'sonnet', 'claude_builder': 'opus'}})
        self.assertEqual(config['models'], {'claude_reviewer': 'claude-sonnet-5-5', 'claude_builder': 'claude-opus-5-5'})


class InstalledClaudeModels(unittest.TestCase):
    """Regression: a new Claude model needed a new Gaston release to appear."""

    def test_menu_follows_the_installed_claude_code(self):
        # A future Claude Code, with a family that this Gaston has never heard of.
        future = ('claude-opus-7', 'claude-opus-6-1', 'claude-saga-1', 'claude-fable-6', 'claude-sonnet-6-2')
        with claude_version((3, 0, 0), future):
            self.assertEqual([model for model, _ in mm.model_choices('claude', 'reviewer')],
                             ['claude-sonnet-6-2', 'claude-opus-7', 'claude-fable-6', 'claude-saga-1'])
            self.assertEqual(mm.recommended_model('claude', 'builder'), 'claude-sonnet-6-2')
            for model, expected in (('claude-opus-5-6', 'claude-opus-7'), ('claude-opus-7', None),
                                    ('claude-saga-0-9', 'claude-saga-1'), ('claude-3-opus-20240229', 'claude-opus-7'),
                                    ('claude-haiku-5-5', None)):
                self.assertEqual(mm.newer_model('claude', model), expected, model)
            self.assertEqual(pick('claude', 'claude-opus-5-6')[0], 'claude-opus-5-6', 'a saved model never changes')

    def test_answer_gives_exact_ids_only(self):
        self.assertEqual(mm.parse_claude_models(claude_answer(
            'claude-opus-4-8[1m]', 'claude-opus-4-8', 'claude-haiku-4-5-20251001', 'us.anthropic.claude-opus-5-6', None)),
            ('claude-opus-4-8', 'claude-haiku-4-5-20251001'))
        for answer in ('', '[]', '{"response": null}', '{"response": {"response": {"models": "none"}}}', claude_answer()):
            self.assertEqual(mm.parse_claude_models(answer), (), answer)

    def ask(self, script):
        """Run the real question against a stand-in for the claude command."""
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            (folder / 'claude.py').write_text(script, encoding='utf8')
            # npm installs a .cmd launcher on Windows.
            shim = folder / ('claude.cmd' if os.name == 'nt' else 'claude')
            shim.write_text(f'@"{sys.executable}" "%~dp0claude.py" %*\n' if os.name == 'nt' else
                            f'#!/bin/sh\nexec "{sys.executable}" "{folder / "claude.py"}" "$@"\n', encoding='utf8')
            shim.chmod(0o755)
            mm.claude_installed_models.cache_clear()
            self.addCleanup(mm.claude_installed_models.cache_clear)
            with patch.dict(os.environ, PATH=tmp + os.pathsep + os.environ['PATH']):
                return mm.claude_installed_models()

    def test_question_reaches_the_command(self):
        script = ('import json, sys\n'
                  'request = json.loads(sys.stdin.readline())\n'
                  'assert request["request"] == {"subtype": "initialize"} and not sys.stdin.read()\n'
                  'assert "--setting-sources=" in sys.argv and "--strict-mcp-config" in sys.argv\n'
                  f'print({claude_answer("claude-opus-7")!r})\n')
        self.assertEqual(self.ask(script), ('claude-opus-7',))

    def test_a_claude_code_that_refuses_the_question_is_not_an_answer(self):
        self.assertEqual(self.ask(f'print({claude_answer("claude-opus-7")!r})\nraise SystemExit(1)\n'), ())


class NewerModel(unittest.TestCase):
    def test_only_a_newer_model_of_the_same_family(self):
        for model, expected in (('gpt-6-sol', 'gpt-6.2-sol'), ('gpt-6.2-sol', None), ('gpt-7-sol', None),
                                ('gpt-5.6-terra', 'gpt-6.1-terra'), ('gpt-other', None), ('', None), (None, None)):
            self.assertEqual(mm.newer_model('codex', model, catalog=CATALOG), expected, model)
        with claude_version((2, 1, 354)):
            for model, expected in (('claude-sonnet-5-5', 'claude-sonnet-5-6'), ('claude-opus-5-6', None),
                                    ('claude-opus-5-20260901', 'claude-opus-5-6'), ('claude-fable-5', 'claude-fable-5-2')):
                self.assertEqual(mm.newer_model('claude', model), expected, model)

    def test_never_suggests_what_cannot_be_used(self):
        catalog = mm.CodexCatalog()
        catalog.update({'gpt-6-sol': LEVELS, 'gpt-7-sol': LEVELS, 'gpt-8-sol': ()})
        catalog.hidden.add('gpt-7-sol')
        self.assertIsNone(mm.newer_model('codex', 'gpt-6-sol', catalog=catalog))
        with claude_version((2, 1, 353)):
            self.assertIsNone(mm.newer_model('claude', 'claude-sonnet-5-5'))


class Menu(unittest.TestCase):
    def test_older_saved_model_is_listed_explained_and_kept(self):
        model, shown = pick('codex', 'gpt-6-sol', catalog=CATALOG)
        self.assertEqual(model, 'gpt-6-sol')
        for text in ('1. gpt-6.2-sol (recommended)', '4. gpt-6-sol (current)', '5. Custom model ID',
                     'gpt-6.2-sol is newer than your current gpt-6-sol. Press Enter to keep gpt-6-sol.',
                     '[default: gpt-6-sol]'):
            self.assertIn(text, shown)
        self.assertEqual(pick('codex', 'gpt-6-sol', '1', catalog=CATALOG)[0], 'gpt-6.2-sol')
        self.assertEqual(pick('codex', 'gpt-6-sol', '4', catalog=CATALOG)[0], 'gpt-6-sol')

    def test_newest_saved_model_gets_one_line_and_no_notice(self):
        _, shown = pick('codex', 'gpt-6.2-sol', catalog=CATALOG)
        self.assertIn('1. gpt-6.2-sol (recommended, current)', shown)
        self.assertIn('4. Custom model ID', shown)
        self.assertNotIn('newer', shown)

    def test_unavailable_saved_model_is_not_offered(self):
        model, shown = pick('codex', 'gpt-4-sol', catalog=CATALOG)
        self.assertEqual(model, 'gpt-6.2-sol')
        self.assertNotIn('current', shown)

    def test_claude_menu_in_french_and_the_fable_cost(self):
        with claude_version((2, 1, 354)):
            model, shown = pick('claude', 'claude-opus-5-5', lang='fr')
        self.assertEqual(model, 'claude-opus-5-5')
        for text in ('4. claude-fable-5-2 (peut consommer des crédits payants)', '5. claude-opus-5-5 (actuel)',
                     'claude-opus-5-6 est plus récent que votre modèle actuel, claude-opus-5-5.'):
            self.assertIn(text, shown)


class Screens(unittest.TestCase):
    CONFIG = {'preferences': {'builder': 'codex', 'reviewer': 'claude', 'provider_mode': 'both'},
              'models': {'codex_builder': 'gpt-6-sol', 'claude_reviewer': 'claude-opus-5-6'},
              'reasoning': {'codex_builder': 'low', 'claude_reviewer': 'medium'}}

    def test_dev_models_names_the_newer_model_and_saves_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.json'
            path.write_text(json.dumps(self.CONFIG), encoding='utf8')
            before, shown = path.read_bytes(), io.StringIO()
            with patch.object(eng, 'CFG_FILE', path), patch.object(eng.sys.stdin, 'isatty', return_value=False), \
                 patch.object(mm, 'codex_catalog_details', return_value=CATALOG), claude_version(None), \
                 contextlib.redirect_stdout(shown):
                eng.models_command()
            self.assertEqual(path.read_bytes(), before)
        self.assertEqual(shown.getvalue().count('Newer model available'), 1)
        self.assertIn('Newer model available: gpt-6.2-sol.', shown.getvalue())
