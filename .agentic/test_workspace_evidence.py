"""Ordinary repository contents must never make the review evidence unavailable."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import acceptance_audit
import documentation_review
import orchestration
import workspace_git


class Repository(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.git('init', '-q')
        self.git('config', 'user.name', 'Test')
        self.git('config', 'user.email', 'test@example.invalid')
        self.write('app/main.py', 'value = 1\n' * 30)
        self.git('add', '.')
        self.git('commit', '-qm', 'initial')

    def git(self, *args, cwd=None):
        subprocess.run(['git', *args], cwd=cwd or self.root, check=True, capture_output=True)

    def write(self, name, text):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
        return path

    def link(self, name, target):
        try:
            (self.root/name).symlink_to(target)
        except (NotImplementedError, OSError):
            self.skipTest('Host forbids symbolic links')

    def fingerprint(self):
        value = workspace_git.fingerprint(self.root)
        self.assertIsNotNone(value)
        return value


class FingerprintTests(Repository):
    def test_large_untracked_file_is_bound_by_content(self):
        path = self.root/'data.bin'
        with patch.object(workspace_git, 'INLINE_UNTRACKED_BYTES', 1024):
            path.write_bytes(b'a' * 4096)
            first = self.fingerprint()
            self.assertEqual(self.fingerprint(), first)
            path.write_bytes(b'b' * 4096)
            self.assertNotEqual(self.fingerprint(), first)

    def test_unchanged_large_file_is_read_once(self):
        with patch.object(workspace_git, 'INLINE_UNTRACKED_BYTES', 1024):
            path = self.root/'data.bin'
            path.write_bytes(b'a' * 4096)
            first = self.fingerprint()
            with patch.object(Path, 'open', side_effect=AssertionError('read again')):
                self.assertEqual(self.fingerprint(), first)

    def test_directory_link_is_bound_without_being_followed(self):
        self.link('current', 'app')
        first = self.fingerprint()
        self.assertEqual(workspace_git.existing_changes(self.root), {'current': 'symlink:app'})
        self.assertEqual(workspace_git.changed_paths(self.root), ['current'])
        self.assertIn('symbolic link to app', workspace_git.review_evidence(self.root)[0])
        (self.root/'current').unlink()
        self.link('current', 'elsewhere')
        self.assertNotEqual(self.fingerprint(), first)

    def test_nested_repository_is_reviewed_once_as_its_own(self):
        self.write('libs/inner/lib.py', 'x = 1\n')
        inner = self.root/'libs/inner'
        self.git('init', '-q', cwd=inner)
        self.git('add', '.', cwd=inner)
        self.git('-c', 'user.name=T', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'i', cwd=inner)
        first = self.fingerprint()
        self.assertEqual(workspace_git.changed_paths(self.root), [])
        self.write('libs/inner/lib.py', 'x = 2\n')
        self.assertNotEqual(self.fingerprint(), first)
        self.assertEqual(workspace_git.changed_paths(self.root), ['libs/inner/lib.py'])

    def test_undiscovered_nested_repository_is_still_bound(self):
        self.write('.vendor/inner/lib.py', 'x = 1\n')
        self.git('init', '-q', cwd=self.root/'.vendor/inner')
        first = self.fingerprint()
        self.write('.vendor/inner/lib.py', 'x = 2\n')
        self.assertNotEqual(self.fingerprint(), first)

    def test_a_scaffolded_repository_without_commits_is_new_source(self):
        self.write('tool/main.rs', 'fn main() {}')
        self.git('init', '-q', cwd=self.root/'tool')
        first = self.fingerprint()
        self.assertEqual(workspace_git.changed_paths(self.root), ['tool/main.rs'])
        self.assertIn('fn main', workspace_git.review_evidence(self.root)[0])
        self.write('tool/main.rs', 'fn main() { }')
        self.assertNotEqual(self.fingerprint(), first)

    def test_test_runs_do_not_invalidate_their_own_evidence(self):
        first = self.fingerprint()
        for name in ('app/__pycache__/main.pyc', '.pytest_cache/v/lastfailed', 'web/.next/build.json',
                     'web/test-results/last.json'):
            self.write(name, 'generated')
        self.assertEqual(self.fingerprint(), first)
        self.assertEqual(workspace_git.changed_paths(self.root), [])
        self.assertTrue(workspace_git.clean(self.root))

    def test_a_committed_cache_name_stays_visible(self):
        path = self.write('test-results/expected.json', '1')
        self.git('add', '.')
        self.git('commit', '-qm', 'golden results')
        first = self.fingerprint()
        path.write_text('2')
        self.assertNotEqual(self.fingerprint(), first)
        self.assertEqual(workspace_git.changed_paths(self.root), ['test-results/expected.json'])
        self.assertFalse(workspace_git.clean(self.root))

    def test_a_move_reports_both_paths(self):
        self.git('mv', 'app/main.py', 'app/start.py')
        self.assertEqual(workspace_git.changed_paths(self.root), ['app/main.py', 'app/start.py'])
        changes = workspace_git.existing_changes(self.root)
        self.assertEqual(changes['app/main.py'], 'deleted')
        self.assertEqual(workspace_git.changed_existing_files(self.root, changes), [])


class OutputFolderTests(Repository):
    """build, dist and target are output, except for source that no build writes there."""

    def setUp(self):
        super().setUp()
        self.page = self.write('app/build/page.tsx', 'export default 1')
        self.write('app/build/summary.json', '1')
        self.write('web/dist/app.js', '1')
        self.write('web/dist/types.d.ts', '1')

    def test_new_and_committed_source_is_evidence_and_output_is_not(self):
        self.assertEqual(workspace_git.changed_paths(self.root), ['app/build/page.tsx'])
        self.git('add', '-A')
        self.git('commit', '-qm', 'all')
        first = self.fingerprint()
        self.write('web/dist/app.js', '2')
        self.write('web/dist/types.d.ts', '2')
        self.write('app/build/summary.json', '2')
        self.assertEqual(self.fingerprint(), first)
        self.assertEqual(workspace_git.changed_paths(self.root), [])
        self.assertTrue(workspace_git.clean(self.root))
        self.page.write_text('export default 2')
        self.assertNotEqual(self.fingerprint(), first)
        self.assertEqual(workspace_git.changed_paths(self.root), ['app/build/page.tsx'])
        patch_text, _ = workspace_git.review_evidence(self.root)
        self.assertIn('export default 2', patch_text)
        self.assertNotIn('app.js', patch_text)
        self.git('rm', '-qf', 'app/build/page.tsx')
        self.assertEqual(workspace_git.existing_changes(self.root), {'app/build/page.tsx': 'deleted'})

    def test_projects_without_git_follow_the_same_rule(self):
        import workspace_snapshot
        files = workspace_snapshot.scan(self.root, [], [self.root])
        self.assertIn('app/build/page.tsx', files)
        self.assertFalse([name for name in files if 'dist' in name or name.endswith('summary.json')])

    def test_the_editor_accepts_exactly_what_the_evidence_shows(self):
        self.assertEqual(orchestration.path_for(self.root, 'app/build/page.tsx'), self.page)
        self.assertEqual(orchestration.normalize_scope(self.root, ['app/build']), ['app/build'])
        for name in ('web/dist/app.js', 'web/dist/types.d.ts', 'web/venv/a.ts', 'node_modules/a/b.ts'):
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, 'Private or unsafe'):
                orchestration.path_for(self.root, name)
        with self.assertRaisesRegex(ValueError, 'Private or unsafe'):
            orchestration.normalize_scope(self.root, ['web/dist'])


class SecretNameTests(Repository):
    def test_code_about_secrets_is_ordinary_source(self):
        for name in ('lib/credentials_screen.dart', 'app/secret_santa.php', 'app/models/credential.rb',
                     'src/Credentials.cs', 'web/SecretList.tsx', 'web/private-key.vue', 'db/V3__credentials.sql'):
            with self.subTest(name=name):
                self.assertEqual(orchestration.path_for(self.root, name), self.root/name)

    def test_files_that_hold_secrets_stay_refused(self):
        for name in ('credentials', 'credentials.json', 'config/secrets.yaml', 'aws-credentials.txt',
                     'app.secret', 'private_key', 'prod.secrets.properties', 'secrets.tfvars', 'server.pem', '.env.local'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                orchestration.path_for(self.root, name)


class LinkedChangeTests(Repository):
    def setUp(self):
        super().setUp()
        self.folder = self.root/'.agentic/runs/task-links'
        self.folder.mkdir(parents=True)
        (self.folder/'task.json').write_text('{}')

    def changed(self, *paths):
        (self.folder/'build.json').write_text(json.dumps({'changed_files': list(paths)}))

    def test_a_changed_link_can_be_accepted_and_follows_its_target(self):
        self.link('entry.py', 'app/main.py')
        self.changed('entry.py')
        first = acceptance_audit.revision_fingerprint(self.folder)
        self.assertIsNotNone(first)
        self.write('app/main.py', 'value = 2\n')
        self.assertNotEqual(acceptance_audit.revision_fingerprint(self.folder), first)

    def test_a_link_out_of_the_workspace_is_bound_but_not_read(self):
        with tempfile.TemporaryDirectory() as outside:
            private = Path(outside)/'private.txt'
            private.write_text('one')
            self.link('entry.txt', private)
            self.changed('entry.txt')
            first = acceptance_audit.revision_fingerprint(self.folder)
            self.assertIsNotNone(first)
            private.write_text('two')
            self.assertEqual(acceptance_audit.revision_fingerprint(self.folder), first)

    def test_a_reported_folder_ignores_installed_dependencies(self):
        self.write('web/src/app.ts', '1')
        (self.root/'web/node_modules/.bin').mkdir(parents=True)
        self.link('web/node_modules/.bin/tool', '../tool/cli.js')
        self.changed('web')
        self.assertIsNotNone(acceptance_audit.revision_fingerprint(self.folder))

    def test_a_linked_document_can_be_reviewed(self):
        self.write('guide.md', '# Guide')
        self.link('README.md', 'guide.md')
        self.changed('README.md', 'guide.md')
        result = documentation_review.record(self.folder, {
            'README.md': 'Points to the guide', 'guide.md': 'Reviewed', '__integration__': 'Consistent'}, [])
        self.assertEqual(result['status'], 'pass', result)
        self.write('guide.md', '# New guide')
        self.assertEqual(documentation_review.report(self.folder)['missing_documents'], ['README.md', 'guide.md'])

    def test_a_document_link_out_of_the_workspace_is_refused(self):
        self.link('README.md', os.path.abspath(os.sep + 'etc/hostname'))
        with self.assertRaisesRegex(ValueError, 'Unsafe documentation path'):
            documentation_review._document_digest(self.folder, 'README.md')


if __name__ == '__main__':
    unittest.main()
