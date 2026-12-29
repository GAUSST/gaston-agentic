"""The order of `dev init`: look, one plan, the steps only a person can do, then work.

1. look() reads the project and this machine and changes nothing.
2. agree() shows one plan. Enter accepts all of it; a number changes one line.
3. ask_first() runs what needs the developer: system packages, a machine
   setting and the Codex hook review. Each keeps its own question.
4. work() installs and tests what the plan listed, without questions. Command
   output goes to setup.log.
5. finish() records the result and says what works.

Nothing is saved before the plan is accepted. A missing test tool never stops
Gaston from opening: checks that need it stay blocked, not passed.
"""
from __future__ import annotations

import copy
import datetime as dt
import json
import locale
import os
from pathlib import Path
import re
import shlex
import shutil
import sys

import host_setup
import linux_userns
import model_menu
import native_stack
import project_tools
import readiness
import serena_tools
import setup_wizard as tools
import stack_inventory
import terminal_menu as menu
import terminal_ui as ui
import workspace_checks
from central_update import check_in_background
from setup_i18n import CURRENT_LANGUAGE, translate

START = 'start'  # Returned when the developer asked to open Gaston right away.
LOG = 'setup.log'
MANIFESTS = ('pom.xml', 'build.gradle', 'build.gradle.kts', 'package.json', 'requirements.txt',
             'pyproject.toml', 'composer.json', 'docker-compose.yml', 'docker-compose.yaml', 'compose.yml', 'compose.yaml')
DATABASES = {
    'postgresql': re.compile(r'postgres|psycopg|asyncpg|"pg"\s*:|ext-pdo_pgsql', re.I),
    'mysql': re.compile(r'mysql|mariadb', re.I),
}
DATABASE_NAMES = {'postgresql': 'PostgreSQL', 'mysql': 'MySQL'}


def system_language(environ=os.environ) -> str:
    """The language of this terminal, English unless it is French."""
    for name in ('LC_ALL', 'LC_MESSAGES', 'LANG'):
        if environ.get(name):
            return 'fr' if environ[name].lower().startswith('fr') else 'en'
    try:
        name = locale.getlocale()[0] or ''
    except ValueError:
        name = ''
    return 'fr' if name.lower().startswith(('fr', 'french')) else 'en'


def detect_database(root: Path, projects) -> tuple[str, str | None]:
    """Return the database a project's own manifests name, and where; else 'none'."""
    for folder in dict.fromkeys([*projects, '.']):
        for name in MANIFESTS:
            path = Path(root)/folder/name
            try:
                if path.is_symlink() or path.stat().st_size > 1_000_000:
                    continue
                text = path.read_text(encoding='utf-8', errors='replace')
            except OSError:
                continue
            for engine, pattern in DATABASES.items():
                if pattern.search(text):
                    return engine, (Path(folder)/name).as_posix()
    return 'none', None


def explain_failure(log: str, lang: str) -> str:
    """Turn the usual reasons of a failed download into one sentence."""
    tr = tools.tr
    causes = (
        (r'\b(?:403|407)\b', '{} refused the download. A company network or VPN often causes this.',
         '{} a refusé le téléchargement. Un réseau d’entreprise ou un VPN en est souvent la cause.'),
        (r'(?i)ENOTFOUND|EAI_AGAIN|ECONNREFUSED|ECONNRESET|could not resolve|name resolution|failed to connect|dns error',
         '{} could not be reached. Check the Internet connection.', '{} est injoignable. Vérifiez la connexion Internet.'),
        (r'(?i)ENOSPC|no space left', 'The disk is full.', 'Le disque est plein.'),
        (r'(?i)EACCES|permission denied', 'This account may not write to a folder it needs.',
         'Ce compte ne peut pas écrire dans un dossier nécessaire.'),
        (r'timed? ?out|TIMEOUT', 'It took too long and was stopped.', 'L’opération était trop longue et a été arrêtée.'))
    for pattern, english, french in causes:
        found = re.search(pattern, log)
        if found:
            # The address the command was using then, not one a later message mentions.
            hosts = re.findall(r'https?://([\w.-]+)', log[:found.end()])
            return tr(lang, english, french).format(hosts[-1] if hosts else tr(lang, 'The server', 'Le serveur'))
    return tr(lang, 'It did not finish. The log has the details.', 'L’opération n’a pas abouti. Le journal contient les détails.')


def run_setup(root: Path, current: dict, *, interactive: bool, maestro_setup, playwright_setup,
              config_file: Path, local: Path, language: str | None = None, resuming: bool = False):
    """Return START or True when ready, False when something is missing, None when cancelled.

    resuming rechecks an interrupted setup without questions or installations
    and records what the developer had accepted but is still not installed.
    """
    return Setup(root, current, interactive=interactive, maestro_setup=maestro_setup,
                 playwright_setup=playwright_setup, config_file=config_file, local=local, language=language,
                 resuming=resuming).run()


