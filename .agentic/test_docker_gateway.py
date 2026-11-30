"""Policy tests and real cached PostgreSQL/SMTP Docker-backed lifecycle."""
from __future__ import annotations
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import docker_gateway as dg
import backend_runner
import managed_backend
import network_isolation
import verification_mcp as vm

class GatewayPolicyTests(unittest.TestCase):
    def test_create_reconstructs_host_config_and_does_not_publish_host_ports(self):
        cfg={'Image':'postgres:16','Env':['POSTGRES_PASSWORD=test'],
             'HostConfig':{'NetworkMode':'default','PortBindings':{'5432/tcp':[{'HostPort':''}]}}}
        body,ports=dg.sanitized_create(cfg,'owned-network','sha256:cached','unique')
        self.assertEqual(ports,[('5432/tcp',5432)])
        self.assertEqual(body['HostConfig']['NetworkMode'],'owned-network')
        self.assertNotIn('PortBindings',body['HostConfig'])
        self.assertEqual(body['Labels'][dg.LABEL],'unique')
        for override in ({'Privileged':True},{'Binds':['/:/host']},{'Mounts':[{'Source':'/var/run/docker.sock'}]},
                         {'NetworkMode':'host'},{'CapAdd':['SYS_ADMIN']},{'ExtraHosts':['host:host-gateway']},
                         {'Devices':[{'PathOnHost':'/dev/kvm'}]},{'PidMode':'host'},{'PublishAllPorts':True}):
            with self.subTest(override=override),self.assertRaises(dg.Denied):
                dg.sanitized_create({**cfg,'HostConfig':{**cfg['HostConfig'],**override}},'net','image','token')
    def test_exec_metadata_is_scoped_and_not_forwarded(self):
        cid='a'*64
        body=dg.sanitized_exec({'containerId':cid,'Cmd':['pg_isready'],'AttachStdout':True},cid)
        self.assertNotIn('containerId',body)
        self.assertEqual(body['Cmd'],['pg_isready'])
        self.assertFalse(body['Privileged'])
        for override in ({'containerId':'b'*64},{'Privileged':True},{'AttachStdin':True},{'Tty':True}):
            with self.subTest(override=override),self.assertRaises(dg.Denied):
                dg.sanitized_exec({'Cmd':['pg_isready'],**override},cid)
    def test_permission_cannot_be_inferred_or_replaced_by_network_permission(self):
        with patch.object(backend_runner,'discover',return_value=[{'path':'backend'}]), \
             patch.object(backend_runner,'run') as run:
            result=vm.run_backend_tests('backend',allow_docker=True)
            self.assertEqual(result['reason_code'],'DOCKER_APPROVAL_REQUIRED')
            self.assertFalse(result['network_allowed']);self.assertFalse(result['docker_allowed'])
            self.assertIn('Approve Gaston isolated Docker once:',result['approval_prompt'])
            result=vm.run_backend_tests('backend',allow_docker=True,docker_approval_quote=vm._network_approval_prompt('backend_test','backend',goal='test'))
            self.assertEqual(result['reason_code'],'DOCKER_APPROVAL_REQUIRED');run.assert_not_called()
    def test_human_batch_approval_is_exact_visible_once_per_member(self):
        from session_store import Store
        import token_intelligence as ti
        import workspace_checks
        sid='12345678-1234-1234-1234-123456789abc'
        checks=[{'operation':'backend_test','project':'backend','goal':'test'},
                {'operation':'task_api','project':'backend','goal':'managed_api','task_id':'task-1'},
                {'operation':'browser_test','project':'admin','goal':'browser'}]
        for provider in ('claude','codex'):
            with self.subTest(provider=provider),tempfile.TemporaryDirectory() as tmp:
                root=Path(tmp);transcript=root/'native.jsonl'
                def user(value,n):
                    if provider=='codex':return {'type':'event_msg','timestamp':str(n),'payload':{'type':'user_message','message':value}}
                    return {'type':'user','uuid':str(n),'message':{'content':[{'type':'text','text':value}]}}
                def assistant(value):
                    if provider=='codex':return {'type':'event_msg','payload':{'type':'agent_message','message':value}}
                    return {'type':'assistant','message':{'content':[{'type':'text','text':value}]}}
                def append(event):
                    with transcript.open('a',encoding='utf-8') as out:out.write(json.dumps(event)+'\n')
                append(user('Run the three checks',1))
                with patch.object(vm,'ROOT',root),patch.object(vm,'LIVE_SERVER',True), \
                     patch.object(vm,'_authorized_delegate',return_value=True),patch.object(Store,'get',return_value={'id':sid}), \
                     patch.object(ti,'_native_file',return_value=transcript),patch.dict(os.environ,{'GASTON_LEAD_PROVIDER':provider,'GASTON_ENGINE_MODE':'legacy'}), \
                     patch.object(backend_runner,'discover',return_value=[{'path':'backend'}]), \
                     patch.object(workspace_checks,'web_projects',return_value=['admin']),patch.object(vm,'_task_folder',return_value=root):
                    pending=vm.request_docker_approval(checks)
                    self.assertEqual(pending['status'],'approval_required',pending)
                    self.assertIn('Internet access OFF',pending['approval_prompt'])
                    self.assertFalse(pending['network_allowed'])
                    self.assertEqual(vm.request_docker_approval(checks)['batch_id'],pending['batch_id'])
                    self.assertEqual(vm.request_docker_approval(checks[:1])['status'],'blocked')
                    self.assertIsNotNone(vm._grant_docker('backend_test','backend','',goal='test'))
                    append(assistant(pending['approval_prompt']))
                    append(user('approve all',2))
                    self.assertEqual(vm.request_docker_approval(checks)['status'],'blocked')
                    self.assertIsNotNone(vm._grant_docker('backend_test','backend','',goal='verify'))
                    self.assertIsNotNone(vm._grant_docker('backend_test','backend','',goal='test',test_filter='OtherTest'))
                    self.assertIsNotNone(vm._grant_network('backend_test','backend','approve all',goal='test'))
                    self.assertIsNone(vm._grant_docker('backend_test','backend','',goal='test'))
                    self.assertIsNotNone(vm._grant_docker('backend_test','backend','',goal='test'))
                    self.assertIsNotNone(vm._grant_docker('task_api','backend','',goal='managed_api',task_id='different'))
                    self.assertIsNone(vm._grant_docker('task_api','backend','',goal='managed_api',task_id='task-1'))
                    self.assertIsNone(vm._grant_docker('browser_test','admin','',goal='browser'))
                    append(user('approve all',3))
                    self.assertIsNotNone(vm._grant_docker('browser_test','admin','',goal='browser'))

    def test_batch_cannot_be_approved_without_visible_prompt_or_after_refusal(self):
        from session_store import Store
        import token_intelligence as ti
        import workspace_checks
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);transcript=root/'native.jsonl';sid='12345678-1234-1234-1234-123456789abc'
            def user(value,n):return {'type':'event_msg','timestamp':str(n),'payload':{'type':'user_message','message':value}}
            def append(event):
                with transcript.open('a',encoding='utf-8') as out:out.write(json.dumps(event)+'\n')
            checks=[{'operation':'backend_test','project':'backend','goal':'test'}]
            with patch.object(vm,'ROOT',root),patch.object(vm,'LIVE_SERVER',True), \
                 patch.object(vm,'_authorized_delegate',return_value=True),patch.object(Store,'get',return_value={'id':sid}), \
                 patch.object(ti,'_native_file',return_value=transcript),patch.dict(os.environ,{'GASTON_LEAD_PROVIDER':'codex','GASTON_ENGINE_MODE':'legacy'}), \
                 patch.object(backend_runner,'discover',return_value=[{'path':'backend'}]),patch.object(workspace_checks,'web_projects',return_value=[]):
                append(user('Run backend',1))
                self.assertEqual(vm.request_docker_approval(checks)['status'],'approval_required')
                append(user('yes',2))
                self.assertIsNotNone(vm._grant_docker('backend_test','backend','',goal='test'))
                append(user('Request again',3))
                prompt=vm.request_docker_approval(checks)['approval_prompt']
                append({'type':'event_msg','payload':{'type':'agent_message','message':prompt}})
                append(user('no',4))
                self.assertIsNotNone(vm._grant_docker('backend_test','backend','',goal='test'))
                append(user('yes',5))
                self.assertIsNotNone(vm._grant_docker('backend_test','backend','',goal='test'))

    def test_scoped_environment_never_inherits_host_socket_or_remote_settings(self):
        env={'DOCKER_HOST':'unix:///var/run/docker.sock','DOCKER_CONTEXT':'remote','TESTCONTAINERS_HOST_OVERRIDE':'external','PATH':'normal'}
        self.assertEqual(dg.environment(env,True),{'PATH':'normal',**dg.ENV})
        with patch.dict(os.environ,{'DOCKER_HOST':'tcp://remote.invalid:2376'}):
            with self.assertRaises(dg.GatewayError):dg.local_socket()
    def test_ordinary_isolation_never_contacts_docker(self):
        with patch.object(dg,'session') as session,patch.object(network_isolation,'_run_worker',return_value={'status':'pass'}):
            with tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(network_isolation.run_worker('backend',tmp,'backend',options={},timeout=5)['status'],'pass')
            session.assert_not_called()

