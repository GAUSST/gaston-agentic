"""Policy tests and real cached PostgreSQL/SMTP Docker-backed lifecycle."""
from __future__ import annotations
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import docker_gateway as dg
import backend_runner
import managed_backend
import network_isolation
import verification_mcp as vm

class GatewayPolicyTests(unittest.TestCase):
    def test_cleanup_does_not_wait_indefinitely_for_broker_lock(self):
        import threading
        with tempfile.TemporaryDirectory() as tmp:
            broker=dg.Broker('unused',tmp);broker.network_id='owned'
            entered=threading.Event();release=threading.Event()
            def hold():
                with broker.lock:
                    entered.set();release.wait(5)
            worker=threading.Thread(target=hold);worker.start()
            try:
                self.assertTrue(entered.wait(2))
                with patch.object(broker,'call') as call:
                    with self.assertRaisesRegex(dg.GatewayError,'cleanup lock deadline'):
                        broker.cleanup(timeout=.05)
                    call.assert_not_called()
            finally:release.set();worker.join(2)

    def test_api_stream_idle_budget_covers_full_browser_worker_budget(self):
        from web_acceptance import MAX_BROWSER_TIMEOUT_SECONDS
        self.assertGreaterEqual(dg.API_STREAM_IDLE_SECONDS,MAX_BROWSER_TIMEOUT_SECONDS+300)
        left,right=socket.socketpair()
        try:
            with patch.object(dg.select,'select',return_value=([],[],[])) as select:
                dg.pipe(left,right,idle_timeout=dg.API_STREAM_IDLE_SECONDS)
                self.assertEqual(select.call_args.args[-1],dg.API_STREAM_IDLE_SECONDS)
                dg.pipe(left,right)
                self.assertEqual(select.call_args.args[-1],120)
        finally:
            left.close();right.close()

    def test_foreground_attach_and_wait_options_are_narrow(self):
        from urllib.parse import parse_qs
        self.assertEqual(parse_qs(dg._attach_flags('stream=1&stdout=1&stderr=1&stdin=0')),
                         {'stdin':['0'],'stream':['1'],'stdout':['1'],'stderr':['1'],'logs':['0']})
        for query in ('stdin=1&stdout=1&stream=1','stdout=1','stream=1',
                      'stream=1&stdout=1&stdout=0','stream=1&stdout=1&extra=secret',
                      'stream=1&stdout=maybe'):
            with self.subTest(query=query),self.assertRaises(dg.Denied):dg._attach_flags(query)
        self.assertEqual(dg._wait_target('/owned',''),'/owned/wait')
        self.assertEqual(dg._wait_target('/owned','condition=next-exit'),'/owned/wait?condition=next-exit')
        self.assertEqual(dg._wait_target('/owned','condition=removed'),'/owned/wait?condition=next-exit')
        self.assertEqual(dg._wait_target('/owned','condition=not-running'),'/owned/wait?condition=not-running')
        with self.assertRaises(dg.Denied):dg._wait_target('/owned','condition=unknown')
        self.assertEqual(dg._diagnostic_route('POST','/v1.44/containers/'+'a'*64+'/attach?secret=value'),
                         {'method':'POST','endpoint':'containers','action':'attach'})
        self.assertNotIn('secret',str(dg._diagnostic_route('GET','/containers/private-id/secret?secret=value')))

    def test_api_pipe_preserves_output_after_client_half_close(self):
        import threading
        a,client=socket.socketpair();b,upstream=socket.socketpair()
        with a,client,b,upstream:
            worker=threading.Thread(target=dg.pipe,args=(a,b),kwargs={'idle_timeout':3,'half_close':True},daemon=True)
            worker.start()
            client.settimeout(3);upstream.settimeout(3)
            client.sendall(b'request');client.shutdown(socket.SHUT_WR)
            received=b''
            while True:
                chunk=upstream.recv(64)
                if not chunk:break
                received+=chunk
            self.assertEqual(received,b'request')
            upstream.sendall(b'response');upstream.shutdown(socket.SHUT_WR)
            received=b''
            while True:
                chunk=client.recv(64)
                if not chunk:break
                received+=chunk
            self.assertEqual(received,b'response')
            worker.join(3);self.assertFalse(worker.is_alive())

    @unittest.skipUnless(sys.platform=='linux','Unix Docker API handshake fixture')
    def test_owned_attach_preserves_upgrade_and_multiplexed_bytes(self):
        import socketserver
        with tempfile.TemporaryDirectory() as tmp:
            path=str(Path(tmp)/'daemon.sock')
            observed=[]
            payload=b'\x01\x00\x00\x00\x00\x00\x00\x03out\x02\x00\x00\x00\x00\x00\x00\x03err'
            class Daemon(socketserver.BaseRequestHandler):
                def handle(self):
                    self.request.settimeout(3)
                    raw=b''
                    while b'\r\n\r\n' not in raw:
                        chunk=self.request.recv(4096)
                        if not chunk:return
                        raw+=chunk
                    observed.append(raw)
                    # Header and first stream bytes share a read; nothing may
                    # discard those bytes or apply HTTP body framing to them.
                    self.request.sendall(b'HTTP/1.1 101 UPGRADED\r\nConnection: Upgrade\r\nUpgrade: tcp\r\nContent-Type: application/vnd.docker.multiplexed-stream\r\n\r\n'+payload)
            daemon=dg.background(dg.UnixServer(path,Daemon))
            api=dg.background(dg.TCPServer(('127.0.0.1',0),dg.APIHandler))
            broker=dg.Broker(path,tmp);api.broker=broker
            cid='a'*64;broker.containers[cid]={}
            def attach(container,query):
                with socket.create_connection(api.server_address,timeout=5) as client:
                    dg.greeting(client)
                    client.settimeout(5)
                    client.sendall(('POST /v1.44/containers/'+container+'/attach?'+query+
                        ' HTTP/1.1\r\nHost: docker\r\nConnection: Upgrade\r\nUpgrade: tcp\r\nContent-Length: 0\r\n\r\n').encode())
                    client.shutdown(socket.SHUT_WR)
                    raw=b''
                    while True:
                        chunk=client.recv(4096)
                        if not chunk:break
                        raw+=chunk
                    return raw
            try:
                flags='stream=1&stdout=1&stderr=1'
                self.assertIn(b'403',attach('b'*64,flags).split(b'\r\n',1)[0])
                self.assertIn(b'403',attach(cid,flags+'&stdin=1').split(b'\r\n',1)[0])
                self.assertEqual(observed,[])
                failure=broker.trace.snapshot()['last_failure']
                self.assertEqual((failure['method'],failure['endpoint'],failure['action'],failure['http_status']),
                                 ('POST','containers','attach',403))
                raw=attach(cid,flags)
                head,body=raw.split(b'\r\n\r\n',1)
                self.assertTrue(head.startswith(b'HTTP/1.1 101'))
                self.assertEqual(body,payload)
                self.assertEqual(len(observed),1)
                self.assertIn(b'stdin=0',observed[0])
                self.assertNotIn(cid,json.dumps(broker.trace.snapshot()))
                self.assertIn('attach_upgrade_ok',[e['stage'] for e in broker.trace.snapshot()['events']])
            finally:
                broker.closing=True
                for server in (api,daemon):server.shutdown();server.server_close()

    def test_only_declared_readonly_fixture_mounts_become_owned_volumes(self):
        source='/example/project/fixture';target='/app/fixture'
        fixtures={(source,target):'owned-volume'}
        for request in ({'Binds':[source+':'+target+':ro']},
                        {'Mounts':[{'Type':'bind','Source':source,'Target':target,'ReadOnly':True}]}):
            body,_=dg.sanitized_create({'HostConfig':request},'net','cached','token',fixtures=fixtures)
            self.assertNotIn('Binds',body['HostConfig'])
            self.assertEqual(body['HostConfig']['Mounts'],[{'Type':'volume','Source':'owned-volume','Target':target,
                                                          'ReadOnly':True,'VolumeOptions':{'NoCopy':True}}])
        for request in ({'Binds':[source+':'+target+':rw']},{'Binds':['/etc:'+target+':ro']},
                        {'Binds':[source+':/other:ro']},{'Mounts':[{'Type':'volume','Source':'host-volume','Target':target,'ReadOnly':True}]},
                        {'Mounts':[{'Type':'bind','Source':source,'Target':target,'ReadOnly':True,'BindOptions':{'Propagation':'shared'}}]}):
            with self.subTest(request=request),self.assertRaises(dg.Denied):
                dg.sanitized_create({'HostConfig':request},'net','cached','token',fixtures=fixtures)

    @unittest.skipUnless(sys.platform=='linux','Linux no-follow snapshot')
    def test_declared_fixture_snapshot_rejects_symlink_hardlink_and_private_files(self):
        import io,tarfile
        with tempfile.TemporaryDirectory(prefix='Gaston fixture ') as tmp:
            root=Path(tmp);folder=root/'fixture';folder.mkdir()
            (folder/'data.txt').write_text('fixture data')
            (root/dg.FIXTURE_DESCRIPTOR).write_text(json.dumps({'folders':[{'source':'fixture','target':'/app/fixture'}]}))
            specs=dg.requested_fixtures(root,'.','backend')
            self.assertEqual(len(specs),1)
            with tarfile.open(fileobj=io.BytesIO(specs[0][2]),mode='r:') as archive:
                self.assertEqual(archive.getnames(),['data.txt'])
                self.assertEqual(archive.extractfile('data.txt').read(),b'fixture data')
            outside=root/'outside';outside.write_text('private')
            for kind in ('symlink','hardlink','private'):
                path=folder/('credentials.json' if kind=='private' else 'linked')
                if kind=='symlink':path.symlink_to(outside)
                elif kind=='hardlink':os.link(outside,path)
                else:path.write_text('private')
                with self.subTest(kind=kind),self.assertRaises(dg.Denied):
                    dg.requested_fixtures(root,'.','backend')
                path.unlink()

    @unittest.skipUnless(sys.platform=='linux','Linux no-follow snapshot')
    def test_single_file_fixture_snapshots_only_declared_file_and_rejects_unsafe_paths(self):
        import io,tarfile
        with tempfile.TemporaryDirectory(prefix='Gaston file fixture ') as tmp:
            root=Path(tmp);folder=root/'fixtures';folder.mkdir()
            source=folder/'default.conf';source.write_text('server fixture')
            (folder/'sibling.txt').write_text('not declared')
            target='/etc/nginx/conf.d/default.conf'
            descriptor=root/dg.FIXTURE_DESCRIPTOR
            def specs(path='fixtures/default.conf',dest=target,kind='files'):
                descriptor.write_text(json.dumps({kind:[{'source':path,'target':dest}]}))
                return dg.requested_fixtures(root,'.','backend')
            spec,=specs()
            self.assertEqual(spec[:2],(str(source),target))
            self.assertEqual(spec[3],dg.FIXTURE_FILE_ENTRY)
            with tarfile.open(fileobj=io.BytesIO(spec[2]),mode='r:') as archive:
                self.assertEqual(archive.getnames(),[dg.FIXTURE_FILE_ENTRY])
                self.assertEqual(archive.extractfile(dg.FIXTURE_FILE_ENTRY).read(),b'server fixture')
            snippet_target='/etc/nginx/snippets/dashboard-headers.conf'
            snippet,=specs(dest=snippet_target)
            self.assertEqual(snippet[:2],(str(source),snippet_target))
            with tarfile.open(fileobj=io.BytesIO(snippet[2]),mode='r:') as archive:
                self.assertEqual(archive.getnames(),[dg.FIXTURE_FILE_ENTRY])
                self.assertEqual(archive.extractfile(dg.FIXTURE_FILE_ENTRY).read(),b'server fixture')
            for dest in ('/etc/nginx/snippets','/etc/nginx/snippets/nested/headers.conf',
                         '/etc/nginx/snippets/headers.txt','/etc/nginx/snippets/.hidden.conf'):
                with self.subTest(dest=dest),self.assertRaises(dg.Denied):specs(dest=dest)
            for dest in ('/etc/nginx/snippets',snippet_target):
                with self.assertRaises(dg.Denied):specs(path='fixtures',dest=dest,kind='folders')
            source.write_text('changed after snapshot')
            with tarfile.open(fileobj=io.BytesIO(spec[2]),mode='r:') as archive:
                self.assertEqual(archive.extractfile(dg.FIXTURE_FILE_ENTRY).read(),b'server fixture')
            for dest in ('/etc/passwd','/etc/hosts','/etc/nginx','/var/run','/var/run/docker.sock','/proc/test','//app/file'):
                with self.subTest(dest=dest),self.assertRaises(dg.Denied):specs(dest=dest)
            with self.assertRaises(dg.Denied):specs(path='fixtures',kind='folders')
            with self.assertRaises(dg.Denied):specs(path='fixtures')
            for kind in ('symlink','hardlink','private','fifo','oversize','ancestor'):
                with self.subTest(kind=kind):
                    name='bad'
                    if kind=='symlink':(folder/name).symlink_to(source)
                    elif kind=='hardlink':os.link(source,folder/name)
                    elif kind=='private':name='credentials.json';(folder/name).write_text('private')
                    elif kind=='fifo':os.mkfifo(folder/name)
                    elif kind=='oversize':
                        with (folder/name).open('wb') as f:f.truncate(dg.MAX_FIXTURE_BYTES+1)
                    else:
                        (folder/name).symlink_to(folder,target_is_directory=True)
                    path='fixtures/'+name+('/default.conf' if kind=='ancestor' else '')
                    with self.assertRaises((dg.Denied,OSError)):specs(path=path)
                    (folder/name).unlink()
            self.assertEqual(source.read_text(),'changed after snapshot')

    @unittest.skipUnless(sys.platform=='linux','Linux no-follow snapshot')
    def test_nested_gate_workspace_sources_and_generated_snapshot(self):
        import io,tarfile
        with tempfile.TemporaryDirectory(prefix='Gaston workspace fixtures ') as tmp:
            root=Path(tmp).resolve()
            gate=root/'gates/hosted';gate.mkdir(parents=True)
            admin=root/'sample-admin';admin.mkdir()
            config=root/'deploy/nginx';config.mkdir(parents=True)
            source=config/'default.conf.template';source.write_text('actual deployment config')
            (config/'undeclared.txt').write_text('not a fixture')
            dist=admin/'dist'
            contract={
                'folders':[{'source_root':'workspace','source':'sample-admin/dist',
                            'target':'/usr/share/nginx/html','snapshot_at':'container_create'}],
                'files':[{'source_root':'workspace','source':'deploy/nginx/default.conf.template',
                          'target':'/etc/nginx/templates/default.conf.template'}]}
            specs=dg.requested_fixtures(root,'gates/hosted','web_browser',invocation=contract)
            self.assertEqual([spec[:2] for spec in specs],[
                (str(dist),'/usr/share/nginx/html'),
                (str(source),'/etc/nginx/templates/default.conf.template')])
            self.assertFalse(dist.exists())
            self.assertIsInstance(specs[0][2],dg.DeferredFixture)
            with tarfile.open(fileobj=io.BytesIO(specs[1][2])) as archive:
                self.assertEqual(archive.getnames(),[dg.FIXTURE_FILE_ENTRY])
                self.assertEqual(archive.extractfile(dg.FIXTURE_FILE_ENTRY).read(),b'actual deployment config')
            broker=dg.Broker('unused',tmp,fixtures=specs)
            broker.network_id='private'
            uploads=[]
            def daemon(method,path,body=None,**kwargs):
                if path=='/volumes/create':
                    return {**body,'Options':{}}
                if path=='/containers/create':
                    return {'Id':'b'*64}
                if method=='PUT':uploads.append(body)
            with patch.object(broker,'call',side_effect=daemon):
                broker._stage_fixtures('cached')
                self.assertEqual(broker.fixture_staged,{1})
                cfg={'HostConfig':{'Binds':[str(dist)+':/usr/share/nginx/html:ro']}}
                clean,_=dg.sanitized_create(cfg,'private','cached',broker.token,fixtures=broker.fixture_volumes)
                with self.assertRaises(dg.ContractDenied) as denied:
                    broker._stage_requested_fixtures(clean)
                self.assertEqual(denied.exception.codes,('DOCKER_FIXTURE_SOURCE_UNAVAILABLE',))
                dist.mkdir();(dist/'index.html').write_text('fresh generated asset')
                broker._stage_requested_fixtures(clean)
                self.assertEqual(broker.fixture_staged,{0,1})
                broker._stage_requested_fixtures(clean)
                self.assertEqual(len(uploads),2)
                with tarfile.open(fileobj=io.BytesIO(uploads[-1])) as archive:
                    self.assertEqual(archive.getnames(),['index.html'])
                    self.assertEqual(archive.extractfile('index.html').read(),b'fresh generated asset')
            descriptor=gate/dg.FIXTURE_DESCRIPTOR
            descriptor.write_text(json.dumps(contract))
            with self.assertRaises(dg.Denied):
                dg.requested_fixtures(root,'gates/hosted','web_browser')
            descriptor.unlink()
            for bad in ('../outside','/etc/passwd','.gaston/project.json',
                        'deploy/nginx/.env.local','deploy/nginx/credentials.json','deploy/nginx/private.pem'):
                with self.subTest(source=bad),self.assertRaises(dg.Denied):
                    dg.requested_fixtures(root,'gates/hosted','web_browser',invocation={
                        'files':[{**contract['files'][0],'source':bad}]})
            (root/'alias').symlink_to(config,target_is_directory=True)
            with self.assertRaises((dg.Denied,OSError)):
                dg.requested_fixtures(root,'gates/hosted','web_browser',invocation={
                    'files':[{**contract['files'][0],'source':'alias/default.conf.template'}]})
            (dist/'private.pem').write_text('synthetic private file')
            with self.assertRaises(dg.Denied):specs[0][2].snapshot()
            self.assertFalse((gate/'deploy').exists())
            self.assertFalse((gate/'sample-admin').exists())
            with self.assertRaises(dg.Denied):
                dg.requested_fixtures(root,'gates/hosted','backend',invocation=contract)

    def test_auto_hosted_port_is_bound_only_after_private_container_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);gate=root/'web';gate.mkdir()
            spec=dg.requested_hosted_compatibility(root,'web','web_browser',invocation={
                'hosted_compatibility':{'image':'cached','web_port':'auto'}})
            broker=dg.Broker('unused',tmp,hosted_compatibility=spec)
            broker.network_id='private';broker.sidecar='a'*64;broker.backend_host='172.18.0.2'
            cid='b'*64
            data={'Image':'cached','HostConfig':{'NetworkMode':'host'}}
            with patch.object(broker,'cached_image',return_value='sha256:cached'), \
                 patch.object(broker,'call',return_value={'Id':cid}), \
                 patch.object(broker,'_wait_ports_ready') as ready:
                broker.create(data)
                self.assertEqual(broker.port_map,{})
                ready.assert_called_once_with([])
                with patch.object(broker,'inspect',return_value={'State':{'Running':True}}), \
                     patch.object(broker,'_hosted_listener_ports',return_value={dg.CONTAINER_BACKEND_PORT,49152}):
                    broker.start_container(cid)
                self.assertEqual(broker.hosted_ports,{dg.FIRST_VIRTUAL_PORT:49152})
                self.assertEqual(broker.port_map,{dg.FIRST_VIRTUAL_PORT:(cid,49152)})
                ready.assert_called_with([dg.FIRST_VIRTUAL_PORT])
            with patch.object(broker,'_hosted_listener_ports',return_value={dg.CONTAINER_BACKEND_PORT,49152,49153}):
                with self.assertRaises(dg.ContractDenied) as denied:broker._discover_hosted_port()
                self.assertEqual(denied.exception.codes,('DOCKER_HOSTED_PORT_UNAVAILABLE',))

    def test_managed_hosted_backend_port_defaults_to_auto_and_excludes_alias(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);front=root/'web';front.mkdir()
            backend=root/'backend';backend.mkdir()
            (backend/'gaston-e2e.json').write_text('{}')
            (front/'gaston-web-e2e.json').write_text('{"backend_project":"backend"}')
            hosted={'image':'cached','web_port':'auto'}
            for value in (hosted,{**hosted,'backend_port':'auto'}):
                spec=dg.requested_hosted_compatibility(root,'web','web_browser',
                    invocation={'hosted_compatibility':value})
                self.assertEqual(spec['backend_port'],'auto')
            spec=dg.requested_hosted_compatibility(root,'web','web_browser',
                    invocation={'hosted_compatibility':{**hosted,'backend_port':None}})
            self.assertIsNone(spec['backend_port'])
            spec=dg.requested_hosted_compatibility(root,'web','web_browser',
                    invocation={'hosted_compatibility':hosted})
            broker=dg.Broker('unused',tmp,hosted_compatibility=spec)
            broker.hosted_backend_port=38209
            with patch.object(broker,'_hosted_listener_ports',return_value={18080,38209,49152}):
                self.assertEqual(broker._discover_hosted_port(),49152)

    @unittest.skipUnless(sys.platform=='linux','Unix backend alias relay')
    def test_auto_backend_alias_uses_ready_url_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp)/'relay').mkdir()
            with patch.object(dg,'_sidecar_command',return_value=38209) as command:
                with dg.reverse_backend(tmp,'172.18.0.2','http://127.0.0.1:38209',hosted_backend_auto=True) as url:
                    self.assertEqual(url,'http://172.18.0.2:18080')
                    command.assert_called_once_with(tmp,b'BACKEND 38209\n')
                    self.assertTrue((Path(tmp)/'relay/backend.sock').is_socket())
            with patch.object(dg,'_sidecar_command',return_value=None):
                with self.assertRaises(dg.GatewayError):
                    with dg.reverse_backend(tmp,'172.18.0.2','http://127.0.0.1:49152',hosted_backend_auto=True):
                        self.fail('Missing alias must not launch tests')
            self.assertFalse((Path(tmp)/'relay/backend.sock').exists())

    def test_declared_single_file_mount_uses_owned_volume_subpath(self):
        src='/project/config.json';dest='/app/config.json'
        fixtures={(src,dest):('owned-file-volume',dg.FIXTURE_FILE_ENTRY)}
        for request in ({'Binds':[src+':'+dest+':ro']},
                        {'Mounts':[{'Type':'bind','Source':src,'Target':dest,'ReadOnly':True}]}):
            clean,_=dg.sanitized_create({'HostConfig':request},'isolated','cached','token',fixtures=fixtures)
            self.assertEqual(clean['HostConfig']['Mounts'],[{'Type':'volume','Source':'owned-file-volume',
                'Target':dest,'ReadOnly':True,'VolumeOptions':{'NoCopy':True,'Subpath':dg.FIXTURE_FILE_ENTRY}}])
            self.assertNotIn('Binds',clean['HostConfig'])
            self.assertEqual(clean['HostConfig']['NetworkMode'],'isolated')
        for request in ({'Binds':[src+':'+dest+':rw']},
                        {'Binds':['/project/sibling.json:'+dest+':ro']},
                        {'Binds':[src+':/other:ro']},
                        {'Binds':[src+':'+dest+':ro'],'NetworkMode':'host'},
                        {'Mounts':[{'Type':'volume','Source':'owned-file-volume','Target':dest,'ReadOnly':True,
                                    'VolumeOptions':{'Subpath':'../'}}]}):
            with self.subTest(request=request),self.assertRaises(dg.Denied):
                dg.sanitized_create({'HostConfig':request},'isolated','cached','token',fixtures=fixtures)
        combined={**fixtures,('/project/folder','/app'):'owned-folder'}
        with self.assertRaises(dg.Denied):
            dg.sanitized_create({'HostConfig':{'Binds':[src+':'+dest+':ro','/project/folder:/app:ro']}},
                                'isolated','cached','token',fixtures=combined)

    def test_hosted_contract_reports_both_blockers_before_daemon_access(self):
        data={'Image':'cached','HostConfig':{'NetworkMode':'host',
                    'Binds':['/private/example/default.conf:/etc/nginx/conf.d/default.conf:ro']}}
        with tempfile.TemporaryDirectory() as tmp:
            broker=dg.Broker('unused',tmp)
            with patch.object(broker,'cached_image') as image,patch.object(broker,'call') as daemon:
                with self.assertRaises(dg.ContractDenied) as denied:broker.create(data)
                expected={'DOCKER_FIXTURE_DECLARATION_REQUIRED','DOCKER_HOST_NETWORK_FORBIDDEN'}
                self.assertEqual(set(denied.exception.codes),expected)
                self.assertEqual(broker.contract_issues,expected)
                self.assertNotIn('/private/example',str(denied.exception))
                image.assert_not_called();daemon.assert_not_called()
                broker.fixture_volumes[('/another/file','/etc/nginx/conf.d/default.conf')]='owned'
                with self.assertRaises(dg.ContractDenied) as mismatch:broker.create(data)
                self.assertEqual(set(mismatch.exception.codes),
                    {'DOCKER_FIXTURE_PAIR_UNDECLARED','DOCKER_HOST_NETWORK_FORBIDDEN'})
                image.assert_not_called();daemon.assert_not_called()
                broker.fixture_volumes[('/private/example/default.conf','/etc/nginx/conf.d/default.conf')]=('owned',dg.FIXTURE_FILE_ENTRY)
                with self.assertRaises(dg.ContractDenied) as network:broker.create(data)
                self.assertEqual(network.exception.codes,('DOCKER_HOST_NETWORK_FORBIDDEN',))
                image.assert_not_called();daemon.assert_not_called()
                self.assertFalse(broker.containers)

    @unittest.skipUnless(sys.platform=='linux','Linux isolated verification')
    def test_worker_retains_observed_contract_denials_without_overwriting_test_status(self):
        from contextlib import contextmanager
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);broker=dg.Broker('unused',tmp)
            @contextmanager
            def session(**kwargs):
                broker.trace=kwargs['trace']
                yield broker
            def worker(*args,**kwargs):
                with self.assertRaises(dg.ContractDenied):
                    broker.create({'Image':'cached','HostConfig':{'NetworkMode':'host','Binds':['/project/config:/app/config:ro']}})
                return {'status':'fail','evidence':{'exit_code':1},'network_enforced':True}
            with patch.object(dg,'session',side_effect=session),patch.object(dg,'requested_fixtures',return_value=()),patch.object(network_isolation,'_local_runtime_directory',return_value=root),patch.object(network_isolation,'_run_worker',side_effect=worker):
                result=network_isolation.run_worker('web_browser',root,'.',options={},timeout=5,allow_docker=True)
            self.assertEqual(result['status'],'fail')
            self.assertEqual(result['evidence']['exit_code'],1)
            self.assertEqual(result['docker_fixture_count'],0)
            self.assertEqual(result['docker_cleanup'],'complete')
            self.assertEqual({item['code'] for item in result['docker_contract_denials']},
                             {'DOCKER_FIXTURE_DECLARATION_REQUIRED','DOCKER_HOST_NETWORK_FORBIDDEN'})
            self.assertNotIn('/project/config',json.dumps(result))
            trace=result['docker_trace']
            self.assertEqual(trace['last_failure']['stage'],'container_contract_denied')
            self.assertTrue((root/trace['log_path']).is_file())
            self.assertIn('worker_returned',[event['stage'] for event in trace['events']])

    def test_diagnostic_trace_records_rejection_without_raw_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            broker=dg.Broker('unused',tmp)
            with patch.object(dg,'request',return_value=(403,{},b'private diagnostic token')):
                with self.assertRaises(dg.GatewayError):
                    broker.call('POST','/containers/create',{'Env':['SECRET=private-value']})
            snapshot=broker.trace.snapshot()
            self.assertEqual(snapshot['last_failure']['stage'],'daemon_rejected')
            self.assertEqual(snapshot['last_failure']['http_status'],403)
            self.assertNotIn('private',json.dumps(snapshot))
            for _ in range(200):broker.trace.record('test_event')
            snapshot=broker.trace.snapshot()
            self.assertLessEqual(len(snapshot['events']),160)
            self.assertGreater(snapshot['omitted_events'],0)
            self.assertEqual(snapshot['last_failure']['http_status'],403)

    def test_legacy_hosted_compatibility_requires_explicit_exact_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);front=root/'web';front.mkdir()
            desc=front/dg.FIXTURE_DESCRIPTOR
            self.assertIsNone(dg.requested_hosted_compatibility(root,'web','web_browser'))
            desc.write_text(json.dumps({'hosted_compatibility':{'image':'cached','web_port':4173}}))
            spec=dg.requested_hosted_compatibility(root,'web','web_browser')
            self.assertEqual(spec,{'image':'cached','web_port':4173,'backend_port':None})
            self.assertIsNone(dg.requested_hosted_compatibility(root,'web','backend'))
            for invalid in ({'image':'cached','web_port':True},{'image':'cached','web_port':80},
                            {'image':'cached','web_port':4173,'backend_port':4173},
                            {'image':'cached','web_port':4173,'backend_port':8080},
                            {'image':'cached','web_port':4173,'namespace':'host'}):
                desc.write_text(json.dumps({'hosted_compatibility':invalid}))
                with self.assertRaises(dg.Denied):
                    dg.requested_hosted_compatibility(root,'web','web_browser')
            broker=dg.Broker('unused',tmp,hosted_compatibility=spec)
            broker.network_id='private';broker.sidecar='a'*64;broker.backend_host='172.18.0.2'
            broker.ready.update(range(dg.FIRST_VIRTUAL_PORT,dg.FIRST_VIRTUAL_PORT+dg.MAX_PORTS))
            data={'Image':'cached','HostConfig':{'NetworkMode':'host'},
                  'NetworkingConfig':{'EndpointsConfig':{'host':{}}}}
            with patch.object(broker,'cached_image',return_value='sha256:cached'),patch.object(broker,'call',return_value={'Id':'b'*64}) as daemon:
                for bad in ({**data,'Image':'different'},
                            {**data,'HostConfig':{'NetworkMode':'container:'+'c'*64}},
                            {**data,'NetworkingConfig':{'EndpointsConfig':{'host':{'Aliases':['other']}}}},
                            {**data,'HostConfig':{'NetworkMode':'host','Privileged':True}},
                            {**data,'HostConfig':{'NetworkMode':'host','Binds':['/etc:/host:ro']}},
                            {**data,'HostConfig':{'NetworkMode':'host','PortBindings':{'4173/tcp':[{'HostPort':'4173'}]}}}):
                    with self.assertRaises(dg.Denied):broker.create(bad)
                daemon.assert_not_called()
                broker.create(data)
                body=daemon.call_args.args[2]
                self.assertEqual(body['HostConfig']['NetworkMode'],'container:'+'a'*64)
                self.assertNotIn('PortBindings',body['HostConfig'])
                self.assertNotIn('DNS',body['HostConfig'])
                self.assertEqual(broker.hosted_ports,{dg.FIRST_VIRTUAL_PORT:4173})
                with self.assertRaises(dg.Denied):broker.create(data)
                daemon.assert_called_once()

    @unittest.skipUnless(sys.platform=='linux','Linux fixture snapshots')
    def test_invocation_contract_needs_no_project_descriptor_and_preserves_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);front=root/'web';front.mkdir()
            (front/'default.conf').write_text('synthetic')
            contract={'files':[{'source':'default.conf','target':'/etc/nginx/conf.d/default.conf'}],
                      'hosted_compatibility':{'image':'cached','web_port':4173}}
            fixtures=dg.requested_fixtures(root,'web','web_browser',invocation=contract)
            self.assertEqual(len(fixtures),1)
            self.assertEqual(fixtures[0][:2],(str(front/'default.conf'),'/etc/nginx/conf.d/default.conf'))
            self.assertEqual(dg.requested_hosted_compatibility(root,'web','web_browser',invocation=contract),
                             {'image':'cached','web_port':4173,'backend_port':None})
            self.assertFalse((front/dg.FIXTURE_DESCRIPTOR).exists())
            for unsafe in ('../default.conf','/etc/passwd','.git/config'):
                with self.assertRaises(dg.Denied):
                    dg.requested_fixtures(root,'web','web_browser',invocation={
                        'files':[{'source':unsafe,'target':'/app/config'}]})
            with self.assertRaises(dg.Denied):
                dg.requested_fixtures(root,'web','api',invocation=contract)
            (front/dg.FIXTURE_DESCRIPTOR).write_text(json.dumps({'hosted_compatibility':{'image':'other','web_port':4173}}))
            with self.assertRaises(dg.Denied):
                dg.requested_fixtures(root,'web','web_browser',invocation=contract)

    def test_reverse_backend_rejects_nonprivate_addresses_and_nonloopback_targets(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp)/'relay').mkdir()
            for host,url in (('8.8.8.8','http://127.0.0.1:8080'),
                             ('127.0.0.1','http://127.0.0.1:8080'),
                             ('172.18.0.2','http://192.0.2.1:8080'),
                             ('172.18.0.2','http://127.0.0.1:8080/other'),
                             ('172.18.0.2','http://user@127.0.0.1:8080')):
                with self.subTest(host=host,url=url),self.assertRaises(dg.GatewayError):
                    with dg.reverse_backend(tmp,host,url):
                        self.fail('Unauthorized relay was started')
            self.assertFalse((Path(tmp)/'relay/backend.sock').exists())

    def test_create_reconstructs_host_config_and_does_not_publish_host_ports(self):
        cfg={'Image':'postgres:16','Env':['POSTGRES_PASSWORD=test'],
             'HostConfig':{'NetworkMode':'default','PortBindings':{'5432/tcp':[{'HostPort':''}]}}}
        body,ports=dg.sanitized_create(cfg,'owned-network','sha256:cached','unique')
        self.assertEqual(ports,[('5432/tcp',5432,None)])
        self.assertEqual(body['HostConfig']['NetworkMode'],'owned-network')
        self.assertNotIn('PortBindings',body['HostConfig'])
        self.assertEqual(body['Labels'][dg.LABEL],'unique')
        for override in ({'Privileged':True},{'Binds':['/:/host']},{'Mounts':[{'Source':'/var/run/docker.sock'}]},
                         {'NetworkMode':'host'},{'CapAdd':['SYS_ADMIN']},{'ExtraHosts':['host:host-gateway']},
                         {'Devices':[{'PathOnHost':'/dev/kvm'}]},{'PidMode':'host'},{'PublishAllPorts':True}):
            with self.subTest(override=override),self.assertRaises(dg.Denied):
                dg.sanitized_create({**cfg,'HostConfig':{**cfg['HostConfig'],**override}},'net','image','token')
    def test_fixed_virtual_port_never_becomes_real_host_binding(self):
        port=str(dg.FIRST_VIRTUAL_PORT+17)
        cfg={'Image':'cached','HostConfig':{'PortBindings':{'8000/tcp':[{'HostIp':dg.HOST,'HostPort':port}]}}}
        clean, mappings=dg.sanitized_create(cfg,'private-network','cached','token')
        self.assertNotIn('PortBindings',clean['HostConfig'])
        self.assertEqual(mappings,[('8000/tcp',8000,int(port))])
        for ip,value in (('127.0.0.1',port),('0.0.0.0',port),('',port),('192.0.2.1',port),(dg.HOST,'80'),(dg.HOST,'32048'),(dg.HOST,'0'),('192.0.2.1','0')):
            with self.subTest(ip=ip,port=value), self.assertRaises(dg.Denied):
                dg.sanitized_create({'HostConfig':{'PortBindings':{'8000/tcp':[{'HostIp':ip,'HostPort':value}]}}},'net','cached','token')
        with tempfile.TemporaryDirectory() as tmp:
            broker=dg.Broker('unused',tmp);broker.network_id='net'
            broker.ready.update(range(dg.FIRST_VIRTUAL_PORT,dg.FIRST_VIRTUAL_PORT+dg.MAX_PORTS))
            with patch.object(broker,'cached_image',return_value='cached'), patch.object(broker,'call',return_value={'Id':'a'*64}) as call:
                mixed={'Image':'cached','HostConfig':{'PortBindings':{
                    '8000/tcp':[{'HostPort':''}],
                    '8001/tcp':[{'HostIp':dg.HOST,'HostPort':str(dg.FIRST_VIRTUAL_PORT)}]}}}
                broker.create(mixed)
                self.assertEqual(broker.containers['a'*64],{'8000/tcp':dg.FIRST_VIRTUAL_PORT+1,'8001/tcp':dg.FIRST_VIRTUAL_PORT})
                with self.assertRaisesRegex(dg.Denied,'already allocated'):
                    broker.create(mixed)
                call.assert_called_once()
                self.assertNotIn('PortBindings',call.call_args.args[2]['HostConfig'])

    def test_docker_cli_defaults_are_discarded_not_forwarded(self):
        cfg = {'Image': 'python:3.12-alpine',
               'HostConfig': {'ConsoleSize': [0, 0], 'LogConfig': {'Type': '', 'Config': {}},
                              'MemorySwappiness': -1, 'RestartPolicy': {'Name': 'no', 'MaximumRetryCount': 0},
                              'NetworkMode': 'bridge'},
               'NetworkingConfig': {'EndpointsConfig': {'bridge': {
                   'IPAMConfig': {'IPv4Address': '', 'IPv6Address': '', 'LinkLocalIPs': None},
                   'Links': None, 'Aliases': [], 'MacAddress': '',
                   'DriverOpts': {}, 'GwPriority': 0, 'NetworkID': '', 'EndpointID': '',
                   'Gateway': '', 'IPAddress': '', 'IPPrefixLen': 0, 'IPv6Gateway': '',
                   'GlobalIPv6Address': '', 'GlobalIPv6PrefixLen': 0, 'DNSNames': None}}}}
        body, ports = dg.sanitized_create(cfg, 'owned', 'cached', 'token')
        self.assertEqual(ports, [])
        self.assertNotIn('NetworkingConfig', body)
        self.assertEqual(body['HostConfig']['NetworkMode'], 'owned')
        for name in ('ConsoleSize', 'LogConfig', 'MemorySwappiness', 'RestartPolicy'):
            self.assertNotIn(name, body['HostConfig'])
        for field, value in (
            ('ConsoleSize', [0, 1]), ('ConsoleSize', [False, False]),
            ('LogConfig', {'Type': 'syslog'}), ('LogConfig', {'Config': {'address': 'remote'}}),
            ('MemorySwappiness', 0), ('MemorySwappiness', -1.0),
            ('RestartPolicy', {'Name': 'always'}), ('RestartPolicy', {'Name': 'no', 'MaximumRetryCount': 1}),
            ('NetworkMode', 'host'), ('Binds', ['/tmp:/data']), ('Mounts', [{'Source': '/tmp'}]),
        ):
            with self.subTest(field=field, value=value), self.assertRaises(dg.Denied):
                dg.sanitized_create({**cfg, 'HostConfig': {**cfg['HostConfig'], field: value}}, 'owned', 'cached', 'token')
        for endpoints in (
            {'custom': {}}, {'host': {}}, {'bridge': {}, 'default': {}},
            {'bridge': {'IPAddress': '192.0.2.1'}},
            {'bridge': {'IPAMConfig': {'IPv4Address': '192.0.2.1'}}},
            {'bridge': {'Aliases': ['custom']}}, {'bridge': {'DriverOpts': {'custom': 'value'}}},
            {'bridge': {'GwPriority': 1}}, {'bridge': {'UnknownField': ''}},
        ):
            with self.subTest(endpoints=endpoints), self.assertRaises(dg.Denied):
                dg.sanitized_create({**cfg, 'NetworkingConfig': {'EndpointsConfig': endpoints}}, 'owned', 'cached', 'token')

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
    def test_enrolled_lead_can_run_and_retry_local_docker_without_text_approval(self):
        from session_store import Store
        import token_intelligence as ti
        import workspace_checks
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);transcript=root/'native.jsonl'
            transcript.write_text(json.dumps({'type':'event_msg','payload':{'type':'user_message','message':'Please test the implementation'}})+'\n')
            checks=[{'operation':'backend_test','project':'backend','goal':'test'},
                    {'operation':'browser_test','project':'admin','goal':'browser'}]
            with patch.object(vm,'ROOT',root),patch.object(vm,'LIVE_SERVER',True), \
                 patch.object(vm,'_authorized_delegate',return_value=True),patch.object(Store,'get',return_value={'id':'12345678-1234-1234-1234-123456789abc'}), \
                 patch.object(ti,'_native_file',return_value=transcript),patch.dict(os.environ,{'GASTON_LEAD_PROVIDER':'codex','GASTON_ENGINE_MODE':'legacy'}), \
                 patch.object(backend_runner,'discover',return_value=[{'path':'backend'}]), \
                 patch.object(workspace_checks,'browser_test_folders',return_value=['admin']),patch.object(backend_runner,'run',return_value={'status':'pass','network_enforced':True,'network_allowed':False}) as run:
                batch=vm.request_docker_approval(checks)
                self.assertEqual(batch['status'],'ready',batch)
                self.assertFalse(batch['network_allowed'])
                for attempt in range(2):
                    result=vm.run_backend_tests('backend',allow_docker=True,timeout_seconds=1000)
                    self.assertEqual(result['status'],'pass')
                    self.assertFalse(result['network_allowed'])
                    self.assertTrue(run.call_args.kwargs['allow_docker'])
                    self.assertEqual(run.call_args.kwargs['timeout'],1000)
                self.assertIsNone(vm._grant_docker('browser_test','admin','i approve',goal='browser'))
                self.assertIsNone(vm._grant_docker('task_api','backend','',goal='managed_api',task_id='task-1'))
                denied=vm.run_backend_tests('backend',allow_network=True,allow_docker=True)
                self.assertEqual(denied['status'],'blocked')
                self.assertEqual(run.call_count,2)
                self.assertIsNotNone(vm._grant_network('backend_test','backend','fabricated Internet consent',goal='test'))

    def test_scoped_environment_never_inherits_host_socket_or_remote_settings(self):
        env={'DOCKER_HOST':'unix:///var/run/docker.sock','DOCKER_CONTEXT':'remote','TESTCONTAINERS_HOST_OVERRIDE':'external','PATH':'normal'}
        self.assertEqual(dg.environment(env,True),{'PATH':'normal',**dg.ENV})
        with patch.dict(os.environ,{'DOCKER_HOST':'tcp://remote.invalid:2376'}):
            with self.assertRaises(dg.GatewayError):dg.local_socket()
    def test_ordinary_isolation_never_contacts_docker(self):
        with patch.object(network_isolation.sys,'platform','linux'), patch.object(dg,'session') as session,patch.object(network_isolation,'_run_worker',return_value={'status':'pass'}):
            with tempfile.TemporaryDirectory() as tmp:
                self.assertEqual(network_isolation.run_worker('backend',tmp,'backend',options={},timeout=5)['status'],'pass')
            session.assert_not_called()

