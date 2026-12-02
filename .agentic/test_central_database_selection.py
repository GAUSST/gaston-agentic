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


class PersistentMySQLTests(TestCase):
    def test_private_credentials_are_distinct_and_stable(self):
        import development_mysql as mysql
        import development_db as pg
        with TemporaryDirectory() as root:
            self.assertNotEqual(mysql.private_dir(root),pg.private_dir(root))
            self.assertNotEqual(mysql.identity(root),pg.identity(root))
            data=mysql.credentials(root,create=True)
            self.assertEqual(mysql.credentials(root),data)
            self.assertEqual(len({data[k] for k in ('admin_password','development_password','readonly_password')}),3)


import os
import unittest


@unittest.skipUnless(os.environ.get('GASTON_REAL_MYSQL')=='1','requires real disposable MySQL Docker CI')
class RealMySQLTests(TestCase):
    def test_smoke_persistent_roles_and_restart(self):
        import development_mysql as mysql
        from development_db import inspect
        prefix=host.local_docker()
        self.assertTrue(prefix and host.daemon_id(prefix))
        smoke=host.mysql_smoke(prefix)
        self.assertEqual(smoke['status'],'pass',smoke)
        self.assertTrue(smoke['cleanup_confirmed'])
        with TemporaryDirectory(prefix='Gaston MySQL ') as root:
            key,name,volume=mysql.identity(root)
            try:
                state=mysql.provision(root,prefix)
                self.assertEqual(state['status'],'ready',state)
                data=mysql.credentials(root)
                self.assertEqual(mysql.probe(root)['status'],'ready')
                def query(user,pw,sql):
                    return mysql.host_query(state['port'],user,pw,sql)
                dev=query(mysql.DEVELOPER,data['development_password'],'CREATE TABLE fixture(id INT PRIMARY KEY); INSERT INTO fixture VALUES (7);')
                self.assertIsNotNone(dev);self.assertEqual(dev.returncode,0)
                ro=query(mysql.READONLY,data['readonly_password'],'SELECT id FROM fixture;')
                self.assertEqual(ro.stdout.strip(),'7')
                import mysql_diagnostics as diag
                url=mysql.readonly_url(root)
                self.assertEqual(diag.database(root,url,'connectivity','public','',None,20,state)['status'],'ready')
                self.assertEqual(diag.database(root,url,'tables','public','',None,20,state)['status'],'ready')
                self.assertEqual(diag.database(root,url,'count','public','fixture',None,20,state)['status'],'blocked')
                with patch.dict(os.environ,{'GASTON_DATABASE_ALLOW_FIXTURE_DATA':'1'}):
                    count=diag.database(root,url,'count','public','fixture',None,20,state)
                    self.assertEqual(count['status'],'ready',count)
                    self.assertEqual(count['rows'].strip(),'1')
                denied=query(mysql.READONLY,data['readonly_password'],'DELETE FROM fixture;')
                self.assertIsNotNone(denied);self.assertNotEqual(denied.returncode,0)
                self.assertEqual(host.docker_run(prefix,['stop',name],timeout=60).returncode,0)
                self.assertEqual(mysql.probe(root)['status'],'stopped')
                state=mysql.provision(root,prefix)
                self.assertEqual(state['status'],'ready',state)
                self.assertEqual(mysql.credentials(root),data)
                self.assertEqual(query(mysql.READONLY,data['readonly_password'],'SELECT id FROM fixture;').stdout.strip(),'7')
            finally:
                # Only this temporary CI workspace's explicitly owned objects.
                obj=inspect(prefix,'container',name)
                if obj:
                    mysql.owned_container(obj,key,volume)
                    self.assertEqual(host.docker_run(prefix,['rm','-f',name],timeout=60).returncode,0)
                vol=inspect(prefix,'volume',volume)
                if vol:
                    mysql.owned_volume(vol,key)
                    self.assertEqual(host.docker_run(prefix,['volume','rm',volume],timeout=60).returncode,0)


    def test_cached_mysql_through_isolated_native_verification(self):
        import network_isolation
        import sys
        import textwrap
        with TemporaryDirectory(prefix='Gaston MySQL offline ') as root:
            folder=Path(root)/'fixture';folder.mkdir()
            (folder/'check.py').write_text(textwrap.dedent("""
                import os, subprocess, time, json
                cid=subprocess.check_output(['docker','run','-d','--pull=never','-e','MYSQL_ROOT_PASSWORD=fixture-only',
                    '-e','MYSQL_ROOT_HOST=%','-e','MYSQL_DATABASE=fixture','-p','3306','mysql:8.4'],text=True,timeout=45).strip()
                try:
                    info=json.loads(subprocess.check_output(['docker','inspect',cid],text=True,timeout=10))[0]
                    port=info['NetworkSettings']['Ports']['3306/tcp'][0]['HostPort']
                    argv=['mysql','--no-defaults','--protocol=TCP','--host=127.0.0.2','--port='+port,
                          '--user=root','--database=fixture','--batch','--skip-column-names','--connect-timeout=2']
                    env=dict(os.environ,MYSQL_PWD='fixture-only')
                    end=time.monotonic()+120
                    while True:
                        result=subprocess.run(argv,input='SELECT 1;',env=env,capture_output=True,text=True,timeout=5)
                        if result.returncode==0 and result.stdout.strip()=='1':break
                        if time.monotonic()>end:raise RuntimeError('MySQL not ready')
                        time.sleep(1)
                    result=subprocess.run(argv,input='CREATE TABLE item(id INT); INSERT INTO item VALUES(42); SELECT id FROM item;',
                                          env=env,capture_output=True,text=True,timeout=10)
                    assert result.returncode==0 and result.stdout.strip()=='42'
                    from pathlib import Path
                    Path('result.xml').write_text('<testsuite><testcase name="mysql fixture"/></testsuite>')
                finally:
                    subprocess.run(['docker','rm','-f',cid],check=True,timeout=30)
            """),encoding='utf-8')
            result=network_isolation.run_worker('native_tests',root,'fixture',
                options={'argv':[sys.executable,'check.py'],'reports':['result.xml'],'timeout_seconds':180},
                timeout=240,allow_docker=True)
            self.assertEqual(result['status'],'pass',result)
            self.assertTrue(result['network_enforced'])
            self.assertFalse(result['network_allowed'])
            self.assertEqual(result['docker_cleanup'],'complete')