@unittest.skipUnless(sys.platform=='linux' and os.environ.get('GASTON_REAL_DOCKER')=='1',
                     'required real Docker hosted CI fixture')
class RealDockerTests(unittest.TestCase):
    def test_backend_api_browser_use_real_cached_db_and_smtp_without_egress(self):
        modules=Path(os.environ['GASTON_LIVE_WEB_MODULES']).resolve()
        psql='/usr/lib/postgresql/16/bin/psql'
        self.assertTrue(Path(psql).is_file())
        address=next(a for a in subprocess.check_output(['hostname','-I'],text=True).split() if '.' in a and not a.startswith('127.'))
        with tempfile.TemporaryDirectory() as tmp,socket.socket() as host:
            root=Path(tmp);backend=root/'backend';backend.mkdir()
            host.bind((address,0));host.listen();endpoint=host.getsockname()
            (backend/'pom.xml').write_text('<project/>')
            props=backend/'.mvn/wrapper/maven-wrapper.properties';props.parent.mkdir(parents=True)
            props.write_text('distributionUrl=https://example.invalid/apache-maven-3.10.0-bin.zip')
            cached=root/'.agentic/local/backend-dependencies/maven-user/wrapper/dists/apache-maven-3.10.0/dae9a06d/bin/mvn'
            cached.parent.mkdir(parents=True);cached.write_text('cached')
            jdk=root/'jdk/bin';jdk.mkdir(parents=True)
            for name in ('java','javac'):
                path=jdk/name;path.write_text('#!/bin/sh\necho javac 25\n');path.chmod(0o755)
            source=backend/'src/test/java/example/Launcher.java';source.parent.mkdir(parents=True)
            source.write_text('class Launcher {}')
            (backend/'src/test/http.json').write_text(json.dumps({'cases':[{'name':'db and email','path':'/health','expected_status':200,'expect_json':{'rows':1,'email':True}}]}))
            (backend/'gaston-e2e.json').write_text(json.dumps({'main_class':'example.Launcher','suite':'src/test/http.json','readiness_path':'/health'}))
            wrapper=backend/'mvnw'
            wrapper.write_text('#!'+sys.executable+'\n'+'''
import http.client,json,os,socket,smtplib,subprocess,sys,time
from urllib.parse import urlparse
from http.server import BaseHTTPRequestHandler,HTTPServer
assert '-o' in sys.argv
assert os.environ['DOCKER_HOST']=='tcp://127.0.0.2:2375'
def api(method,path,body=None,expected=200):
    conn=http.client.HTTPConnection('127.0.0.2',2375,timeout=30)
    conn.request(method,'/v1.44'+path,body=None if body is None else json.dumps(body),headers={'Content-Type':'application/json'})
    reply=conn.getresponse();raw=reply.read();conn.close()
    assert reply.status==expected,(path,reply.status,raw)
    return json.loads(raw) if raw else None
def create(image,port,env):
    cid=api('POST','/containers/create',{'Image':image,'Env':env,'ExposedPorts':{str(port)+'/tcp':{}},
          'HostConfig':{'PortBindings':{str(port)+'/tcp':[{'HostPort':''}]}}},201)['Id']
    api('POST','/containers/'+cid+'/start',expected=204)
    inspect=api('GET','/containers/'+cid+'/json')
    return int(inspect['NetworkSettings']['Ports'][str(port)+'/tcp'][0]['HostPort'])
api('POST','/images/create?fromImage=example.invalid/forbidden',expected=403)
api('POST','/containers/create',{'Image':'postgres:16-alpine','HostConfig':{'Privileged':True}},403)
try:socket.socket(socket.AF_UNIX)
except PermissionError:pass
else:raise AssertionError('host Unix socket allowed')
try:socket.create_connection(ENDPOINT,timeout=1)
except OSError:pass
else:raise AssertionError('direct egress allowed')
probe=api('POST','/containers/create',{'Image':'python:3.12-alpine','Cmd':['python','-c',PROBE]},201)['Id']
api('POST','/containers/'+probe+'/start',expected=204)
assert api('POST','/containers/'+probe+'/wait')['StatusCode']==0
db=create('postgres:16-alpine',5432,['POSTGRES_PASSWORD=fixture','POSTGRES_DB=fixture'])
mail=create('axllent/mailpit:v1.24.0',1025,[])
env=dict(os.environ,PGHOST='127.0.0.2',PGPORT=str(db),PGUSER='postgres',PGPASSWORD='fixture',PGDATABASE='fixture',PGCONNECT_TIMEOUT='2')
def sql(command):
    return subprocess.check_output([PSQL,'-X','-At','-v','ON_ERROR_STOP=1','-c',command],env=env,text=True,stderr=subprocess.DEVNULL).strip()
deadline=time.monotonic()+45
while True:
    try:
        assert sql('SELECT 1')=='1';break
    except (subprocess.CalledProcessError,OSError):
        if time.monotonic()>deadline:raise
        time.sleep(.3)
sql('CREATE TABLE events(id integer primary key)')
sql('INSERT INTO events VALUES (1)')
assert sql('SELECT count(*) FROM events')=='1'
while True:
    try:
        with smtplib.SMTP('127.0.0.2',mail,timeout=2) as client:
            client.sendmail('fixture@example.invalid',['test@example.invalid'],'Subject: fixture\\r\\n\\r\\nMessage')
        break
    except OSError:
        if time.monotonic()>deadline:raise
        time.sleep(.3)
if 'spring-boot:test-run' not in sys.argv:
    print('Tests run: 2, Failures: 0, Errors: 0, Skipped: 0');sys.exit(0)
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        body=json.dumps({'rows':int(sql('SELECT count(*) FROM events')),'email':True}).encode()
        self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(body)
HTTPServer(('127.0.0.1',urlparse(os.environ['AGENTIC_TEST_API_BASE_URL']).port),Handler).serve_forever()
'''.replace('ENDPOINT',repr(endpoint)).replace('PSQL',repr(psql)).replace('PROBE',repr('import socket,sys\ntry: socket.create_connection('+repr(endpoint)+',timeout=1)\nexcept OSError: sys.exit(0)\nsys.exit(9)')))
            wrapper.chmod(0o755)
            front=root/'admin';front.mkdir();(front/'node_modules').symlink_to(modules,target_is_directory=True)
            (front/'package.json').write_text('{"dependencies":{"react":"1"}}');(front/'e2e').mkdir()
            (front/'playwright.config.ts').write_text('export default { testDir: "./e2e", workers: 1 };')
            (front/'gaston-web-e2e.json').write_text('{"backend_project":"backend"}')
            (front/'e2e/db.spec.ts').write_text('''
import {test,expect} from '@playwright/test';
test('database and SMTP backed page', async ({page}) => {
    await page.goto(process.env.PLAYWRIGHT_BASE_URL + '/health');
    await expect(page.locator('body')).toContainText('"rows": 1');
});
''')
            with patch.dict(os.environ,{'JAVA_HOME':str(jdk.parent),'GASTON_ENGINE_MODE':'legacy'}):
                for result in (
                    backend_runner.run(root,'backend',timeout=100,allow_docker=True),
                    managed_backend.run(root,'backend',startup_timeout=100,suite_timeout=20,allow_docker=True),
                    network_isolation.run_worker('web_browser',root,'admin',options={'visible':False},timeout=240,allow_docker=True),
                ):
                    self.assertEqual(result['status'],'pass',result)
                    self.assertTrue(result['network_enforced']);self.assertFalse(result['network_allowed'])
                    self.assertTrue(result['docker_allowed']);self.assertEqual(result['docker_cleanup'],'complete')
                    self.assertEqual(len(result['docker_images']),3)
            host.settimeout(.25)
            with self.assertRaises(socket.timeout):host.accept()