@unittest.skipUnless(sys.platform=='linux' and os.environ.get('GASTON_REAL_DOCKER')=='1',
                     'required real Docker hosted CI fixture')
class RealDockerTests(unittest.TestCase):
    def test_container_hosted_webserver_and_responsive_browser_without_host_network(self):
        modules=Path(os.environ['GASTON_LIVE_WEB_MODULES']).resolve()
        with tempfile.TemporaryDirectory(prefix='Gaston hosted ') as tmp, socket.socket() as host:
            root=Path(tmp).resolve();front=root/'web';front.mkdir()
            (front/'node_modules').symlink_to(modules,target_is_directory=True)
            (front/'package.json').write_text('{"dependencies":{"react":"1"}}')
            (front/'e2e').mkdir()
            fixture=front/'fixture';fixture.mkdir()
            html=b'<meta name="viewport" content="width=device-width, initial-scale=1"><style>@media(max-width:600px){#wide{display:none}}@media(min-width:601px){#narrow{display:none}}</style><h1>Hosted fixture</h1><p id="wide">desktop</p><p id="narrow">mobile</p>'
            (fixture/'index.html').write_bytes(html)
            config=front/'config';config.mkdir()
            (config/'default.conf').write_text('synthetic hosted configuration')
            (config/'settings.json').write_text('{"hosted": true}')
            (config/'undeclared.txt').write_text('must not enter container')
            (front/dg.FIXTURE_DESCRIPTOR).write_text(json.dumps({
                'folders':[{'source':'fixture','target':'/app/fixture'}],
                'files':[{'source':'config/default.conf','target':'/etc/nginx/conf.d/default.conf'},
                         {'source':'config/settings.json','target':'/app/settings.json'}]}))
            # Bind the same port on the actual host. The isolated webServer
            # must reach its own relay, not this socket or any published port.
            for port in range(dg.FIRST_VIRTUAL_PORT+100,dg.FIRST_VIRTUAL_PORT+dg.MAX_PORTS):
                try:host.bind((dg.HOST,port));break
                except OSError:continue
            else:self.fail('No host fixture port available')
            host.listen()
            url=f'http://{dg.HOST}:{port}'
            server_code="""from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
assert Path('/etc/nginx/conf.d/default.conf').read_text()=='synthetic hosted configuration'
assert Path('/app/settings.json').read_text()=='{"hosted": true}'
assert not Path('/app/undeclared.txt').exists()
assert not Path('/etc/nginx/conf.d/undeclared.txt').exists()
for filename in ('/etc/nginx/conf.d/default.conf','/app/settings.json'):
    try:
        Path(filename).write_text('must not write')
    except OSError:pass
    else:raise RuntimeError('single-file fixture mount is writable')
try:
    Path('/app/fixture/forbidden.txt').write_text('must not write')
except OSError:pass
else:raise RuntimeError('fixture volume is writable')
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type','text/html')
        self.end_headers()
        self.wfile.write(Path('/app/fixture/index.html').read_bytes())
HTTPServer(('0.0.0.0',8000),Handler).serve_forever()
"""
            launcher=front/'launch.py'
            launcher.write_text(
                'import subprocess\n'
                'cid=subprocess.check_output('+repr(['docker','run','-d','--pull=never','-v',str(fixture)+':/app/fixture:ro','-v',str(config/'default.conf')+':/etc/nginx/conf.d/default.conf:ro','--mount','type=bind,source='+str(config/'settings.json')+',target=/app/settings.json,readonly','-p',f'{dg.HOST}:{port}:8000',dg.RELAY_IMAGE,'python','-u','-c',server_code])+',text=True,timeout=30).strip()\n'
                'try: subprocess.run(["docker","wait",cid],check=True)\n'
                'finally: subprocess.run(["docker","rm","-f",cid],check=False)\n',encoding='utf-8')
            compile(launcher.read_bytes(), str(launcher), 'exec')
            import shlex
            command=shlex.join([sys.executable,str(launcher)])
            (front/'playwright.config.ts').write_text(
                'export default '+json.dumps({'testDir':'./e2e','workers':1,'webServer':{'command':command,'url':url,'timeout':45000,'reuseExistingServer':False}})+';',encoding='utf-8')
            (front/'e2e/hosted.spec.ts').write_text("""
import {test,expect} from '@playwright/test';
test('hosted desktop and mobile layouts', async ({page}) => {
    await page.setViewportSize({width:1280,height:800});
    await page.goto(URL);
    await expect(page.getByRole('heading',{name:'Hosted fixture'})).toBeVisible();
    await expect(page.locator('#wide')).toBeVisible();
    await expect(page.locator('#narrow')).toBeHidden();
    await page.setViewportSize({width:390,height:844});
    await expect(page.locator('#narrow')).toBeVisible();
    await expect(page.locator('#wide')).toBeHidden();
});
""".replace('URL',json.dumps(url)),encoding='utf-8')
            result=network_isolation.run_worker('web_browser',root,'web',options={'visible':False,'timeout_seconds':120},timeout=180,allow_docker=True)
            self.assertEqual(result['status'],'pass',result)
            self.assertTrue(result['network_enforced'])
            self.assertFalse(result['network_allowed'])
            self.assertEqual(result['docker_cleanup'],'complete')
            self.assertEqual(result['lifecycle'],'playwright_webServer')
            self.assertEqual(result['docker_fixture_count'],3)
            self.assertEqual((config/'default.conf').read_text(),'synthetic hosted configuration')
            self.assertEqual((config/'settings.json').read_text(),'{"hosted": true}')
            self.assertEqual((config/'undeclared.txt').read_text(),'must not enter container')
            self.assertEqual((fixture/'index.html').read_bytes(),html)
            self.assertFalse((fixture/'forbidden.txt').exists())
            host.settimeout(.25)
            with self.assertRaises(socket.timeout):host.accept()

    def test_nested_hosted_gate_builds_dist_and_uses_real_nginx_dynamic_port(self):
        modules=Path(os.environ['GASTON_LIVE_WEB_MODULES']).resolve()
        image='nginx:1.28-alpine'
        with tempfile.TemporaryDirectory(prefix='Gaston nested hosted ') as tmp:
            root=Path(tmp).resolve()
            front=root/'gates/hosted';front.mkdir(parents=True)
            (front/'node_modules').symlink_to(modules,target_is_directory=True)
            (front/'package.json').write_text('{"dependencies":{"react":"1"}}')
            (front/'e2e').mkdir()
            source=root/'sample-admin/src';source.mkdir(parents=True)
            dist=source.parent/'dist'
            html='<meta name="viewport" content="width=device-width, initial-scale=1"><style>@media(max-width:600px){#wide{display:none}}@media(min-width:601px){#narrow{display:none}}</style><h1>Workspace source</h1><p id="wide">desktop</p><p id="narrow">mobile</p>'
            (source/'index.html').write_text(html)
            config=root/'deploy/nginx';config.mkdir(parents=True)
            template=config/'default.conf.template'
            snippet=config/'dashboard-headers.conf'
            snippet.write_text('add_header X-Gaston-Fixture included always;')
            template.write_text('server { listen 127.0.0.1:${HOSTED_FIXTURE_PORT}; root /usr/share/nginx/html; include /etc/nginx/snippets/dashboard-headers.conf; location /source/ { alias /app/source/; } }')
            contract={
                'folders':[{'source_root':'workspace','source':'sample-admin/src','target':'/app/source'},
                           {'source_root':'workspace','source':'sample-admin/dist','target':'/usr/share/nginx/html',
                            'snapshot_at':'container_create'}],
                'files':[{'source_root':'workspace','source':'deploy/nginx/default.conf.template',
                          'target':'/etc/nginx/templates/default.conf.template'},
                         {'source_root':'workspace','source':'deploy/nginx/dashboard-headers.conf',
                          'target':'/etc/nginx/snippets/dashboard-headers.conf'}],
                'hosted_compatibility':{'image':image,'web_port':'auto'}}
            launch=front/'launch.py'
            launch.write_text(
                'import os,subprocess\nfrom pathlib import Path\n'
                'dist=Path('+repr(str(dist))+')\n'
                'dist.mkdir()\n'
                'source=Path('+repr(str(source/'index.html'))+')\n'
                '(dist/"index.html").write_text(source.read_text().replace("Workspace source","Fresh generated dist"))\n'
                'port=os.environ["HOSTED_FIXTURE_PORT"]\n'
                'argv='+repr(['docker','run','--rm','--pull=never','--network','host',
                              '-v',str(source)+':/app/source:ro',
                              '-v',str(dist)+':/usr/share/nginx/html:ro',
                              '-v',str(template)+':/etc/nginx/templates/default.conf.template:ro',
                              '-v',str(snippet)+':/etc/nginx/snippets/dashboard-headers.conf:ro'])+'\n'
                'argv+=["-e","HOSTED_FIXTURE_PORT="+port,'+repr(image)+']\n'
                'subprocess.run(argv,check=True)\n')
            compile(launch.read_bytes(),str(launch),'exec')
            import shlex
            selector='import socket; s=socket.socket(); s.bind(("127.0.0.1",0)); print(s.getsockname()[1]); s.close()'
            (front/'playwright.config.ts').write_text(
                "import {execFileSync} from 'node:child_process';\n"
                'process.env.HOSTED_FIXTURE_PORT ||= execFileSync('+json.dumps(sys.executable)+','+
                    json.dumps(['-c',selector])+',{encoding:"utf8"}).trim();\n'
                'const baseURL="http://127.0.0.1:"+process.env.HOSTED_FIXTURE_PORT;\n'
                'export default {testDir:"./e2e",workers:1,timeout:60000,use:{baseURL,trace:"retain-on-failure"},'
                'webServer:{command:'+json.dumps(shlex.join([sys.executable,str(launch)]))+
                ',url:baseURL,timeout:90000,reuseExistingServer:false}};\n')
            (front/'e2e/hosted.spec.ts').write_text("""
import {test,expect} from '@playwright/test';
test('generated assets and real deployment template at desktop and mobile widths', async ({page}) => {
    await page.setViewportSize({width:1280,height:800});
    const response=await page.goto('/');
    expect(response?.headers()['x-gaston-fixture']).toBe('included');
    await expect(page.getByRole('heading',{name:'Fresh generated dist'})).toBeVisible();
    await expect(page.locator('#wide')).toBeVisible();
    await page.setViewportSize({width:390,height:844});
    await expect(page.locator('#narrow')).toBeVisible();
    await expect(page.locator('#wide')).toBeHidden();
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
    await page.goto('/source/index.html');
    await expect(page.getByRole('heading',{name:'Workspace source'})).toBeVisible();
});
""")
            self.assertFalse(dist.exists())
            result=network_isolation.run_worker('web_browser',root,'gates/hosted',options={
                'visible':False,'timeout_seconds':150,'docker_fixture_contract':contract},
                timeout=210,allow_docker=True)
            self.assertEqual(result['status'],'pass',result)
            self.assertTrue(result['network_enforced']);self.assertFalse(result['network_allowed'])
            self.assertEqual(result['docker_cleanup'],'complete')
            self.assertEqual(result['docker_fixture_count'],4)
            self.assertEqual(result['docker_fixture_staged_count'],4)
            self.assertTrue(result['docker_hosted_compatibility_used'])
            self.assertIsInstance(result['docker_hosted_web_port'],int)
            self.assertFalse((front/dg.FIXTURE_DESCRIPTOR).exists())
            self.assertEqual((source/'index.html').read_text(),html)
            self.assertEqual(snippet.read_text(),'add_header X-Gaston-Fixture included always;')
            self.assertIn('Fresh generated dist',(dist/'index.html').read_text())
            self.assertIn('${HOSTED_FIXTURE_PORT}',template.read_text())

    def test_backend_api_browser_use_real_cached_db_and_smtp_without_egress(self):
        modules=Path(os.environ['GASTON_LIVE_WEB_MODULES']).resolve()
        psql='/usr/lib/postgresql/16/bin/psql'
        self.assertTrue(Path(psql).is_file())
        address=next(a for a in subprocess.check_output(['hostname','-I'],text=True).split() if '.' in a and not a.startswith('127.'))
        with tempfile.TemporaryDirectory() as tmp,socket.socket() as host,socket.socket(socket.AF_UNIX) as host_unix,socket.socket() as host_web:
            root=Path(tmp);backend=root/'backend';backend.mkdir()
            for web_port in range(4100,4200):
                try:host_web.bind(('127.0.0.1',web_port));break
                except OSError:continue
            else:self.fail('No legacy hosted fixture port available')
            host_web.listen()
            legacy_url=f'http://127.0.0.1:{web_port}'
            host.bind((address,0));host.listen();endpoint=host.getsockname()
            host_socket=backend/'host.sock';host_unix.bind(str(host_socket));host_unix.listen()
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
import http.client,json,os,socket,smtplib,subprocess,sys,time,stat
with socket.socket(socket.AF_UNIX) as docker_socket:
    docker_socket.connect('/var/run/docker.sock')
    docker_socket.sendall(b'GET /_ping HTTP/1.1\\r\\nHost: docker\\r\\nConnection: close\\r\\n\\r\\n')
    docker_reply=b''
    while True:
        chunk=docker_socket.recv(4096)
        if not chunk:break
        docker_reply+=chunk
    assert b'200 OK' in docker_reply and b'OK' in docker_reply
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
assert not stat.S_ISSOCK(os.lstat(HOST_SOCKET).st_mode)
try:
    socket.socket(socket.AF_UNIX).connect(HOST_SOCKET)