class Setup:
    def __init__(self, root, current, *, interactive, maestro_setup, playwright_setup, config_file, local, language=None,
                 resuming=False):
        self.root = Path(root).resolve()
        self.config = copy.deepcopy(current)
        self.pref = self.config.setdefault('preferences', {})
        self.interactive, self.resuming = interactive, resuming
        self.maestro_setup, self.playwright_setup = maestro_setup, playwright_setup
        self.config_file, self.local = Path(config_file), Path(local)
        saved = self.pref.get('setup_language')
        self.lang = language or (saved if saved in ('en', 'fr') else system_language() if interactive else 'en')
        CURRENT_LANGUAGE.set(self.lang)
        self.first_time = self.pref.get('provider_mode') not in ('codex', 'claude', 'both')
        self.providers, self.catalog, self.database_source = {}, {}, None
        self.failures, self.statuses, self.blockers = {}, [], []
        self.changed = self.start_after = False
        self.newer_release = lambda: None
        self.progress = tools._load_progress(self.local, self.root)

    def t(self, english, french):
        return tools.tr(self.lang, english, french)

    def names(self, values):
        return ui.shorten(values, more=self.t('+{} more', '+{} autres'))

    def run(self):
        host_setup.refresh_tool_path()  # A tool installed a moment ago may not be on this terminal's PATH.
        if self.interactive and os.environ.get('GASTON_ENGINE_MODE') == 'central':
            self.newer_release = check_in_background()
        ui.heading_line(self.t('Gaston setup', 'Configuration de Gaston'), self.root.name)
        self.look()
        self.show_update()
        if self.interactive:
            if self.first_time and not any(self.providers.get(agent) in ('ready', 'unknown') for agent in ('claude', 'codex')):
                self.ask_assistant()
            for agent in self.required():
                self.prepare_provider(agent)
        self.suggest_models()
        if self.interactive and not self.agree():
            if self.changed or self.first_time:
                print(self.t('  Cancelled. Your configuration was not changed.',
                             '  Annulé. Votre configuration n’a pas été modifiée.'))
            return None
        self.begin()
        while True:
            self.failures.clear()
            if self.interactive:
                self.ask_first()
            self.install_hooks()
            self.work()
            answer = self.finish()
            if answer != 'retry':
                return answer

    def show_update(self):
        """Mention a newer release once, as soon as GitHub has answered."""
        found = self.newer_release()
        if found:
            self.newer_release = lambda: None
            ui.status_line('note', self.t('Gaston {} is available, you have {}. Update with: dev update',
                                          'Gaston {} est disponible, vous avez {}. Mise à jour avec : dev update').format(*found))

    # 1. Look ----------------------------------------------------------------

    def look(self):
        with ui.busy(self.t('Looking for the applications in this project', 'Recherche des applications du projet')):
            found = tools.discover_stacks(self.root)
            before = self.config
            project = before.get('project', {})
            self.config = {**before, 'project': {**project, **{
                kind.lower()+'_root': self.main_root(kind, found[kind.lower()], project.get(kind.lower()+'_root'))
                for kind in ('Java', 'Flutter')}}}
            self.config, _ = workspace_checks.refresh(self.root, self.config)
            self.pref = self.config['preferences']
            removed = workspace_checks.removed_copy_checks(self.root, before, self.config)
        self.read_applications()
        self.show_applications()
        if removed:
            ui.note(workspace_checks.removal_notice(removed, self.lang), indent=4)
        if host_setup.is_wsl() and str(self.root).startswith('/mnt/'):
            ui.status_line('note', self.t('This folder is on the Windows disk. A folder in your Linux home directory is faster and keeps credentials private.',
                                          'Ce dossier est sur le disque Windows. Un dossier de votre répertoire personnel Linux est plus rapide et garde les identifiants privés.'))
        with ui.busy(self.t('Checking the Git repositories', 'Vérification des dépôts Git')):
            from workspace_git import tracked_roots
            repos, _ = tracked_roots(self.root, self.config['project'])
        shown = [repo.relative_to(self.root).as_posix() if repo.is_relative_to(self.root) else str(repo) for repo in repos]
        ui.status_line('ok', 'Git', self.t('this folder', 'ce dossier') if shown == ['.'] else self.names(shown) if shown else
                       self.t('not used here, Gaston tracks file changes itself', 'non utilisé ici, Gaston suit lui-même les fichiers'))
        for agent in ('claude', 'codex') if self.first_time else self.providers_of(self.pref['provider_mode']):
            self.show_provider(agent)
        self.choose_mode()
        self.saved_database()

    def read_applications(self):
        """Tell from the recorded scan which kinds of application the project has."""
        project = self.config.get('project', {})
        found = project.get('discovered_roots', {})
        labels = [set(row['technologies']) for row in project.get('stack_inventory', [])]
        self.java_roots = found.get('java', [])
        self.java = project.get('java_root') or next(iter(self.java_roots), None)
        self.flutter = project.get('flutter_root') or next(iter(found.get('flutter', [])), None)
        self.native_backend = any(row & (native_stack.BACKENDS - {'Python'}) for row in labels)
        self.has_backend = self.java is not None or self.native_backend
        self.has_mobile = self.flutter is not None or any(row & native_stack.MOBILE for row in labels)
        self.has_web = bool(found.get('web'))

    def main_root(self, kind, found, saved):
        """Keep a valid saved choice or the only application. Several need no choice."""
        markers = ('pom.xml', 'build.gradle', 'build.gradle.kts') if kind == 'Java' else ('pubspec.yaml',)
        if isinstance(saved, str) and saved not in ('', '-'):
            folder = (self.root/saved).resolve()
            if kind == 'Java' and stack_inventory.is_android_build(folder, self.root):
                return found[0] if len(found) == 1 else None  # Saved before Android apps were told apart.
            if folder.is_relative_to(self.root) and any((folder/name).is_file() for name in markers):
                return saved
        return found[0] if len(found) == 1 else None

    def show_applications(self):
        names = {'Java / JVM': 'Java', 'Web frontend / full stack': 'Web', 'JavaScript / TypeScript package': 'JavaScript',
                 'Static website': self.t('Static site', 'Site statique'), 'Node.js backend': 'Node.js'}
        groups = {}
        for row in self.config['project'].get('stack_inventory', []):
            label = ', '.join(names.get(name, name) for name in row['technologies'])
            groups.setdefault(label, []).append(row['path'])
        if not groups:
            ui.status_line('note', self.t('No application yet. New ones are found automatically.',
                                          'Aucune application pour l’instant. Les nouvelles sont détectées automatiquement.'))
        for label, paths in sorted(groups.items()):
            shown = [self.t('this folder', 'ce dossier') if path == '.' else path for path in paths]
            ui.status_line('ok', f'{len(paths)} × {label}' if len(paths) > 1 else label, self.names(shown))

    def choose_mode(self):
        mode = self.pref.get('provider_mode')
        if self.first_time:
            # Earlier versions saved the two roles without a mode.
            roles = {self.pref.get('preferred_builder', self.pref.get('builder', 'codex')),
                     self.pref.get('preferred_reviewer', self.pref.get('reviewer', 'claude'))}
            mode = roles.pop() if len(roles) == 1 and roles <= {'codex', 'claude'} else 'both'
            usable = [agent for agent, state in self.providers.items() if state in ('ready', 'unknown')]
            if mode == 'both' and len(usable) == 1:
                mode = usable[0]  # One is enough. The other can be added in the plan.
        self.set_mode(mode)

    def set_mode(self, mode):
        self.pref['provider_mode'] = mode
        self.pref['builder'] = 'claude' if mode == 'claude' else 'codex'
        self.pref['reviewer'] = 'codex' if mode == 'codex' else 'claude'

    @staticmethod
    def providers_of(mode):
        return ('claude', 'codex') if mode == 'both' else (mode,)

    def required(self):
        return self.providers_of(self.pref['provider_mode'])

    def ask_assistant(self):
        """A newcomer has no usable assistant yet: explain the choice, then ask."""
        print()
        ui.note(self.t('Gaston works through Claude Code, Codex, or both. One is enough. Choose the one you have an account for.',
                       'Gaston travaille avec Claude Code, Codex ou les deux. Un seul suffit. Choisissez celui pour lequel vous avez un compte.'), indent=2, tone=None)
        both = self.t('Both: Claude leads, Codex builds', 'Les deux : Claude pilote, Codex développe')
        if menu.available():
            self.set_mode(menu.select([('claude', 'Claude Code', 'https://claude.ai'), ('codex', 'Codex', 'https://chatgpt.com'), ('both', both)]))
            return
        print('  1. Claude Code   https://claude.ai')
        print('  2. Codex         https://chatgpt.com')
        print('  3. ' + both)
        while (answer := input(self.t('  Choose 1, 2 or 3: ', '  Choisissez 1, 2 ou 3 : ')).strip()) not in ('1', '2', '3'):
            pass
        self.set_mode(('claude', 'codex', 'both')[int(answer) - 1])

    def roles(self):
        return (('reviewer', self.pref['reviewer']), ('builder', self.pref['builder']))

    def check_provider(self, agent):
        with ui.busy(self.t(f'Checking {agent.capitalize()}', f'Vérification de {agent.capitalize()}')):
            installed = tools.ok_bin(agent)
            signed_in = tools.check_auth(agent) if installed else False
            if installed and agent == 'codex':
                self.catalog = model_menu.codex_catalog_details()
        self.providers[agent] = 'ready' if signed_in else 'missing' if not installed else 'signed_out' if signed_in is False else 'unknown'
        return self.providers[agent]

    def show_provider(self, agent):
        text = {'ready': self.t('signed in', 'connecté'), 'missing': self.t('not installed', 'non installé'),
                'signed_out': self.t('not signed in', 'non connecté'),
                'unknown': self.t('sign-in could not be checked', 'connexion non vérifiable')}
        state = self.check_provider(agent)
        ui.status_line('ok' if state == 'ready' else 'note', agent.capitalize(), text[state])

    def provider_problem(self, agent):
        """Say what is missing and the command that fixes it."""
        name = agent.capitalize()
        if self.providers.get(agent) == 'missing':
            command = tools.install_command(agent)
            return self.t(f'{name} is not installed, so Gaston cannot start yet. Install it with: {command}',
                          f'{name} n’est pas installé, Gaston ne peut donc pas démarrer. Installez-le avec : {command}')
        command = 'codex login' if agent == 'codex' else 'claude auth login'
        return self.t(f'You are not signed in to {name}, so Gaston cannot start yet. Sign in with: {command}',
                      f'Vous n’êtes pas connecté à {name}, Gaston ne peut donc pas démarrer. Connectez-vous avec : {command}')

    def prepare_provider(self, agent):
        """Install or sign in to an assistant, each with its own question."""
        state = self.providers.get(agent) or self.check_provider(agent)
        if state in ('ready', 'unknown'):
            return
        print()
        if state == 'missing':
            needed = ['node', 'npm'] if agent == 'codex' and not tools.ok_bin('npm') else (
                ['curl'] if agent == 'claude' and not tools.ok_bin('curl') and os.name != 'nt' else [])
            host_setup.install(needed, interactive=True, ask=tools.yesno, lang=self.lang)
            if tools.install_agent(agent, interactive=True, lang=self.lang):
                state = self.check_provider(agent)
        if state == 'signed_out' and tools.yesno(self.t(f'Sign in to {agent.capitalize()} now?',
                                                         f'Se connecter à {agent.capitalize()} maintenant ?'),
                                                 default=True, interactive=True, lang=self.lang):
            command = ['codex', 'login'] if agent == 'codex' else ['claude', 'auth', 'login']
            ui.note(self.t('Your browser opens. Sign in there, then come back here. Ctrl+C skips this step.',
                           'Votre navigateur s’ouvre. Connectez-vous, puis revenez ici. Ctrl+C passe cette étape.'))
            try:
                tools.visible_run(command, label=self.t(f'{agent.capitalize()} sign-in', f'Connexion {agent.capitalize()}'), timeout=900)
            except KeyboardInterrupt:
                print()
            self.check_provider(agent)
        self.show_provider(agent)

    # 2. One plan ------------------------------------------------------------

    def model_problem(self, role, agent):
        """Say why a saved or missing model cannot be used, else None."""
        key = f'{agent}_{role}'
        model, verified = self.config['models'].get(key), self.config.get('codex_verified_pairs')
        if agent == 'codex' and not self.catalog:
            return (model+', ' if model else '') + self.t('Codex did not list its models', 'Codex n’a pas listé ses modèles')
        if not model:
            return self.t('choose a model', 'choisissez un modèle')
        if model_menu.model_selection_error(agent, model, catalog=self.catalog, verified=verified):
            return self.t(f'{model} is not available, choose another', f'{model} n’est pas disponible, choisissez-en un autre')
        effort = self.config['reasoning'].get(key)
        if effort not in model_menu.effort_choices(agent, model, catalog=self.catalog, verified=verified):
            return self.t(f'{model} does not offer {effort or "this"} effort', f'{model} ne propose pas l’effort {effort or "demandé"}')
        return None

    def suggest_models(self):
        """Fill only empty choices. A saved model or effort is never replaced."""
        self.config['models'] = {**dict.fromkeys(('codex_builder', 'codex_reviewer', 'claude_builder', 'claude_reviewer'), ''),
                                 **self.config.get('models', {})}
        self.config.setdefault('reasoning', {})
        model_menu.normalize_models(self.config)
        for role, agent in self.roles():
            key = f'{agent}_{role}'
            if not self.config['models'][key]:
                self.config['models'][key] = model_menu.recommended_model(agent, role, catalog=self.catalog) or ''
            if self.config['models'][key] and not self.config['reasoning'].get(key):
                self.config['reasoning'][key] = model_menu.configured_effort(self.config, agent, role, catalog=self.catalog)

    def change_model(self, role, agent, *, effort_only=False):
        key = f'{agent}_{role}'
        previous = self.config['models'].get(key, '')
        verified = self.config.get('codex_verified_pairs')
        try:
            model, effort = (previous, None) if effort_only else model_menu.pick_role_model(
                agent, role, previous, catalog=self.catalog, config=self.config, lang=self.lang)
            if effort is None:
                levels = model_menu.effort_choices(agent, model, catalog=self.catalog, verified=self.config.get('codex_verified_pairs', verified))
                saved = self.config['reasoning'].get(key, '') if model == previous else ''
                effort = model_menu.pick_effort(agent, role, model, saved, catalog=self.catalog, levels=levels, lang=self.lang)
        except model_menu.ModelCatalogUnavailable as exc:
            ui.note(translate(str(exc)), tone='amber')
            return
        self.config['models'][key], self.config['reasoning'][key] = model, effort

    def saved_database(self):
        engine = self.pref.get('database_engine')
        if not self.has_backend:
            self.database = 'none'
        elif engine in tools.DATABASE_ENGINES:
            self.database = engine
        else:
            roots = self.java_roots + [row['path'] for row in self.config['project'].get('stack_inventory', [])]
            self.database, self.database_source = detect_database(self.root, roots)

    def test_tools(self):
        """Test tools that fit this project, with the names shown in the plan."""
        return {name: label for name, label, fits in (
            ('browser', self.t('browser', 'navigateur'), self.has_web),
            ('database', self.t('database', 'base de données'), self.database != 'none'),
            ('mobile', 'mobile', self.has_mobile)) if fits}

    def extras(self):
        from project_layout import central_mode
        viewer = 'pgAdmin' if self.database == 'postgresql' else 'MySQL Workbench'
        return {name: label for name, label, fits in (
            ('dev_database', self.t('development database', 'base de développement'), self.database != 'none'),
            ('database_viewer', viewer, self.database != 'none'),
            ('accessibility', self.t('accessibility checks', 'contrôles d’accessibilité'), self.has_web and central_mode())) if fits}

    def wants(self, name):
        if name == 'later':  # Test tools of applications the project gains after setup.
            return self.pref.get(project_tools.LATER) is not False
        if name in self.test_tools():
            return name not in self.pref.get('setup_skipped_tests', [])
        return name in self.extras() and name in self.pref.get('setup_extras', [])

    def wanted(self, options):
        return ', '.join(label for name, label in options.items() if self.wants(name)) or self.t('none', 'aucun')

    def test_tools_text(self):
        now, later = self.test_tools(), self.wants('later')
        if not now:
            return self.t('added when an application needs them', 'ajoutés quand une application en a besoin') if later else self.t('none', 'aucun')
        return self.wanted(now) + (self.t(', others when needed', ', les autres au besoin') if later else '')

    def mode_text(self):
        return {'both': self.t('Claude leads, Codex builds', 'Claude pilote, Codex développe'),
                'claude': self.t('Claude leads and builds', 'Claude pilote et développe'),
                'codex': self.t('Codex leads and builds', 'Codex pilote et développe')}[self.pref['provider_mode']]

    def lines(self):
        """The plan as (label, value, change). A number in the menu selects a line."""
        rows = [(self.t('Language', 'Langue'), 'Français' if self.lang == 'fr' else 'English', self.change_language),
                (self.t('Assistants', 'Assistants'), self.mode_text(), self.change_mode)]
        for role, agent in self.roles():
            problem = self.model_problem(role, agent)
            key = f'{agent}_{role}'
            value = ui.paint(problem, 'amber') if problem else self.t(
                '{}, {} effort', '{}, effort {}').format(self.config['models'][key], self.config['reasoning'][key])
            newer = None if problem else model_menu.newer_model(agent, self.config['models'][key], catalog=self.catalog)
            if newer:
                value += self.t(f' (newer: {newer})', f' (plus récent : {newer})')
            rows.append((self.t('Lead model', 'Modèle pilote') if role == 'reviewer' else self.t('Build model', 'Modèle dév.'),
                         value, lambda role=role, agent=agent: self.change_model(role, agent)))
        if self.has_backend:
            value = DATABASE_NAMES.get(self.database, self.t('none', 'aucune'))
            if self.database_source:
                value += self.t(', found in ', ', trouvé dans ') + self.database_source
            elif self.database == 'none' and self.pref.get('database_engine') is None:
                value = self.t('none found in the project', 'aucune trouvée dans le projet')
            rows.append((self.t('Database', 'Base de données'), value, self.change_database))
        rows.append((self.t('Test tools', 'Outils de test'), self.test_tools_text(), self.change_tests))
        if self.extras():
            rows.append((self.t('Extras', 'Suppléments'), self.wanted(self.extras()), self.change_extras))
        if self.pref['reviewer'] == 'codex':
            relaxed = self.pref.get('codex_lead_tool_profile') == 'claude-v1'
            asks = self.pref.get('codex_lead_approval') == 'on-request'
            rows.append((self.t('Lead permission', 'Permissions'), self.t('Gaston tools without prompts', 'outils Gaston sans validation') if relaxed
                         else self.t('may ask you to approve', 'peut demander votre accord') if asks
                         else self.t('your Codex settings', 'vos réglages Codex'), self.change_permissions))
        return rows

    def agree(self):
        """Show the plan until it is accepted or cancelled. Return whether to go on."""
        while True:
            with ui.busy(self.t('Checking what is installed', 'Vérification des outils installés')):
                self.inspect_tools()
            rows = self.lines()
            broken = [(role, agent) for role, agent in self.roles() if self.model_problem(role, agent)]
            # Without a model list from Codex there is nothing to choose from.
            fixable = [(role, agent) for role, agent in broken if self.providers.get(agent) in ('ready', 'unknown')
                       and (agent == 'claude' or self.catalog)]
            work = bool(self.jobs or self.packages)
            fresh = self.first_time or self.progress.get('state') != 'ready'
            complete = not (fresh or work or broken or self.hooks_open or self.setting_open) and all(
                self.providers.get(agent) == 'ready' for agent in self.required())
            self.start_after = complete and not self.changed
            print()
            if self.start_after:
                ui.status_line('ok', self.t('Everything is ready. Nothing needs you.', 'Tout est prêt. Rien ne vous attend.'))
                accept, leave = self.t('start Gaston', 'démarrer Gaston'), self.t('close', 'fermer')
            else:
                ui.section(self.t('Suggested setup', 'Configuration proposée') if self.first_time else self.t('Your setup', 'Votre configuration'))
                accept = self.t('choose the model', 'choisir le modèle') if fixable else self.t('save', 'enregistrer') if complete else self.t('set it up', 'configurer') if work or fresh else self.t('continue', 'continuer')
                leave = self.t('cancel', 'annuler')
            print()
            pick = menu.available()
            for number, (label, value, _) in enumerate(rows, 1):
                print(f'  {label:<17} {value}' if pick else f'  {ui.paint(number, "blue")}  {label:<17} {value}')
            self.show_downloads()
            print()
            if pick:
                answer = self.pick({'': accept, 'c': self.t('change something', 'modifier un réglage'), 'q': leave})
                if answer == 'c':
                    # Escape shows the plan again, unchanged.
                    answer = menu.select([(str(number), label, value) for number, (label, value, _) in enumerate(rows, 1)], escape='back')
                    if answer == 'back':
                        continue
            else:
                answer = self.choose({'': accept, f'1-{len(rows)}': self.t('change a line', 'modifier une ligne'),
                                      'q': leave})
            if answer in ('q', 'quit', 'cancel', 'annuler'):
                return False
            if answer.isdigit() and 1 <= int(answer) <= len(rows):
                print()
                before = copy.deepcopy((self.config, self.lang, self.database))
                rows[int(answer) - 1][2]()
                self.changed = self.changed or before != (self.config, self.lang, self.database)
            elif answer == '' and fixable:
                role, agent = fixable[0]
                model = self.config['models'].get(f'{agent}_{role}')
                print()
                self.change_model(role, agent, effort_only=bool(model) and not model_menu.model_selection_error(
                    agent, model, catalog=self.catalog, verified=self.config.get('codex_verified_pairs')))
                self.changed = True
            elif answer in ('', 'go'):
                return True
            else:
                ui.note(self.t(f'Type a number from 1 to {len(rows)}, q, or press Enter.',
                               f'Tapez un numéro de 1 à {len(rows)}, q, ou appuyez sur Entrée.'), indent=2, tone='amber')

    def choose(self, options):
        """Return the key of one option. '' is what Enter does at once."""
        if menu.available():
            return self.pick(options)
        keys = '   '.join(ui.paint(f'[{key or self.t("Enter", "Entrée")}]', 'bold') + ' ' + text for key, text in options.items())
        print('  ' + keys)
        return input('  > ').strip().lower()

    @staticmethod
    def pick(options):
        """The same options to move through; the first one is what Enter does at once.

        Earlier releases took the number of a plan line here. It must not end
        up accepting the plan, so it moves to "Change something".
        """
        return menu.select([(key, text[:1].upper() + text[1:]) for key, text in options.items()],
                           letters={key: key for key in options if key} | (
                               {digit: 'c' for digit in '123456789'} if 'c' in options else {}), numbers=False)

    def show_downloads(self):
        if self.jobs:
            print()
            ui.section(self.t('To install and check', 'À installer et vérifier'))
            for job in self.jobs:
                print(f'  {job["title"]:<28} {job["purpose"]}')
                for command in job.get('commands', ()):
                    ui.note(command, indent=6)
        notes = []
        for agent in self.required():
            if self.providers.get(agent) in ('missing', 'signed_out'):
                notes.append(self.provider_problem(agent))
        if self.wants('database') and 'docker' not in self.packages:
            problem = host_setup.docker_problem(self.lang)
            if problem:
                notes.append(problem + self.t(' Until then, database tests stay blocked.', ' D’ici là, les tests de base de données restent bloqués.'))
        if self.packages:
            notes.append(self.t('System packages, asked separately: ', 'Paquets système, demandés à part : ') + ', '.join(self.packages) + '.')
        elif self.jobs:
            notes.append(self.t('No system packages. Your code is not changed.', 'Aucun paquet système. Votre code n’est pas modifié.'))
        if self.setting_open:
            notes.append(self.t('Isolated checks need a permission on Ubuntu, asked separately.', 'Les vérifications isolées ont besoin d’une autorisation sur Ubuntu, demandée à part.'))
        if self.hooks_open and all(self.providers.get(agent) in ('ready', 'unknown') for agent in self.required()):
            notes.append(self.t('First, Codex asks you to approve Gaston’s hooks.', 'D’abord, Codex vous demande d’approuver les hooks Gaston.'))
        if notes:
            print()
        for note in notes:
            ui.note(note, indent=2)

    def change_language(self):
        self.lang = tools.choose_language(self.lang)
        CURRENT_LANGUAGE.set(self.lang)

    def change_mode(self):
        modes = ('both', 'claude', 'codex')
        labels = (self.t('Claude leads, Codex builds (recommended)', 'Claude pilote, Codex développe (recommandé)'),
                  self.t('Claude only', 'Claude seul'), self.t('Codex only', 'Codex seul'))
        if menu.available():
            current = self.pref['provider_mode']
            mode = menu.select(list(zip(modes, labels)), default=current, escape=current)
            mode = None if mode == current else mode
        else:
            for number, label in enumerate(labels, 1):
                print(f'  {number}. {label}')
            answer = input(self.t('  Choose 1, 2 or 3 [default: current]: ', '  Choisissez 1, 2 ou 3 [défaut : actuel] : ')).strip()
            mode = modes[int(answer) - 1] if answer in ('1', '2', '3') else None
        if mode:
            self.set_mode(mode)
            for agent in self.required():
                self.prepare_provider(agent)
            self.suggest_models()

    def change_database(self):
        self.database = tools.select_database_engine({'database_engine': self.database}, interactive=True, lang=self.lang, change=True)
        self.database_source = None
        self.pref['database_engine'] = self.database

    def toggle(self, options, explain=None):
        """Switch options on and off. Return the names that are on."""
        chosen = {name for name in options if self.wants(name)}
        if menu.available():
            return menu.toggle([(name, label, explain[name] if explain else '') for name, label in options.items()], chosen)
        while True:
            for number, (name, label) in enumerate(options.items(), 1):
                state = self.t('on', 'oui') if name in chosen else self.t('off', 'non')
                print(f'  {number}  {label:<26} {state}' + (f'   {explain[name]}' if explain else ''))
            answer = input(self.t('  Number to switch, Enter when done: ', '  Numéro à basculer, Entrée pour terminer : ')).strip()
            if not answer:
                return chosen
            if answer.isdigit() and 1 <= int(answer) <= len(options):
                chosen ^= {list(options)[int(answer) - 1]}

    def change_tests(self):
        options = self.test_tools()
        chosen = self.toggle({**options, 'later': self.t('for applications added later', 'pour les futures applications')})
        self.pref[project_tools.LATER] = 'later' in chosen
        others = [name for name in self.pref.get('setup_skipped_tests', []) if name not in options]
        self.pref['setup_skipped_tests'] = others + [name for name in options if name not in chosen]

    def change_extras(self):
        options = self.extras()
        chosen = self.toggle(options, {
            'dev_database': self.t('a local database for your own work, separate from tests', 'une base locale pour votre travail, séparée des tests'),
            'database_viewer': self.t('desktop program to browse databases', 'programme pour parcourir les bases'),
            'accessibility': self.t('automatic checks in screenshot reviews', 'contrôles automatiques dans les revues d’écran')})
        others = [name for name in self.pref.get('setup_extras', []) if name not in options]
        self.pref['setup_extras'] = others + [name for name in options if name in chosen]

    def change_permissions(self):
        pref = self.pref
        pref['codex_lead_tool_profile'] = tools.select_codex_lead_tool_profile(pref, interactive=True, lang=self.lang, change=True)
        if pref['codex_lead_tool_profile'] == 'native':
            pref['codex_lead_approval'] = tools.select_codex_lead_approval(pref, interactive=True, lang=self.lang, change=True)
            # An explicit change also revokes the narrower grants chosen earlier.
            pref['codex_routine_tools'] = pref['codex_browser_tools'] = 'native'

    # What the plan has to do -----------------------------------------------

    def inspect_tools(self):
        """Find what is missing for the current choices; install nothing."""
        jobs = self.inspect_tests()
        self.serena_ready = serena_tools.supported(serena_tools.executable(self.root))
        self.hooks_open = 'codex' in self.required() and self.codex_review_open()
        from network_isolation import unavailable_reason
        self.setting_open = (self.has_backend or self.has_web) and linux_userns.needs_permission(unavailable_reason)
        self.jobs = self.plan_jobs(jobs)

    def inspect_tests(self):
        """Find what the wanted test tools still need, as jobs and system packages."""
        lead = tools.lead_mcp_agents(self.pref)
        database = self.database if self.wants('database') else 'none'
        e2e = self.pref.get('mobile_e2e', 'maestro')
        self.backend = tools.backend_test_readiness(self.root, self.java, database=database, native_backend=self.native_backend) if self.has_backend else {}
        self.mobile = tools.mobile_test_readiness(e2e, flutter=self.flutter, lead_agents=lead) if self.wants('mobile') else {}
        from playwright_tools import setup_readiness
        self.web = setup_readiness(self.root) if self.wants('browser') else {}
        packages = tools.backend_packages(self.root, self.java, self.backend, database=database) if self.has_backend else []
        packages += native_stack.missing_system_tools(self.root)
        if self.mobile.get('Java >= 17') is False:
            packages.append('java')
        if e2e == 'maestro' and self.mobile.get('Maestro CLI') is False and not tools.ok_bin('curl'):
            packages.append('curl')
        packages += [name for key, name in (('Node.js 20+', 'node'), ('npm', 'npm'), ('npx', 'npm')) if self.web.get(key) is False]
        # What no package manager here can install stays a hint and holds nothing up.
        _, self.by_hand = host_setup.plan(packages)
        self.packages = [name for name in dict.fromkeys(packages) if name not in self.by_hand]
        return self.test_jobs(database, e2e, lead)

    def codex_review_open(self):
        from native_hooks import hook_configuration_issues
        return bool(hook_configuration_issues(self.root)) or readiness.codex_hooks_need_review(self.shared(), self.progress)

    def test_jobs(self, database, e2e, lead):
        jobs = []

        def add(name, title, purpose, label, work):
            jobs.append({'name': name, 'title': title, 'purpose': purpose, 'label': label, 'work': work})

        if database != 'none':
            engine = DATABASE_NAMES[database]
            tested, _ = tools.database_check(database, run=False, progress=self.progress, save_progress=self.save_progress)
            if not tested:
                add('database', self.t(f'{engine} for Docker', f'{engine} pour Docker'), self.t('database tests', 'tests de base de données'),
                    self.t(f'Testing {engine}', f'Test de {engine}'), lambda: self.outcome(tools.database_check(
                        database, run=True, progress=self.progress, save_progress=self.save_progress)))
        if self.web and not all(self.web.values()):
            add('browser', self.t('Playwright and Chromium', 'Playwright et Chromium'), self.t('browser tests', 'tests navigateur'),
                self.t('Installing browser tests', 'Installation des tests navigateur'), lambda: self.install_browser(lead))
        if e2e == 'maestro' and self.mobile and not all(ok for name, ok in self.mobile.items() if name.startswith('Maestro') or name.endswith('MCP')):
            add('mobile', 'Maestro', self.t('mobile tests', 'tests mobiles'), self.t('Installing Maestro', 'Installation de Maestro'),
                lambda: None if self.maestro_setup(install=not self.mobile['Maestro CLI'], yes=True, language=self.lang,
                                                   register_mcp=True, agents=lead) else 'incomplete')
        return jobs

    def plan_jobs(self, tests):
        jobs = []

        def add(name, title, purpose, label, work, **more):
            jobs.append({'name': name, 'title': title, 'purpose': purpose, 'label': label, 'work': work, **more})

        jobs += [job for job in tests if job['name'] == 'database']
        if not self.serena_ready:
            add('serena', 'Serena',
                self.t('code search for the assistants', 'recherche de code pour les assistants')
                + ('' if self.serena_required() else self.t(', recommended', ', recommandé')),
                self.t('Installing Serena', 'Installation de Serena'),
                lambda: None if readiness.serena(self.shared(ask=lambda *_a, **_k: True), required=self.serena_required()) else 'incomplete')
        jobs += [job for job in tests if job['name'] != 'database']
        for path, commands in native_stack.missing_commands(self.root):
            name = self.root.name if path == '.' else path
            add('packages:'+path, self.t(f'Packages of {name}', f'Paquets de {name}'),
                self.t('may run this project’s own scripts', 'peut lancer les scripts de ce projet'),
                self.t(f'Installing the packages of {name}', f'Installation des paquets de {name}'),
                lambda path=path, commands=commands: native_stack.install_dependencies(self.root/path, commands),
                commands=[shlex.join(command) for command in commands])
        if self.wants('dev_database') and self.development_database().probe(self.root).get('status') != 'ready':
            add('dev_database', self.t('Development database', 'Base de développement'), self.t('for your own work', 'pour votre travail'),
                self.t('Preparing the development database', 'Préparation de la base de développement'), self.prepare_development_database)
        if self.wants('accessibility') and not self.accessibility_ready():
            add('accessibility', 'axe-core', self.t('accessibility checks', 'contrôles d’accessibilité'),
                self.t('Installing accessibility checks', 'Installation des contrôles d’accessibilité'), self.install_accessibility)
        return jobs

    def outcome(self, result):
        ready, reason = result
        reason = host_setup.docker_problem(self.lang) or reason
        print(reason)
        return None if ready else translate(reason)

    def install_browser(self, lead):
        from playwright_tools import setup_readiness
        self.playwright_setup(self.root, active_agents=lead, interactive=True, approved=True)
        self.web = setup_readiness(self.root)
        return None if all(self.web.values()) else 'incomplete'

    def development_database(self):
        import development_db
        import development_mysql
        return development_db if self.database == 'postgresql' else development_mysql

    def prepare_development_database(self):
        state = self.development_database().provision(self.root, host_setup.local_docker())
        return None if state.get('status') == 'ready' else state.get('reason', 'incomplete')

    def accessibility_ready(self):
        import ui_quality
        return bool(ui_quality._read(self.root/'.gaston/local/ui-tools.json').get('accessibility') == 'available')

    def install_accessibility(self):
        import ui_quality
        report = ui_quality.reconcile(self.root, ask=lambda: True, ask_again=True)
        return None if report.get('accessibility') == 'available' else 'incomplete'

    # 3. What needs the developer -------------------------------------------

    def begin(self):
        """Save the accepted choices before anything is installed."""
        self.local.mkdir(parents=True, exist_ok=True)
        self.pref['setup_language'] = self.lang
        if self.database != 'none':
            self.pref['database_engine'] = self.database  # An undetected one stays open for a later setup.
        self.pref.setdefault('mobile_e2e', 'maestro')
        if self.pref['mobile_e2e'] not in ('maestro', 'patrol', 'integration_test', 'none'):
            self.pref['mobile_e2e'] = 'maestro'
        self.pref.pop('postgres_integration_required', None)
        self.pref['models_configured'] = not any(self.model_problem(role, agent) for role, agent in self.roles())
        if self.pref['reviewer'] == 'codex':
            self.pref.setdefault('codex_lead_tool_profile', 'native')
            self.pref.setdefault('codex_lead_approval', 'inherit')
        self.config.setdefault('policy_files', [])  # A domain policy needs the developer's selection.
        self.config.setdefault('checks', [])
        self.serena_required()
        if self.interactive:
            self.pref[project_tools.LATER] = self.wants('later')
            self.progress['installing'] = [job['name'] for job in self.jobs]
        self.progress.update(state='in_progress', language=self.lang)
        tools._atomic_json(self.config_file, self.config)
        self.save_progress()
        tools._atomic_json(self.local/'setup-status.json', {
            'ready': False, 'project': str(self.root), 'language': self.lang, 'state': 'in_progress'})

    def save_progress(self):
        self.progress['updated_at'] = dt.datetime.now(dt.timezone.utc).isoformat(timespec='seconds')
        tools._atomic_json(self.local/'setup-progress.json', self.progress)

    def serena_required(self):
        """New projects need Serena. One that worked before stays usable without it."""
        if 'serena_required' not in self.progress:
            try:
                status = json.loads((self.local/'setup-status.json').read_text(encoding='utf-8'))
            except (OSError, ValueError):
                status = {}
            finished = isinstance(status, dict) and status.get('ready') is True and status.get('project') == str(self.root)
            self.progress['serena_required'] = not (finished or self.progress.get('state') == 'ready')
        return self.progress['serena_required']

    def shared(self, ask=None):
        """Steps an existing project can also need after an update; see readiness.py."""
        return readiness.Context(self.root, self.config, self.local, interactive=self.interactive, lang=self.lang, ask=ask or tools.yesno)

    def prepare_machine(self):
        """System packages and Docker, which the test tools need; each asks first."""
        host_setup.install(self.packages, interactive=True, ask=tools.yesno, lang=self.lang)
        if self.wants('database') and not host_setup.daemon_id(host_setup.local_docker()):
            if not tools.ok_bin('docker'):
                host_setup.offer_mac_docker_install(interactive=True, ask=tools.yesno, lang=self.lang)
            host_setup.offer_docker_start(interactive=True, ask=tools.yesno, lang=self.lang)

    def ask_first(self):
        self.prepare_machine()
        if self.wants('database_viewer'):
            if self.database == 'postgresql':
                host_setup.offer_pgadmin(interactive=True, ask=tools.yesno, lang=self.lang)
            else:
                host_setup.offer_workbench(interactive=True, ask=tools.yesno, lang=self.lang)
        if self.has_backend or self.has_web:
            readiness.isolated_checks(self.shared())

    def install_hooks(self):
        """Write the project hooks; only Codex itself can record their approval."""
        from native_hooks import hook_configuration_issues, install_native_hooks, refresh_central_provider_hooks
        # Repair version-pinned hooks on every run, even when the project was
        # configured by an older engine.
        refresh_central_provider_hooks(self.root)
        self.hook_issues = hook_configuration_issues(self.root)
        if self.interactive and self.hook_issues and all(self.providers.get(agent) == 'ready' for agent in self.required()):
            try:
                install_native_hooks(self.root, approve=True)
            except (OSError, ValueError) as exc:
                ui.note(str(exc), tone='amber')
            self.hook_issues = hook_configuration_issues(self.root)
        self.codex_trust = None
        if 'codex' in self.required() and not self.hook_issues:
            opened = []

            def ask(question, **options):
                opened.append(tools.yesno(question, **options))
                return opened[-1]
            self.codex_trust = readiness.codex_hooks(self.shared(ask=ask), self.progress)
            if any(opened):
                self.show_summary()

    def show_summary(self):
        """Codex can clear the terminal, so repeat what was agreed."""
        print()
        ui.heading_line(self.t('Gaston setup', 'Configuration de Gaston'), self.root.name)
        for label, value, _ in self.lines():
            ui.status_line('ok', label, value)
        if self.codex_trust.get('status') == 'trust_recorded':
            ui.status_line('ok', self.t('Codex hooks', 'Hooks Codex'), self.t('approved', 'approuvés'))

    # 4. Work without questions ----------------------------------------------

    def work(self):
        with ui.busy(self.t('Checking what is installed', 'Vérification des outils installés')):
            self.inspect_tools()  # A package installed a moment ago changes the list.
        jobs = [*(self.jobs if self.interactive else ()),
                {'name': 'final', 'label': self.t('Final check', 'Vérification finale'), 'work': self.final_check}]
        self.failures.update(self.run_jobs(
            jobs, self.t('Setting up. Nothing else needs you.', 'Configuration en cours. Rien d’autre ne vous attend.')
            if self.interactive and self.jobs else self.t('Checking', 'Vérification')))

    def run_jobs(self, jobs, heading):
        """Run jobs behind a checklist. Return {name: (label, reason)} for the ones that failed."""
        failures = {}
        path = self.local/LOG
        path.unlink(missing_ok=True)
        with open(os.open(path, os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o600), 'r+', encoding='utf-8', errors='replace') as log:
            print()
            ui.section(heading)
            checklist = ui.Checklist([job['label'] for job in jobs], log)
            for index, job in enumerate(jobs):
                start = log.seek(0, os.SEEK_END)
                try:
                    reason = checklist.run(index, job['work'])
                except (OSError, ValueError, RuntimeError) as exc:
                    reason = str(exc) or type(exc).__name__
                if reason:
                    log.flush()
                    log.seek(start)
                    text = log.read()
                    failures[job['name']] = (job['label'], explain_failure(text, self.lang) if reason == 'incomplete' else reason)
        return failures

    def mark(self, name, good, action, *, optional=False):
        self.statuses.append({'name': name, 'status': 'OK' if good else 'OPTIONAL' if optional else 'MISSING', 'action': None if good else action})
        if not good and not optional and action not in self.blockers:
            self.blockers.append(action)

    def final_check(self):
        """Probe everything again and record it. Never trust an installer's exit code."""
        self.statuses, self.blockers = [], []
        tr, mark = self.t, self.mark
        mark('Git installed', tools.ok_bin('git'), tr('Optional for projects without Git', 'Facultatif pour les projets sans Git'), optional=True)
        mark('Python >= 3.10', sys.version_info >= (3, 10), tr('Install Python 3.10 or newer.', 'Installez Python 3.10 ou plus récent.'))
        from workspace_git import prepare_tracking
        try:
            prepare_tracking(self.root, self.config['project'])
            mark('Workspace change tracking', True, '')
        except (OSError, ValueError, RuntimeError) as exc:
            mark('Workspace change tracking', False, tr('File changes cannot be tracked: ', 'Suivi des fichiers impossible : ') + str(exc))
        for agent in self.required():
            state = self.providers.get(agent)
            mark(f'{agent} CLI', state != 'missing', self.provider_problem(agent))
            if state != 'missing':
                mark(f'{agent} authentication', state == 'ready', self.provider_problem(agent))
        if all(self.providers.get(agent) != 'missing' for agent in self.required()):
            tools.validate_selected_models(self.config, [(role, agent) for role, agent in self.roles()], mark)
        blocked = tr('Checks that need it stay blocked.', 'Les vérifications qui en dépendent restent bloquées.')
        for prefix, report in (('Backend', self.backend_again()), ('Mobile', self.mobile_again()), ('Web', self.web)):
            for tool, ready in report.items():
                mark(f'{prefix} {tool}', ready, blocked, optional=True)
        self.isolation = None
        if self.has_backend or self.has_web:
            from network_isolation import unavailable_reason
            self.isolation = unavailable_reason()
            if self.isolation and linux_userns.restricted():
                self.isolation += '. ' + linux_userns.blocked_hint()
            mark('Offline managed verification', self.isolation is None, self.isolation, optional=True)
        if self.wants('database'):
            tested, reason = tools.database_check(self.database, run=False, progress=self.progress, save_progress=self.save_progress)
            mark(f'Disposable {DATABASE_NAMES[self.database]} smoke test', tested, reason, optional=True)
        self.config, _ = workspace_checks.refresh(self.root, self.config)
        self.pref = self.config['preferences']
        tools._atomic_json(self.config_file, self.config)
        self.refresh_skills()
        # Hooks are installed once the assistants work; until then that is the only thing to fix.
        waiting = any(self.providers.get(agent) != 'ready' for agent in self.required())
        mark('Registered-session hooks', not self.hook_issues, tr('Gaston’s project hooks are not installed: ', 'Les hooks Gaston du projet ne sont pas installés : ')
             + '; '.join(self.hook_issues), optional=waiting)
        mark('Serena semantic code tools', serena_tools.supported(serena_tools.executable(self.root)),
             tr('Serena, the code search Gaston needs, is not installed.', 'Serena, la recherche de code requise par Gaston, n’est pas installée.'),
             optional=not self.serena_required())
        return None

    def backend_again(self):
        database = self.database if self.wants('database') else 'none'
        return tools.backend_test_readiness(self.root, self.java, database=database, native_backend=self.native_backend) if self.has_backend else {}

    def mobile_again(self):
        if not self.wants('mobile'):
            return {}
        return tools.mobile_test_readiness(self.pref.get('mobile_e2e', 'maestro'), flutter=self.flutter, lead_agents=tools.lead_mcp_agents(self.pref))

    def refresh_skills(self):
        """Refresh Gaston's own skills. Extras were already decided in the plan."""
        from project_layout import central_mode
        if not central_mode():
            return
        import ui_quality
        try:
            report = ui_quality.reconcile(self.root, ask=(lambda: False) if self.interactive else None)
            for provider, status in report.get('skills', {}).items():
                self.mark('UI/UX skill '+provider, status == 'ready', 'Managed skill unavailable or customized', optional=True)
        except (OSError, ValueError) as exc:
            print('Gaston UI tooling setup incomplete: '+str(exc))

    # 5. The result ----------------------------------------------------------

    def readiness_of_tests(self):
        """Count the project's checks and group the reasons for the ones that cannot run."""
        ready, reasons = 0, {}
        for check in self.config.get('checks', []):
            command = check.get('command') or []
            folder = (self.root/check.get('cwd', '.')).resolve()
            flag = check.get('when_path_exists')
            if not command or not folder.is_relative_to(self.root) or not folder.is_dir() or (flag and not (folder/flag).exists()):
                continue
            binary = command[0]
            if not ((folder/binary).is_file() if binary.startswith('./') else shutil.which(binary)):
                reason = self.t(f'waiting for {binary}, which is not installed', f'en attente de {binary}, non installé')
            elif not workspace_checks.runner_preflight(self.root, check)[0]:
                reason = self.t('waiting for Playwright Test in their own project', 'en attente de Playwright Test dans leur projet')
            else:
                ready += 1
                continue
            reasons[reason] = reasons.get(reason, 0) + 1
        return ready, reasons

    def not_installed(self):
        """What an interrupted setup was going to install and did not."""
        names = self.progress.get('installing')
        if names is None:  # Interrupted by v2.8.0 or older, which saved an approval for each kind of test.
            kinds = {'backend': 'database', 'mobile': 'mobile', 'web': 'browser'}
            names = [kinds.get(key.split(':')[0]) for key, given in self.progress.get('approvals', {}).items() if given]
        return [job['title'] for job in self.jobs if job['name'] in names]

    def finish(self):
        ready = not self.blockers
        unfinished = self.not_installed() if self.resuming else []
        self.progress.pop('installing', None)
        tools._atomic_json(self.local/'setup-status.json', {
            'ready': ready, 'language': self.lang, 'tool_name': tools.TOOL_NAME, 'checks': self.statuses, 'blockers': self.blockers,
            'unfinished': unfinished, 'mobile_app_present': self.flutter is not None, 'preferences': self.pref, 'project': str(self.root)})
        self.progress['state'] = 'ready' if ready else 'incomplete'
        if ready:
            self.progress['serena_required'] = False
        self.save_progress()
        failed = {name: value for name, value in self.failures.items() if name != 'serena' or ready}
        if self.interactive:
            # What the plan covered is settled. Kinds of test that appear later are still open.
            project_tools.record(self.root, {name: project_tools.entry('failed', reason=self.failures[name][1], told=True)
                                             if name in self.failures else project_tools.entry('ready', told=True)
                                             for name in self.test_tools() if self.wants(name)})
        titles = {'browser': self.t('browser tests', 'les tests navigateur'), 'database': self.t('database tests', 'les tests de base de données'),
                  'mobile': self.t('mobile tests', 'les tests mobiles')}
        print()
        if not ready:
            ui.heading_line(self.t('Gaston is not ready yet', 'Gaston n’est pas encore prêt'))
            for action in self.blockers:
                ui.status_line('failed', translate(action))
            if 'serena' in self.failures:
                ui.note(self.failures['serena'][1], tone=None)
        else:
            missing = [titles[name] for name in failed if name in titles]
            ui.heading_line(self.t('Gaston is ready', 'Gaston est prêt')
                            + (self.t(', except ', ', sauf ') + ', '.join(missing) if missing else ''))
            ui.note(self.mode_text() + '.', indent=2, tone=None)
        for name, (label, reason) in failed.items():
            ui.status_line('failed', label)
            ui.note(reason, tone=None)
            if name in titles:
                ui.note(self.t('Until this is fixed, these checks show as blocked, never as passed.',
                               'D’ici là, ces vérifications apparaissent bloquées, jamais validées.'))
        self.show_limits()
        self.show_update()
        if not self.interactive:
            print('  ' + (self.t('Run dev to start.', 'Lancez dev pour démarrer.') if ready else
                          self.t('Run dev init in a terminal to finish.', 'Lancez dev init dans un terminal pour terminer.')))
            return ready
        if ready and self.start_after and not failed:
            return START
        ui.note(self.t('Full log: ', 'Journal complet : ') + (self.local/LOG).relative_to(self.root).as_posix(), indent=2)
        print()
        options = {'': self.t('start Gaston', 'démarrer Gaston') if ready else self.t('close', 'fermer')}
        if failed or not ready:
            options['r'] = self.t('try again', 'réessayer')
        if ready:
            options['q'] = self.t('close', 'fermer')
        while True:
            answer = self.choose(options)
            if answer == 'r' and 'r' in options:
                for agent in self.required():
                    self.prepare_provider(agent)
                self.suggest_models()
                return 'retry'
            if answer == 'q' or (answer == '' and not ready):
                return ready
            if answer == '':
                return START

    def show_limits(self):
        if self.interactive and not self.test_tools():
            ui.status_line('note', self.t('No test tools were needed yet.', 'Aucun outil de test n’était encore nécessaire.'))
            ui.note(self.t('When you add a web app, a mobile app or a database, Gaston installs its test tools in the background and tells you.',
                           'Quand vous ajouterez une application web, mobile ou une base de données, Gaston installera ses outils de test en arrière-plan et vous le dira.')
                    if self.wants('later') else
                    self.t('When you add an application, dev names the test tools it needs.',
                           'Quand vous ajouterez une application, dev nommera les outils de test nécessaires.'))
        codex = self.codex_trust or {}
        if 'codex' in self.required() and not self.hook_issues and self.interactive and (
                codex.get('status') != 'trust_recorded' or tools.codex_review_needed(self.root, self.progress, codex)):
            ui.status_line('note', self.t('Codex skips Gaston’s hooks until you approve them.', 'Codex ignore les hooks Gaston jusqu’à votre accord.'))
            ui.note(self.t('Until then its edits to private files such as .env are not blocked.',
                           'D’ici là, ses modifications de fichiers privés comme .env ne sont pas bloquées.'))
        from network_isolation import isolation_implemented
        if self.isolation and not isolation_implemented():
            ui.status_line('note', self.t('Backend, API and browser checks linked to tasks run directly on this computer.',
                                          'Les vérifications backend, API et navigateur liées aux tâches s’exécutent directement sur cet ordinateur.'))
            ui.note(self.t('Gaston cannot isolate them on this system. It asks you each time, and runs nothing without your yes.',
                           'Gaston ne peut pas les isoler sur ce système. Il vous demande à chaque fois et ne lance rien sans votre accord.'))
        elif self.isolation:
            ui.status_line('note', self.t('Backend, API and browser checks linked to tasks stay blocked on this machine.',
                                          'Les vérifications backend, API et navigateur liées aux tâches restent bloquées sur cette machine.'))
            if linux_userns.restricted():
                ui.note(self.t(f'Ubuntu blocks them until Gaston has its own permission. See {linux_userns.GUIDE}',
                               f'Ubuntu les bloque tant que Gaston n’a pas sa propre autorisation. Voir {linux_userns.GUIDE}'))
            else:
                ui.note(translate(self.isolation))
        if self.wants('dev_database') and 'dev_database' not in self.failures:
            state = self.development_database().probe(self.root)
            if state.get('status') == 'ready':
                ui.status_line('ok', self.t('Development database', 'Base de développement'),
                               f"{state['host']}:{state['port']}, {state['database']}", width=22)
                ui.note(self.t('Credentials: ', 'Identifiants : ') + state['credentials_file'])
        if self.by_hand:
            ui.status_line('note', self.t('To install yourself, if you need it: ', 'À installer vous-même, si besoin : ') + ', '.join(self.by_hand))
            guidance = host_setup.manual_guidance(self.by_hand, self.lang)
            if guidance:
                ui.note(guidance)
        ready, reasons = self.readiness_of_tests()
        if ready or reasons:
            total = sum(reasons.values())
            ui.status_line('note' if reasons else 'ok', self.t(f'Project tests: {ready} ready', f'Tests du projet : {ready} ' + ('prêts' if ready > 1 else 'prêt'))
                           + (self.t(f', {total} not ready', f', {total} non ' + ('prêts' if total > 1 else 'prêt')) if total else ''))
            for reason, count in sorted(reasons.items(), key=lambda item: -item[1]):
                ui.note(f'{count} {reason}')
