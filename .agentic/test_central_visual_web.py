"""Contract and opt-in live Chromium/Vite fixture verification."""
import json
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch
import visual_web

class VisualWebTests(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory();self.addCleanup(td.cleanup)
        self.root=Path(td.name).resolve();self.app=self.root/'admin';self.app.mkdir()
        (self.app/'package.json').write_text('{"name":"visual-fixture","dependencies":{"vite":"6","react":"1"}}')
    def test_no_dependencies_is_blocked_not_faked(self):
        result=visual_web.run(self.root,'admin')
        self.assertEqual(result['status'],'blocked')
        self.assertIn('Vite',result['reason'])
    def test_plain_html_is_discovered_and_uses_static_contract(self):
        import workspace_checks
        site=self.root/'plain';site.mkdir()
        (site/'index.html').write_text('<h1>Static fixture</h1>',encoding='utf8')
        package=site/'node_modules/@playwright/test';package.mkdir(parents=True)
        (package/'package.json').write_text('{}',encoding='utf8')
        self.assertIn('plain',workspace_checks.web_projects(self.root))
        with patch.object(visual_web.shutil,'which',return_value='node'):
            contract=visual_web._contract(self.root,'plain',['/'],[390],900,False)
        self.assertIsNone(contract[2])
        self.assertEqual(contract[3],package)

    def test_static_server_serves_public_asset_not_private_state(self):
        import http.client
        import subprocess
        import time
        site=self.root/'plain';site.mkdir()
        (site/'index.html').write_text('<h1>Static fixture</h1>',encoding='utf8')
        (site/'style.css').write_text('h1 { color: navy; }',encoding='utf8')
        (site/'.gaston').mkdir()
        (site/'.gaston/secret.txt').write_text('private',encoding='utf8')
        ready=self.root/'static-port'
        with (self.root/'static.log').open('w+b') as log:
            process=subprocess.Popen([sys.executable,'-I','-c',visual_web.STATIC_SERVER,str(site),str(ready)],
                                     stdout=log,stderr=subprocess.STDOUT)
            try:
                port=visual_web._static_ready_port(process,ready,time.monotonic()+30)
                for path,status,expected in (('/',200,b'Static fixture'),
                    ('/style.css',200,b'color: navy'),('/.gaston/secret.txt',404,b''),
                    ('/%2e%2e/admin/package.json',404,b''),('/missing/',404,b'')):
                    client=http.client.HTTPConnection('127.0.0.1',port,timeout=10)
                    try:
                        client.request('GET',path)
                        response=client.getresponse()
                        self.assertEqual(response.status,status,path)
                        body=response.read()
                        if expected:self.assertIn(expected,body)
                        self.assertNotIn(b'private',body)
                    finally:client.close()
            finally:
                process.terminate()
                try:process.wait(timeout=5)
                except subprocess.TimeoutExpired:process.kill();process.wait(timeout=5)

    @unittest.skipUnless(os.environ.get('GASTON_LIVE_WEB_MODULES'),'opt-in actual browser integration')
    def test_real_static_site_responsive_screenshots(self):
        modules=Path(os.environ['GASTON_LIVE_WEB_MODULES']).resolve()
        site=self.root/'plain';site.mkdir()
        (site/'node_modules').symlink_to(modules,target_is_directory=True)
        (site/'index.html').write_text('<!doctype html><html><body><h1>Actual static site</h1></body></html>')
        result=visual_web.run(self.root,'plain',widths=[390,1440])
        self.assertEqual(result['status'],'pass',result)
        self.assertEqual(result['frontend_kind'],'static')
        self.assertTrue(result['visual_only'])
        self.assertEqual(result['process_cleanup'],'complete')
        self.assertEqual({row['width'] for row in result['screenshots']},{390,1440})

    def test_associated_backend_uses_explicit_shared_native_lifecycle(self):
        contract=(self.app,'node',None,self.app/'node_modules/@playwright/test','backend',None,None)
        def managed(root,backend,*,browser_check):
            self.assertEqual(backend,'backend')
            self.assertTrue(callable(browser_check))
            return {'status':'pass','managed_application':True}
        with patch.object(visual_web,'_contract',return_value=contract):
            blocked=visual_web.run(self.root,'admin')
            self.assertEqual(blocked['reason_code'],'NETWORK_APPROVAL_REQUIRED')
            result=visual_web.run(self.root,'admin',managed_run=managed)
        self.assertEqual(result['status'],'pass',result)
        self.assertTrue(result['visual_only'])
        self.assertEqual(result['backend_project'],'backend')

    def test_external_navigation_rejected(self):
        result=visual_web.run(self.root,'admin',routes=['//example.com'])
        self.assertEqual(result['status'],'blocked')
        self.assertIn('local application routes',result['reason'])
    @unittest.skipUnless(os.environ.get('GASTON_LIVE_WEB_MODULES'),'opt-in actual browser integration')
    def test_real_app_and_responsive_screenshots(self):
        modules=Path(os.environ['GASTON_LIVE_WEB_MODULES']).resolve()
        (self.app/'node_modules').symlink_to(modules,target_is_directory=True)
        (self.app/'index.html').write_text('<!doctype html><html><head><title>Actual Vite fixture</title></head><body><h1>Real app</h1><script type="module" src="/src.js"></script></body></html>')
        (self.app/'src.js').write_text('document.querySelector("h1").textContent="Real Vite application";')
        result=visual_web.run(self.root,'admin')
        self.assertEqual(result['status'],'pass',result)
        self.assertTrue(result['visual_only'])
        self.assertEqual(result['process_cleanup'],'complete')
        self.assertEqual({row['width'] for row in result['screenshots']},{1440,820,390})
        for row in result['screenshots']:
            data=(self.root/row['path']).read_bytes()
            self.assertEqual(data[:8],b'\x89PNG\r\n\x1a\n')
            self.assertEqual(struct.unpack('>II',data[16:24]),(row['width'],900))
        import urllib.request
        with self.assertRaises(OSError):urllib.request.urlopen(result['frontend_url'],timeout=2)

    @unittest.skipUnless(sys.platform=='linux' and os.environ.get('GASTON_LIVE_WEB_MODULES'),'opt-in actual native Chromium integration')
    def test_real_native_browser_headless_and_headed_without_docker(self):
        import socket,shlex
        import web_acceptance
        modules=Path(os.environ['GASTON_LIVE_WEB_MODULES']).resolve()
        (self.app/'node_modules').symlink_to(modules,target_is_directory=True)
        (self.app/'e2e').mkdir()
        (self.app/'index.html').write_text('<h1>Native browser fixture</h1>')
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        url=f'http://127.0.0.1:{port}'
        command=shlex.join([sys.executable,'-m','http.server',str(port),'--bind','127.0.0.1'])
        (self.app/'playwright.config.ts').write_text('export default '+json.dumps({
            'testDir':'./e2e','workers':1,'webServer':{'command':command,'url':url,'reuseExistingServer':False}
        })+';')
        (self.app/'e2e/native.spec.ts').write_text(
            "import {test,expect} from '@playwright/test';\n"
            "test('actual native Chromium', async ({page}) => {\n"
            "  await page.goto("+json.dumps(url)+");\n"
            "  await expect(page.getByRole('heading',{name:'Native browser fixture'})).toBeVisible();\n"
            "});\n")
        for visible in (False,True):
            with self.subTest(visible=visible):
                result=web_acceptance.run_browser(self.root,'admin',execute=web_acceptance.execute_owned,
                    native_host=True,visible=visible,timeout_seconds=60)
                self.assertEqual(result['status'],'pass',result)
                self.assertEqual(result['lifecycle'],'playwright_webServer')
                self.assertEqual(result['visible'],visible)
                import urllib.request
                with self.assertRaises(OSError):urllib.request.urlopen(url,timeout=2)

    @unittest.skipUnless(sys.platform=='linux' and os.environ.get('GASTON_LIVE_WEB_MODULES'),'opt-in actual visible isolated browser integration')
    def test_real_headed_browser_uses_private_display_and_pixel_viewer(self):
        import network_isolation,shlex
        modules=Path(os.environ['GASTON_LIVE_WEB_MODULES']).resolve()
        (self.app/'node_modules').symlink_to(modules,target_is_directory=True)
        (self.app/'e2e').mkdir()
        (self.app/'index.html').write_text('<h1>Visible isolated fixture</h1>')
        command=shlex.join([sys.executable,'-m','http.server','4173','--bind','127.0.0.1'])
        (self.app/'playwright.config.ts').write_text('export default '+json.dumps({
            'testDir':'./e2e','workers':1,'webServer':{'command':command,'url':'http://127.0.0.1:4173','reuseExistingServer':False}
        })+';')
        (self.app/'e2e/visible.spec.ts').write_text("""
import {test,expect} from '@playwright/test';
test('actual headed Chromium', async ({page}) => {
    expect(process.env.DISPLAY).toMatch(/^:[0-9]+$/);
    await page.goto('http://127.0.0.1:4173');
    await expect(page.getByRole('heading',{name:'Visible isolated fixture'})).toBeVisible();
});
""")
        result=network_isolation.run_worker('web_browser',self.root,'admin',options={'visible':True,'timeout_seconds':60},timeout=120)
        self.assertEqual(result['status'],'pass',result)
        self.assertTrue(result['network_enforced'])
        self.assertTrue(result['visible'])
        self.assertEqual(result['visible_display']['mode'],'private_xvfb_raw_pixels')
        self.assertGreater(result['visible_display']['frames'],0)
        self.assertEqual(result['visible_display']['cleanup'],'complete')