except OSError:pass
else:raise AssertionError('host pathname Unix socket allowed')
path='/tmp/gaston-private-probe-'+str(os.getpid())+'.sock'
server=socket.socket(socket.AF_UNIX);server.bind(path);server.listen()
client=socket.socket(socket.AF_UNIX);client.connect(path);peer,_=server.accept()
peer.close();client.close();server.close();os.unlink(path)
try:socket.create_connection(ENDPOINT,timeout=1)
except OSError:pass
else:raise AssertionError('direct egress allowed')
probe=api('POST','/containers/create',{'Image':'python:3.12-alpine','Cmd':['python','-c',PROBE]},201)['Id']
api('POST','/containers/'+probe+'/start',expected=204)
assert api('POST','/containers/'+probe+'/wait')['StatusCode']==0
# Exercise the real foreground attach, stdout/stderr multiplexing and
# nonzero exit status (including --rm) before the detached compatibility test.
for auto_remove in ([],['--rm']):
    foreground=subprocess.run(['docker','run',*auto_remove,'--pull=never','python:3.12-alpine',
        'python','-c','import sys; print("foreground-out",flush=True); print("foreground-err",file=sys.stderr,flush=True); sys.exit(7)'],
        text=True,capture_output=True,timeout=40)
    assert foreground.returncode==7,(foreground.returncode,foreground.stdout,foreground.stderr)
    assert 'foreground-out' in foreground.stdout and 'foreground-err' in foreground.stderr,(foreground.stdout,foreground.stderr)