JAVA_POM='''<project xmlns="http://maven.apache.org/POM/4.0.0">
<modelVersion>4.0.0</modelVersion><groupId>fixture</groupId><artifactId>docker-check</artifactId><version>1</version>
<properties><maven.compiler.release>17</maven.compiler.release><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<dependencies>
<dependency><groupId>org.testcontainers</groupId><artifactId>postgresql</artifactId><version>1.21.4</version><scope>test</scope></dependency>
<dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId><version>42.7.7</version><scope>test</scope></dependency>
<dependency><groupId>org.slf4j</groupId><artifactId>slf4j-simple</artifactId><version>1.7.36</version><scope>test</scope></dependency>
<dependency><groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId><version>5.11.4</version><scope>test</scope></dependency>
</dependencies>
<build><plugins><plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-compiler-plugin</artifactId><version>3.13.0</version></plugin>
<plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-surefire-plugin</artifactId><version>3.5.2</version></plugin></plugins></build>
</project>'''
JAVA_TEST=r'''
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.PostgreSQLContainer;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.containers.wait.strategy.Wait;
import org.testcontainers.utility.DockerImageName;
import java.sql.*;
import java.net.*;
import java.io.*;
import static org.junit.jupiter.api.Assertions.*;
public class RealTestcontainersTest {
  @Test void postgresAndEmail() throws Exception {
    try (PostgreSQLContainer<?> pg=new PostgreSQLContainer<>("postgres:16-alpine");
         GenericContainer<?> mail=new GenericContainer<>(DockerImageName.parse("axllent/mailpit:v1.24.0"))
            .withExposedPorts(1025,8025).waitingFor(Wait.forHttp("/").forPort(8025))) {
      pg.start();
      var probe=pg.execInContainer("pg_isready", "-U", pg.getUsername());
      assertEquals(0,probe.getExitCode(),probe.getStderr());
      assertTrue(probe.getStdout().contains("accepting connections"),probe.getStdout());
      mail.start();
      try (Connection c=DriverManager.getConnection(pg.getJdbcUrl(),pg.getUsername(),pg.getPassword());
           Statement s=c.createStatement()) {
        s.execute("create table events(id integer primary key)");
        s.execute("insert into events values (1)");
        try(ResultSet rs=s.executeQuery("select count(*) from events")) {
          assertTrue(rs.next());assertEquals(1,rs.getInt(1));
        }
      }
      try (Socket client=new Socket(mail.getHost(),mail.getMappedPort(1025))) {
        client.setSoTimeout(5000);
        BufferedReader input=new BufferedReader(new InputStreamReader(client.getInputStream()));
        assertTrue(input.readLine().startsWith("220"));
        client.getOutputStream().write("QUIT\r\n".getBytes(java.nio.charset.StandardCharsets.US_ASCII));
        assertTrue(input.readLine().startsWith("221"));
      }
    }
  }
}
'''

