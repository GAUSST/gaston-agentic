"""Local credentials and source-free application ownership regressions."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import local_env
import orchestration as orch
import workspace_git
import lead_git


class LocalEnvironmentTests(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory();self.addCleanup(td.cleanup)
        self.root=Path(td.name).resolve()
        self.git('init','-q')
        self.git('config','user.name','Test')
        self.git('config','user.email','test@example.com')
        self.env=self.root/'.env.local'
        (self.root/'.gitignore').write_text('.env.local\n')
        self.git('add','.gitignore')
        self.git('commit','-qm','baseline')

    def git(self,*args):
        return subprocess.run(['git',*args],cwd=self.root,check=True,capture_output=True)

    def test_central_application_readme_and_ignore_follow_normal_scope(self):
        with patch.object(orch,'central_mode',return_value=True):
            for name in ('README.md','.gitignore','.env.example'):
                self.assertEqual(orch.path_for(self.root,name),self.root/name)
            for name in ('.env.local','.ENV.local','.gaston/config.json','AGENTS.md'):
                with self.assertRaises(ValueError):orch.path_for(self.root,name)
        with patch.object(orch,'central_mode',return_value=False):
            for name in ('README.md','.gitignore'):
                with self.assertRaises(ValueError):orch.path_for(self.root,name)

    def test_local_entry_preserves_existing_values_and_never_overwrites(self):
        self.env.write_bytes(b'EXISTING=unchanged\n')
        with patch.object(orch,'active_builders',return_value=[]), \
             patch('verification_coordination.assert_write_allowed'):
            before=local_env._snapshot(self.env,'API_KEY')
            local_env._write(self.root,'.env.local','API_KEY','synthetic_test_key',before)
        self.assertEqual(self.env.read_bytes(),b'EXISTING=unchanged\nAPI_KEY=synthetic_test_key\n')
        if os.name!='nt':self.assertEqual(self.env.stat().st_mode & 0o777,0o600)
        with self.assertRaises(ValueError):local_env._snapshot(self.env,'API_KEY')

    def test_requires_ignored_untracked_and_no_link(self):
        (self.root/'.gitignore').write_text('')
        with self.assertRaises(ValueError):local_env._target(self.root,'.env.local','API_KEY')
        (self.root/'.gitignore').write_text('.env.local\n')
        self.env.write_text('API_KEY=synthetic')
        self.git('add','-f','.env.local')
        with self.assertRaises(ValueError):local_env._target(self.root,'.env.local','OTHER')

    def test_noninteractive_never_prompts(self):
        with patch.object(local_env.sys.stdin,'isatty',return_value=False), \
             patch.object(local_env.getpass,'getpass') as prompt:
            with self.assertRaises(ValueError):local_env.main(self.root,'.env.local','API_KEY')
            prompt.assert_not_called()

    def test_env_variants_excluded_from_diff_and_commit(self):
        tracked=self.root/'.env.production'
        tracked.write_text('API_KEY=old_synthetic')
        self.git('add','-f',tracked.name)
        self.git('commit','-qm','synthetic fixture')
        tracked.write_text('API_KEY=new_synthetic')
        self.assertTrue(workspace_git.is_excluded_path('nested/.ENV.production'))
        self.assertTrue(workspace_git.is_excluded_path('nested/.env.example/child'))
        self.assertFalse(workspace_git.is_excluded_path('nested/.env.example'))
        template=self.root/'.env.example';template.write_text('API_KEY=placeholder')
        result=lead_git.inspect(self.root,diff=True)
        self.assertIn('.env.example',str(result))
        self.assertNotIn('new_synthetic',str(result))
        out=lead_git.commit(self.root,repository='.',paths=[tracked.name],
            message='test: private file',explicit_user_request=True,requested_by_user='Please commit this file')
        self.assertEqual(out['status'],'blocked')
        self.git('add','-f',tracked.name)
        ordinary=self.root/'ordinary.txt';ordinary.write_text('ordinary')
        out=lead_git.commit(self.root,repository='.',paths=[ordinary.name],
            message='test: ordinary file',explicit_user_request=True,requested_by_user='Please commit this file')
        self.assertEqual(out['status'],'blocked')
        self.assertNotIn(ordinary.name,self.git('diff','--cached','--name-only').stdout.decode())