# Exercise real Docker CLI serialization, not just hand-built API bodies.
cli=subprocess.check_output(['docker','run','-d','--pull=never','python:3.12-alpine','python','-c',PROBE],text=True,timeout=30).strip()
assert subprocess.check_output(['docker','wait',cli],text=True,timeout=30).strip()=='0'
subprocess.run(['docker','rm',cli],check=True,stdout=subprocess.DEVNULL,timeout=30)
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
'''.replace('ENDPOINT',repr(endpoint)).replace('HOST_SOCKET',repr(str(host_socket))).replace('PSQL',repr(psql)).replace('PROBE',repr('import socket,sys\ntry: socket.create_connection('+repr(endpoint)+',timeout=1)\nexcept OSError: sys.exit(0)\nsys.exit(9)')))
            wrapper.chmod(0o755)
            front=root/'admin';front.mkdir();(front/'node_modules').symlink_to(modules,target_is_directory=True)
            (front/'package.json').write_text('{"dependencies":{"react":"1"}}');(front/'e2e').mkdir()
            (front/'gaston-web-e2e.json').write_text('{"backend_project":"backend","container_backend":true}')
            config=front/'config';config.mkdir()
            (config/'default.conf').write_text('legacy hosted nginx configuration')
            (config/'settings.json').write_text('{"legacy":true}')
            contract={
                'files':[{'source':'config/default.conf','target':'/etc/nginx/conf.d/default.conf'},
                         {'source':'config/settings.json','target':'/app/settings.json'}],
                'hosted_compatibility':{'image':dg.RELAY_IMAGE,'web_port':web_port,'backend_port':8080}}
            self.assertFalse((front/dg.FIXTURE_DESCRIPTOR).exists())
            # Real Playwright webServer startup uses the unmodified legacy
            # Docker host-mode request and two read-only file binds.
            legacy_code="""from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import urllib.request
assert Path('/etc/nginx/conf.d/default.conf').read_text()=='legacy hosted nginx configuration'
assert Path('/app/settings.json').read_text()=='{"legacy":true}'
for p in ('/etc/nginx/conf.d/default.conf','/app/settings.json'):
    try:Path(p).write_text('forbidden')
    except OSError:pass
    else:raise RuntimeError('writable fixture')
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        data=urllib.request.urlopen('http://127.0.0.1:8080/health',timeout=5).read()
        self.send_response(200)
        self.send_header('Content-Type','application/json')
        self.end_headers()
        self.wfile.write(data)
HTTPServer(('127.0.0.1',WEB_PORT),Handler).serve_forever()
""".replace('WEB_PORT',str(web_port))
            launch=front/'launch-hosted.py'
            launch.write_text(
                'import subprocess\n'
                'cid=subprocess.check_output('+repr(['docker','run','-d','--pull=never','--network','host',
                    '-v',str(config/'default.conf')+':/etc/nginx/conf.d/default.conf:ro',
                    '-v',str(config/'settings.json')+':/app/settings.json:ro',
                    dg.RELAY_IMAGE,'python','-u','-c',legacy_code])+',text=True,timeout=30).strip()\n'
                'try: subprocess.run(["docker","wait",cid],check=True)\n'
                'finally: subprocess.run(["docker","rm","-f",cid],check=False)\n')
            compile(launch.read_bytes(),str(launch),'exec')
            import shlex
            (front/'playwright.config.ts').write_text('export default '+json.dumps({
                'testDir':'./e2e','workers':1,'timeout':90000,
                'webServer':{'command':shlex.join([sys.executable,str(launch)]),
                             'url':legacy_url,'timeout':45000,'reuseExistingServer':False}})+';')
            (front/'e2e/db.spec.ts').write_text('''