class MySQLDiagnosticTests(TestCase):
    def test_no_database_preference_disables_automatic_diagnostics(self):
        import json
        import lead_workspace_ops as ops
        from project_layout import project_state
        with TemporaryDirectory() as root:
            state=project_state(Path(root));state.mkdir()
            (state/'config.json').write_text(json.dumps({'preferences':{'database_engine':'none'}}))
            with patch('development_db.probe',side_effect=AssertionError('unexpected probe')):
                self.assertEqual(ops.database(root,'status')['engine'],'none')
                self.assertEqual(ops.database(root)['status'],'blocked')

    def test_mysql_diagnostics_reject_remote_and_arbitrary_actions(self):
        import mysql_diagnostics as diag
        for url,action in [('mysql://fixture@remote/db','tables'),('mysql://fixture@127.0.0.1/db','query')]:
            with patch('development_mysql.host_query') as run:
                self.assertEqual(diag.database('.',url,action,'public','',None,20,None)['status'],'blocked')
                run.assert_not_called()

    def test_read_only_mode_and_fixed_query(self):
        import mysql_diagnostics as diag
        with patch('mysql_diagnostics.shutil.which',return_value='mysql'), \
             patch('development_mysql.host_query',return_value=SimpleNamespace(returncode=0,stdout='fixture\treader\t1\n')) as run:
            result=diag.database('.','mysql://reader:secret@127.0.0.1/fixture','connectivity','public','',None,20,None)
            self.assertEqual(result['status'],'ready')
            self.assertTrue(result['read_only'])
            self.assertIn('START TRANSACTION READ ONLY;',run.call_args.args[3])
            self.assertNotIn('secret',str(result))

    def test_non_string_table_is_rejected_without_connection(self):
        import mysql_diagnostics as diag
        with patch('development_mysql.host_query') as run:
            result=diag.database('.','mysql://reader@127.0.0.1/fixture','tables','public',0,None,20,None)
            self.assertEqual(result['status'],'blocked')
            run.assert_not_called()