def prepare_java(root):
    # CI-only dependency preparation, outside the isolated verification gate.
    root=Path(root).resolve();project=root/'backend';project.mkdir(parents=True)
    (project/'pom.xml').write_text(JAVA_POM,encoding='utf-8')
    source=project/'src/test/java';source.mkdir(parents=True)
    (source/'RealTestcontainersTest.java').write_text(JAVA_TEST,encoding='utf-8')
    (source/'CacheWarmupTest.java').write_text('import org.junit.jupiter.api.Test; public class CacheWarmupTest { @Test void warm() {} }',encoding='utf-8')
    cache=root/'.agentic/local/backend-dependencies/maven-repository';cache.mkdir(parents=True)
    subprocess.run(['mvn','-B','-ntp','-Dmaven.repo.local='+str(cache),'-Dtest=CacheWarmupTest','test'],
                   cwd=project,check=True,timeout=300)

@unittest.skipUnless(sys.platform=='linux' and os.environ.get('GASTON_REAL_DOCKER')=='1',
                     'required real Testcontainers hosted CI fixture')
class JavaTestcontainersTests(unittest.TestCase):
    def test_real_java_client_offline(self):
        root=Path(os.environ['GASTON_JAVA_DOCKER_FIXTURE']).resolve()
        with patch.dict(os.environ,{'GASTON_ENGINE_MODE':'legacy'}):
            result=backend_runner.run(root,'backend',test_filter='RealTestcontainersTest',timeout=180,allow_docker=True)
        self.assertEqual(result['status'],'pass',result)
        self.assertIn('Tests run: 1, Failures: 0, Errors: 0',result['evidence']['stdout_tail'])
        self.assertTrue(result['network_enforced']);self.assertFalse(result['network_allowed'])
        self.assertEqual(result['docker_cleanup'],'complete')
        self.assertEqual(len(result['docker_images']),2)

if __name__=='__main__':
    if len(sys.argv)==3 and sys.argv[1]=='--prepare-java':prepare_java(sys.argv[2])
    else:unittest.main()
