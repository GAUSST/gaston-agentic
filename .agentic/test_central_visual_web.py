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

    @unittest.skipUnless(os.environ.get('GASTON_LIVE_WEB_MODULES'),'opt-in actual browser integration')
    def test_real_layout_diagnostics_find_seeded_overflow_and_small_controls(self):
        modules=Path(os.environ['GASTON_LIVE_WEB_MODULES']).resolve()
        site=self.root/'plain';site.mkdir()
        (site/'node_modules').symlink_to(modules,target_is_directory=True)
        (site/'index.html').write_text('<!doctype html><meta charset="utf-8"><div style="width:700px">Wide fixture</div><button style="width:12px;height:12px;padding:0">x</button>',encoding='utf8')
        result=visual_web.run(self.root,'plain',widths=[390,1440],full_page=True)
        self.assertEqual(result['status'],'pass',result)
        narrow,wide=result['screenshots']
        self.assertGreater(narrow['diagnostics']['horizontalOverflow'],0)
        self.assertEqual(wide['diagnostics']['horizontalOverflow'],0)
        self.assertGreater(narrow['diagnostics']['smallControlCount'],0)
        self.assertEqual(narrow['diagnostics']['visibleControlCount'],1)
        self.assertEqual(narrow['accessibility']['status'],'not_available')

    @unittest.skipUnless(os.environ.get('GASTON_LIVE_WEB_MODULES'),'opt-in actual browser integration')
    def test_real_signs_of_a_basic_look_are_measured(self):
        modules=Path(os.environ['GASTON_LIVE_WEB_MODULES']).resolve()
        site=self.root/'plain';site.mkdir()
        (site/'node_modules').symlink_to(modules,target_is_directory=True)
        page='<!doctype html><meta charset="utf-8"><style>%s</style><body>%s</body>'
        (site/'index.html').write_text(page % ('li::before{content:"\\2713"}','<h1 style="font-size:18px">Requests</h1><p>Several open requests</p><ul><li>Done</li></ul>'
            '<button>Sort \u2191</button><select name="house"><option>All</option></select><small style="font-size:10px">tiny</small>'
            '<img src="/none.png" alt="Lobby" width="80" height="80">'),encoding='utf8')
        (site/'good.html').write_text(page % ('body{font-family:Arial;font-size:16px}h1{font-size:40px}select,button{appearance:none;border:1px solid #ccc;font:inherit}',
            '<h1>Requests</h1><p>Several open requests \u2013 5 \u00d7 2, 20 \u20ac</p><button><svg width="16" height="16"><circle cx="8" cy="8" r="7"/></svg> Sort</button>'
            '<select name="house"><option>All</option></select>'),encoding='utf8')
        result=visual_web.run(self.root,'plain',routes=['/','/good.html'],widths=[1440])
        self.assertEqual(len(result['screenshots']),2,result)
        basic,good=(row['diagnostics']['basicLookSigns'] for row in result['screenshots'])
        self.assertEqual(set(basic),{'typedCharactersAsIcons','browserDefaultControls','browserDefaultFont','textBelow12px','missingPictures','flatTypeScale'})
        self.assertEqual(basic['typedCharactersAsIcons']['count'],2)
        self.assertEqual(good,{})

    @unittest.skipUnless(os.environ.get('GASTON_LIVE_WEB_MODULES'),'opt-in actual browser integration')
    def test_real_motion_is_filmed_and_measured(self):
        modules=Path(os.environ['GASTON_LIVE_WEB_MODULES']).resolve()
        site=self.root/'plain';site.mkdir()
        (site/'node_modules').symlink_to(modules,target_is_directory=True)
        page='<!doctype html><meta charset="utf-8"><style>body{margin:0;font:16px Arial}section{height:900px}%s</style><body>%s</body>'
        (site/'index.html').write_text(page % (
            '@keyframes arrive{from{transform:translateY(40px)}}@keyframes grow{from{width:10px}}@keyframes turn{to{rotate:360deg}}'
            'h1{animation:arrive .8s}hr{width:200px;animation:grow .5s}i{display:block;width:20px;height:20px;animation:turn 2s linear infinite}.late{opacity:0}',
            '<h1>Moving fixture</h1><hr><i></i><section></section><p class="late">Never shown to anyone</p><section></section>'),encoding='utf8')
        (site/'calm.html').write_text(page % (
            '@media(prefers-reduced-motion:no-preference){@keyframes arrive{from{transform:translateY(40px)}}h1{animation:arrive .8s}}',
            '<h1>Calm fixture</h1><p>Short page</p>'),encoding='utf8')
        result=visual_web.run(self.root,'plain',routes=['/','/calm.html'],widths=[800],full_page=True)
        self.assertEqual(result['status'],'pass',result)
        busy,calm=result['motion']
        self.assertEqual((busy['status'],calm['status']),('completed','completed'),result['motion'])
        self.assertGreaterEqual(busy['opening']['moves']['transform']['longestMs'],800)
        self.assertEqual(busy['animatesLayout'],['width'])
        self.assertEqual(busy['movesByItself'],['rotate'])
        self.assertEqual(busy['hiddenTextAfterScroll'],{'count':1,'examples':['Never shown to anyone']})
        self.assertIn('transform',busy['withReducedMotion']['moves'])
        self.assertIn('transform',calm['opening']['moves'])
        self.assertEqual(calm['withReducedMotion']['moves'],[])
        self.assertEqual(calm['animatesLayout'],[])
        self.assertEqual(len(busy['files']),10)
        self.assertEqual(len(calm['files']),5)
        for name in busy['files']+calm['files']:
            self.assertEqual((self.root/name).read_bytes()[:3],b'\xff\xd8\xff')

    @unittest.skipUnless(os.environ.get('GASTON_LIVE_WEB_MODULES'),'opt-in actual browser integration')
    def test_real_axe_diagnostics_find_unlabelled_button(self):
        modules=Path(os.environ['GASTON_LIVE_WEB_MODULES']).resolve()
        site=self.root/'plain';site.mkdir()
        (site/'node_modules').symlink_to(modules,target_is_directory=True)
        axe=self.root/'.gaston/local/ui-dependencies/node_modules/axe-core/axe.min.js'
        axe.parent.mkdir(parents=True)
        shutil.copyfile(modules/'axe-core/axe.min.js',axe)
        (site/'index.html').write_text('<!doctype html><html lang="en"><head><title>Fixture</title></head><body><button style="width:40px;height:40px"></button></body></html>',encoding='utf8')
        result=visual_web.run(self.root,'plain',widths=[390])
        self.assertEqual(result['status'],'pass',result)
        scan=result['screenshots'][0]['accessibility']
        self.assertEqual(scan['status'],'completed',scan)
        self.assertIn('button-name',{v['id'] for v in scan['violations']})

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
