"""Real PostgreSQL SQL/HTTP/browser fixture and fail-closed descriptor tests."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import backend_runner
import managed_backend
import network_isolation
import offline_postgres


class DescriptorTests(unittest.TestCase):
    def test_opt_in_exact_major_and_no_compile_fixture(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            project = root/'backend'
            project.mkdir()
            self.assertIsNone(offline_postgres.requested(root, 'backend', 'backend', {}))
            descriptor = project/'gaston-postgres.json'
            descriptor.write_text('{"major":16}')
            self.assertEqual(offline_postgres.requested(root, 'backend', 'backend', {}),
                             {'project':'backend', 'major':16})
            self.assertIsNone(offline_postgres.requested(root, 'backend', 'backend', {'goal':'test-compile'}))
            for cfg in ('{"major":true}', '{"major":"16"}', '{"major":16,"host":"production"}'):
                descriptor.write_text(cfg)
                with self.assertRaises(ValueError):
                    offline_postgres.descriptor(project)

    def test_inherited_database_and_docker_settings_never_override_fixture(self):
        env = {'GASTON_TEST_JDBC_URL':'production', 'DATABASE_URL':'production',
               'DOCKER_HOST':'remote', 'PGPASSWORD':'production', 'PATH':'normal',
               'SPRING_DATASOURCE_URL':'production'}
        self.assertEqual(offline_postgres.clean_environment(env, {'GASTON_TEST_JDBC_URL':'fixture'}),
                         {'PATH':'normal', 'GASTON_TEST_JDBC_URL':'fixture'})

    def test_missing_server_is_not_installed_or_run(self):
        with patch.object(offline_postgres.Path, 'is_file', return_value=False), \
             patch.object(offline_postgres.subprocess, 'run') as run:
            with self.assertRaises(offline_postgres.FixtureUnavailable):
                offline_postgres.binaries(16)
            run.assert_not_called()

    def test_testcontainers_fingerprint_does_not_contact_host_docker(self):
        import evidence_efficiency
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp); project=root/'backend'; project.mkdir()
            (project/'pom.xml').write_text('<project>testcontainers</project>')
            runner=project/('mvnw.cmd' if os.name=='nt' else 'mvnw')
            runner.write_text('fixture');runner.chmod(0o755)
            jdk=root/'jdk';(jdk/'bin').mkdir(parents=True);(jdk/'bin/java').write_text('fixture')
            with patch.dict(os.environ, {'JAVA_HOME':str(jdk),'DOCKER_HOST':'tcp://remote.invalid:2376'}), \
                 patch.object(evidence_efficiency.subprocess, 'run') as run:
                self.assertIsNone(evidence_efficiency.environment_fingerprint(root,'backend'))
                run.assert_not_called()


@unittest.skipUnless(sys.platform in ('linux', 'darwin') and os.environ.get('GASTON_REAL_POSTGRES') == '1',
                     'required opt-in hosted real PostgreSQL fixture')
class RealPostgresTests(unittest.TestCase):
    def test_backend_api_and_browser_share_fresh_database_and_deny_egress(self):
        self.assertNotEqual(os.geteuid(), 0)
        modules=Path(os.environ['GASTON_LIVE_WEB_MODULES']).resolve()
        psql=offline_postgres.binaries(16)['psql']
        from test_network_isolation import host_address
        address=host_address()
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as host, socket.socket(socket.AF_UNIX) as host_unix:
            root=Path(tmp).resolve(); backend=root/'backend';backend.mkdir()
            host.bind((address,0));host.listen()
            host_socket_path=root/'host.sock';host_unix.bind(str(host_socket_path));host_unix.listen()
            endpoint=host.getsockname()
            (backend/'pom.xml').write_text('<project/>')
            (backend/'gaston-postgres.json').write_text('{"major":16}')
            props=backend/'.mvn/wrapper/maven-wrapper.properties';props.parent.mkdir(parents=True)
            props.write_text('distributionUrl=https://example.invalid/apache-maven-3.10.0-bin.zip')
            cached=root/'.agentic/local/backend-dependencies/maven-user/wrapper/dists/apache-maven-3.10.0/dae9a06d/bin/mvn'
            cached.parent.mkdir(parents=True);cached.write_text('fixture')
            jdk=root/'jdk/bin';jdk.mkdir(parents=True)
            for name in ('java','javac'):
                path=jdk/name;path.write_text('#!/bin/sh\necho javac 25\n');path.chmod(0o755)
            source=backend/'src/test/java/example/Launcher.java';source.parent.mkdir(parents=True)
            source.write_text('class Launcher {}')
            suite=backend/'src/test/http.json'
            suite.write_text(json.dumps({'cases':[{'name':'persistent health','path':'/health',
                'expected_status':200,'expect_json':{'status':'UP','rows':1}}]}))
            (backend/'gaston-e2e.json').write_text(json.dumps({'main_class':'example.Launcher',
                'suite':'src/test/http.json','readiness_path':'/health'}))
            wrapper=backend/'mvnw'
            wrapper.write_text('#!'+sys.executable+'\n'+'''
import json, os, socket, subprocess, sys, stat, tempfile
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse
assert '-o' in sys.argv
assert os.environ['GASTON_TEST_DB_MODE']=='isolated_postgres'
assert os.geteuid()!=0
assert 'DOCKER_HOST' not in os.environ
assert 'SPRING_DATASOURCE_URL' not in os.environ
assert sys.platform!='linux' or not stat.S_ISSOCK(os.lstat(HOST_SOCKET).st_mode)
try:
    socket.socket(socket.AF_UNIX).connect(HOST_SOCKET)
except OSError:
    pass
else:
    raise AssertionError('Host pathname Unix socket escaped')
local=os.path.join(tempfile.gettempdir(),'gaston-private-'+str(os.getpid())+'.sock')
server=socket.socket(socket.AF_UNIX);server.bind(local);server.listen()
client=socket.socket(socket.AF_UNIX);client.connect(local);peer,_=server.accept()
peer.close();client.close();server.close();os.unlink(local)
try:
    socket.create_connection(ENDPOINT, timeout=2)
except OSError:
    pass
else:
    raise AssertionError('External connection escaped')
env=dict(os.environ, PGHOST=os.environ['GASTON_TEST_DB_HOST'],
         PGPORT=os.environ['GASTON_TEST_DB_PORT'], PGUSER=os.environ['GASTON_TEST_DB_USER'],
         PGPASSWORD=os.environ['GASTON_TEST_DB_PASSWORD'], PGDATABASE=os.environ['GASTON_TEST_DB_NAME'])
def sql(statement):
    return subprocess.check_output([PSQL,'-X','-At','-v','ON_ERROR_STOP=1','-c',statement],
                                   env=env,text=True).strip()
assert sql("SELECT count(*) FROM information_schema.tables WHERE table_name='events'")=='0'
sql('CREATE TABLE events(id integer primary key)')
sql('INSERT INTO events VALUES (1)')
assert sql('SELECT count(*) FROM events')=='1'
if 'spring-boot:test-run' not in sys.argv:
    print('Tests run: 1, Failures: 0, Errors: 0, Skipped: 0')
    sys.exit(0)
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body=json.dumps({'status':'UP','rows':int(sql('SELECT count(*) FROM events'))}).encode()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(body)
HTTPServer(('127.0.0.1',urlparse(os.environ['AGENTIC_TEST_API_BASE_URL']).port),Handler).serve_forever()
'''.replace('PSQL',repr(psql)).replace('ENDPOINT',repr(endpoint)).replace('HOST_SOCKET',repr(str(host_socket_path))))
            wrapper.chmod(0o755)
            front=root/'admin';front.mkdir()
            (front/'node_modules').symlink_to(modules,target_is_directory=True)
            (front/'package.json').write_text('{"dependencies":{"react":"1"}}')
            (front/'e2e').mkdir()
            (front/'playwright.config.ts').write_text('export default { testDir: "./e2e", workers: 1 };')
            (front/'gaston-web-e2e.json').write_text('{"backend_project":"backend"}')
            (front/'e2e/db.spec.ts').write_text('''
import {test,expect} from '@playwright/test';
test('database-backed page', async ({page}) => {
    await page.goto(process.env.PLAYWRIGHT_BASE_URL + '/health');
    await expect(page.locator('body')).toContainText('"rows": 1');
});
''')
            with patch.dict(os.environ, {'JAVA_HOME':str(jdk.parent),'GASTON_ENGINE_MODE':'legacy',
                                         'SPRING_DATASOURCE_URL':'must-not-inherit',
                                         'DOCKER_HOST':'unix:///var/run/docker.sock'}):
                results=[backend_runner.run(root,'backend',timeout=30),
                         managed_backend.run(root,'backend',startup_timeout=15,suite_timeout=15),
                         network_isolation.run_worker('web_browser',root,'admin',options={'visible':False},timeout=120)]
            for result in results:
                self.assertEqual(result['status'],'pass',result)
                self.assertTrue(result['network_enforced'])
                self.assertFalse(result['network_allowed'])
                self.assertEqual(result['database_fixture']['cleanup'],'complete')
                self.assertFalse(result['database_fixture']['docker_access'])
                self.assertEqual(result['database_fixture']['major'],16)
            self.assertEqual(results[1]['process_cleanup'],'complete')
            self.assertEqual(results[2]['process_cleanup'],'complete')
            host.settimeout(.25)
            with self.assertRaises(socket.timeout):
                host.accept()


if __name__ == '__main__':
    unittest.main()