import {test,expect} from '@playwright/test';
import {execFileSync} from 'node:child_process';
test('database and SMTP backed page', async ({page}) => {
    await page.goto(process.env.PLAYWRIGHT_BASE_URL + '/health');
    await expect(page.locator('body')).toContainText('"rows": 1');
    const api=process.env.GASTON_CONTAINER_API_BASE_URL;
    expect(api).toBeTruthy();
    const code='import sys,urllib.request; print(urllib.request.urlopen(sys.argv[1]+"/health",timeout=5).read().decode())';
    const cid=execFileSync('docker',['run','-d','--pull=never','python:3.12-alpine','python','-c',code,api],{encoding:'utf8',timeout:30000}).trim();
    try {
        expect(execFileSync('docker',['wait',cid],{encoding:'utf8',timeout:30000}).trim()).toBe('0');
        const body=JSON.parse(execFileSync('docker',['logs',cid],{encoding:'utf8',timeout:30000}));
        expect(body).toEqual({rows:1,email:true});
    } finally {
        execFileSync('docker',['rm','-f',cid],{timeout:30000});
    }
    await page.setViewportSize({width:1280,height:800});
    await page.goto(LEGACY_URL);
    await expect(page.locator('body')).toContainText('"rows": 1');
    await page.setViewportSize({width:390,height:844});
    await expect(page.locator('body')).toContainText('"email": true');
});
'''.replace('LEGACY_URL',json.dumps(legacy_url)))
            with patch.dict(os.environ,{'JAVA_HOME':str(jdk.parent),'GASTON_ENGINE_MODE':'legacy'}):
                for result in (
                    backend_runner.run(root,'backend',timeout=100,allow_docker=True),
                    managed_backend.run(root,'backend',startup_timeout=100,suite_timeout=20,allow_docker=True),
                    network_isolation.run_worker('web_browser',root,'admin',options={'visible':False,'docker_fixture_contract':contract},timeout=240,allow_docker=True),
                ):
                    self.assertEqual(result['status'],'pass',result)
                    self.assertTrue(result['network_enforced']);self.assertFalse(result['network_allowed'])
                    self.assertTrue(result['docker_allowed']);self.assertEqual(result['docker_cleanup'],'complete')
                    self.assertEqual(len(result['docker_images']),3)
                self.assertTrue(result['docker_hosted_compatibility_used'])
                self.assertEqual(result['docker_hosted_web_port'],web_port)
                self.assertEqual(result['docker_fixture_count'],2)
                self.assertEqual(result['docker_fixture_contract_source'],'invocation')
                self.assertEqual(result['docker_hosted_backend_port'],8080)
                self.assertFalse((front/dg.FIXTURE_DESCRIPTOR).exists())
                # No descriptor flag or fixed backend port: the existing
                # host-mode launcher's upstream comes from the ready URL.
                (front/'gaston-web-e2e.json').write_text('{"backend_project":"backend"}')
                original=launch.read_text()
                marker=repr(legacy_code)
                self.assertIn(marker,original)
                launch.write_text('import os\n'+original.replace(marker,
                    '('+marker+').replace("http://127.0.0.1:8080",os.environ["AGENTIC_TEST_API_BASE_URL"])',1))
                automatic={**contract,'hosted_compatibility':{'image':dg.RELAY_IMAGE,'web_port':'auto'}}
                result=network_isolation.run_worker('web_browser',root,'admin',options={
                    'visible':False,'docker_fixture_contract':automatic},timeout=240,allow_docker=True)
                self.assertEqual(result['status'],'pass',result)
                self.assertTrue(result['network_enforced']);self.assertFalse(result['network_allowed'])
                self.assertEqual(result['docker_cleanup'],'complete')
                self.assertEqual(result['docker_hosted_web_port'],web_port)
                from urllib.parse import urlsplit
                self.assertEqual(result['docker_hosted_backend_port'],
                                 urlsplit(result['browser']['backend_url']).port)
                self.assertTrue(result['docker_hosted_compatibility_used'])
            host.settimeout(.25)
            with self.assertRaises(socket.timeout):host.accept()
            host_web.settimeout(.25)
            with self.assertRaises(socket.timeout):host_web.accept()
            self.assertEqual((config/'default.conf').read_text(),'legacy hosted nginx configuration')
            self.assertEqual((config/'settings.json').read_text(),'{"legacy":true}')

JAVA_POM='''<project xmlns="http://maven.apache.org/POM/4.0.0">
<modelVersion>4.0.0</modelVersion><groupId>fixture</groupId><artifactId>docker-check</artifactId><version>1</version>
<properties><maven.compiler.release>17</maven.compiler.release><project.build.sourceEncoding>UTF-8</project.build.sourceEncoding></properties>
<dependencies>
<dependency><groupId>org.testcontainers</groupId><artifactId>postgresql</artifactId><version>1.21.4</version><scope>test</scope></dependency>
<dependency><groupId>org.postgresql</groupId><artifactId>postgresql</artifactId><version>42.7.7</version><scope>test</scope></dependency>
<dependency><groupId>com.mysql</groupId><artifactId>mysql-connector-j</artifactId><version>8.4.0</version><scope>test</scope></dependency>
<dependency><groupId>org.slf4j</groupId><artifactId>slf4j-simple</artifactId><version>1.7.36</version><scope>test</scope></dependency>
<dependency><groupId>org.junit.jupiter</groupId><artifactId>junit-jupiter</artifactId><version>5.11.4</version><scope>test</scope></dependency>
</dependencies>
<build><plugins><plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-resources-plugin</artifactId><version>3.3.1</version></plugin>
<plugin><groupId>org.apache.maven.plugins</groupId><artifactId>maven-compiler-plugin</artifactId><version>3.13.0</version></plugin>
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

