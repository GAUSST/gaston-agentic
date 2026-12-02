"""Exclusive database setup selection and safe disposable MySQL boundaries."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import host_setup as host
import setup_wizard as wizard


class DatabaseSelectionTests(TestCase):
    def test_exclusive_choices_and_legacy_default(self):
        self.assertEqual(wizard.DATABASE_ENGINES,('postgresql','mysql','none'))
        self.assertEqual(wizard.select_database_engine({},interactive=False),'postgresql')
        self.assertEqual(wizard.select_database_engine({'database_engine':'mysql'},interactive=False),'mysql')
        with patch('builtins.input',side_effect=['both','2']):
            self.assertEqual(wizard.select_database_engine({},interactive=True),'mysql')
        with patch('builtins.input',return_value='3'):
            self.assertEqual(wizard.select_database_engine({'database_engine':'postgresql'},interactive=True,change=True),'none')

    def test_saved_selection_has_no_prompt(self):
        with patch('builtins.input',side_effect=AssertionError('unexpected prompt')):
            self.assertEqual(wizard.select_database_engine({'database_engine':'mysql'},interactive=True),'mysql')

    def test_none_skips_database_and_docker_tools(self):
        with TemporaryDirectory() as root, patch.object(wizard,'project_test_commands',return_value=[]), \
             patch.object(wizard,'installed_java_major',return_value=17), patch.object(wizard,'ok_bin',return_value=True), \
             patch.object(host,'local_docker',side_effect=AssertionError('unexpected Docker query')), \
             patch.object(host,'psql_ready',side_effect=AssertionError('unexpected PostgreSQL query')), \
             patch.object(host,'mysql_ready',side_effect=AssertionError('unexpected MySQL query')):
            checks=wizard.backend_test_readiness(Path(root),'.',database='none')
            self.assertEqual(set(checks),{'Java >= 17','Java test runner','curl'})

    def test_mysql_readiness_does_not_query_postgresql(self):
        with TemporaryDirectory() as root, patch.object(wizard,'project_test_commands',return_value=[]), \
             patch.object(wizard,'installed_java_major',return_value=17), patch.object(wizard,'ok_bin',return_value=True), \
             patch.object(host,'local_docker',return_value=['docker']), patch.object(host,'daemon_id',return_value='local'), \
             patch.object(host,'psql_ready',side_effect=AssertionError('unexpected PostgreSQL query')), \
             patch.object(host,'mysql_ready',return_value=True):
            checks=wizard.backend_test_readiness(Path(root),'.',database='mysql')
            self.assertTrue(checks['MySQL client (mysql)'])
            self.assertNotIn('PostgreSQL client (psql)',checks)

    def test_mysql_install_does_not_install_psql(self):
        state={'Java >= 17':True,'Java test runner':True,'curl':True,
               'MySQL client (mysql)':False,'Docker engine (disposable MySQL prerequisite)':True}
        with patch.object(wizard,'backend_test_readiness',return_value=state), \
             patch.object(host,'local_docker',return_value=['docker']), patch.object(host,'daemon_id',return_value='local'), \
             patch.object(host,'install') as install:
            wizard.prepare_backend_essentials(Path('.'),'.',approved=True,lang='en',database='mysql')
            self.assertEqual(install.call_args.args[0],['mysql'])


class MySQLSmokeTests(TestCase):
    def test_sql_readiness_network_and_owned_cleanup(self):
        calls=[]
        token='abc123'
        def docker(prefix,args,**kwargs):
            calls.append(args)
            if args[0]=='exec':
                return SimpleNamespace(returncode=0,stdout='1\n')
            if args[:2]==['container','inspect']:
                return SimpleNamespace(returncode=0,stdout=token)
            return SimpleNamespace(returncode=0,stdout='')
        with patch.object(host.uuid,'uuid4',return_value=SimpleNamespace(hex=token)), \
             patch.object(host,'docker_run',side_effect=docker):
            result=host.mysql_smoke(['docker'])
        self.assertEqual(result['status'],'pass')
        self.assertTrue(result['cleanup_confirmed'])
        self.assertIn('none',calls[0])
        self.assertNotIn('-p',calls[0])
        self.assertNotIn('--publish',calls[0])
        self.assertNotIn('--volume',calls[0])
        self.assertIn(host.MYSQL_IMAGE,calls[0])
        self.assertIn('--execute=SELECT 1',calls[1])
        self.assertIn(['rm','-f','-v','gaston-mysql-smoke-'+token],calls)

    def test_cleanup_failure_cannot_report_pass(self):
        def docker(prefix,args,**kwargs):
            if args[0]=='exec':
                return SimpleNamespace(returncode=0,stdout='1')
            if args[:2]==['container','inspect']:
                return SimpleNamespace(returncode=0,stdout='unrelated')
            if args[:2]==['container','ls']:
                return SimpleNamespace(returncode=0,stdout='existing')
            if args[0]=='rm':
                self.fail('unowned container must not be removed')
            return SimpleNamespace(returncode=0,stdout='')
        with patch.object(host,'docker_run',side_effect=docker):
            result=host.mysql_smoke(['docker'])
        self.assertEqual(result['status'],'failed')
        self.assertFalse(result['cleanup_confirmed'])