JAVA_MYSQL_TEST=r'''
import org.junit.jupiter.api.Test;
import org.testcontainers.containers.GenericContainer;
import org.testcontainers.containers.wait.strategy.Wait;
import org.testcontainers.utility.DockerImageName;
import java.sql.*;
import java.time.Duration;
import static org.junit.jupiter.api.Assertions.*;
public class RealMySQLTest {
  @Test void mysqlJdbc() throws Exception {
    try (GenericContainer<?> mysql=new GenericContainer<>(DockerImageName.parse("mysql:8.4"))
            .withEnv("MYSQL_ROOT_PASSWORD","root-fixture-only")
            .withEnv("MYSQL_DATABASE","fixture")
            .withEnv("MYSQL_USER","fixture")
            .withEnv("MYSQL_PASSWORD","fixture-only")
            .withExposedPorts(3306)
            .waitingFor(Wait.forListeningPort().withStartupTimeout(Duration.ofSeconds(120)))) {
      mysql.start();
      String url="jdbc:mysql://"+mysql.getHost()+":"+mysql.getMappedPort(3306)+
        "/fixture?connectTimeout=3000&socketTimeout=5000&allowPublicKeyRetrieval=true&useSSL=false";
      Connection conn=null;
      long until=System.nanoTime()+Duration.ofSeconds(30).toNanos();
      while (conn==null) {
        try { conn=DriverManager.getConnection(url,"fixture","fixture-only"); }
        catch(SQLException e) { if(System.nanoTime()>=until) throw e; Thread.sleep(500); }
      }
      try (Connection c=conn; Statement s=c.createStatement()) {
        s.execute("create table events(id integer primary key)");
        s.execute("insert into events values (42)");
        try(ResultSet rs=s.executeQuery("select id from events")) {
          assertTrue(rs.next());assertEquals(42,rs.getInt(1));assertFalse(rs.next());
        }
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
    (source/'RealMySQLTest.java').write_text(JAVA_MYSQL_TEST,encoding='utf-8')
    (source/'CacheWarmupTest.java').write_text('import org.junit.jupiter.api.Test; public class CacheWarmupTest { @Test void warm() {} }',encoding='utf-8')
    cache=root/'.agentic/local/backend-dependencies/maven-repository';cache.mkdir(parents=True,exist_ok=True)
    command=['mvn','-B','-ntp','-Dmaven.repo.local='+str(cache),
             '-Dmaven.wagon.http.retryHandler.count=2','-Dtest=CacheWarmupTest','test']
    # A restored complete cache needs no network. Never claim readiness
    # without executing the warmup against that exact offline repository.
    offline=command+['-o']
    try:
        subprocess.run(offline,cwd=project,check=True,timeout=45)
        return
    except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
        print('Java fixture cache incomplete; bounded online preparation required',flush=True)
    for attempt in range(2):
        try:
            subprocess.run(command+['-U'],cwd=project,check=True,timeout=150)
            break
        except (subprocess.CalledProcessError,subprocess.TimeoutExpired):
            if attempt==1:
                raise
            print('Java fixture dependency fetch failed; one retry in 20 seconds',flush=True)
            time.sleep(20)
    subprocess.run(offline,cwd=project,check=True,timeout=45)


class UnixProxyTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform=='linux','Linux Unix-domain socket proxy')
    def test_private_docker_socket_proxies_only_to_scoped_gateway(self):
        import threading
        with tempfile.TemporaryDirectory() as tmp, socket.socket() as upstream:
            upstream.bind(('127.0.0.1',0));upstream.listen()
            path=Path(tmp)/'docker.sock'
            stop=threading.Event()
            with patch.object(dg,'HOST','127.0.0.1'), \
                 patch.object(dg,'API_PORT',upstream.getsockname()[1]):
                thread=threading.Thread(target=dg.unix_proxy,args=(path,),
                                        kwargs={'stop_event':stop},daemon=True)
                thread.start()
                try:
                    deadline=time.monotonic()+5
                    while time.monotonic()<deadline and not path.is_socket():
                        self.assertTrue(thread.is_alive(),'proxy exited before binding')
                        time.sleep(.02)
                    self.assertTrue(path.is_socket(),'private Docker socket proxy did not bind')
                    # Check permissions as soon as bind exposes the pathname.
                    self.assertEqual(path.stat().st_mode & 0o777,0o600)
                    upstream.settimeout(5)
                    with socket.socket(socket.AF_UNIX) as client:
                        client.settimeout(5)
                        # bind creates the pathname before listen completes.
                        # Require a real connection, not merely a socket file.
                        while True:
                            try:
                                client.connect(str(path))
                                break
                            except ConnectionRefusedError:
                                self.assertTrue(thread.is_alive(),'proxy exited before listening')
                                if time.monotonic()>=deadline:raise
                                time.sleep(.02)
                        client.sendall(b'ping')
                        remote,_=upstream.accept()
                        with remote:
                            remote.settimeout(5)
                            self.assertEqual(remote.recv(4),b'ping')
                            remote.sendall(b'pong')
                            self.assertEqual(client.recv(4),b'pong')
                finally:
                    stop.set();thread.join(2)
                self.assertFalse(thread.is_alive())
                self.assertFalse(path.exists())


class PrepareJavaRetryTests(unittest.TestCase):
    def test_prepare_java_uses_restored_cache_without_network(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(subprocess,'run') as run:
            (Path(tmp)/'.agentic/local/backend-dependencies/maven-repository').mkdir(parents=True)
            prepare_java(tmp)
        run.assert_called_once()
        self.assertIn('-o',run.call_args.args[0])
        self.assertNotIn('-U',run.call_args.args[0])

    def test_prepare_java_retries_transient_maven_repository_failure(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(subprocess,'run',side_effect=[
                 subprocess.CalledProcessError(1,['mvn']),
                 subprocess.CalledProcessError(1,['mvn']),None,None]) as run, \
             patch('time.sleep') as sleep:
            prepare_java(tmp)
        self.assertEqual(run.call_count,4)
        self.assertIn('-o',run.call_args_list[0].args[0])
        self.assertIn('-o',run.call_args_list[-1].args[0])
        self.assertTrue(all('-U' in c.args[0] and '-o' not in c.args[0]
                            for c in run.call_args_list[1:-1]))
        import xml.etree.ElementTree as ET
        ns={'m':'http://maven.apache.org/POM/4.0.0'}
        plugins={x.findtext('m:artifactId',namespaces=ns):x.findtext('m:version',namespaces=ns)
                 for x in ET.fromstring(JAVA_POM).findall('m:build/m:plugins/m:plugin',ns)}
        self.assertEqual(plugins['maven-resources-plugin'],'3.3.1')
        self.assertTrue(all('-Dmaven.wagon.http.retryHandler.count=2' in c.args[0]
                            for c in run.call_args_list))
        self.assertEqual([c.args[0] for c in sleep.call_args_list],[20])

    def test_prepare_java_stops_after_two_online_timeouts(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(subprocess,'run',side_effect=subprocess.TimeoutExpired(['mvn'],150)) as run, \
             patch('time.sleep') as sleep:
            with self.assertRaises(subprocess.TimeoutExpired):
                prepare_java(tmp)
        self.assertEqual(run.call_count,3)
        sleep.assert_called_once_with(20)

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

    def test_real_mysql_jdbc_offline(self):
        root=Path(os.environ['GASTON_JAVA_DOCKER_FIXTURE']).resolve()
        with patch.dict(os.environ,{'GASTON_ENGINE_MODE':'legacy'}):
            result=backend_runner.run(root,'backend',test_filter='RealMySQLTest',timeout=210,allow_docker=True)
        self.assertEqual(result['status'],'pass',result)
        self.assertIn('Tests run: 1, Failures: 0, Errors: 0',result['evidence']['stdout_tail'])
        self.assertTrue(result['network_enforced']);self.assertFalse(result['network_allowed'])
        self.assertEqual(result['docker_cleanup'],'complete')
        self.assertEqual(len(result['docker_images']),1)

if __name__=='__main__':
    if len(sys.argv)==3 and sys.argv[1]=='--prepare-java':prepare_java(sys.argv[2])
    else:unittest.main()
