"""Managed Vite or static website inspection, distinct from formal E2E acceptance."""
from __future__ import annotations
import json
import os
from pathlib import Path
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit
from urllib.request import build_opener, ProxyHandler

from project_layout import project_state
from platform_compat import popen_kwargs, stop_owned
import web_acceptance as web
import workspace_checks

# Runs inside the page: notes what the browser animates, how evenly frames arrive and
# what shifts, without knowing the project's animation library.
MOTION_PROBE = r"""
(() => {
  const m = window.__gastonMotion = {moves:{}, frames:[], shift:0, ends:0, scripted:new Map()};
  const seen = new WeakSet(), raf = window.requestAnimationFrame.bind(window), skip = ['offset','easing','composite','computedOffset'];
  let last;
  try {new PerformanceObserver(list => {for (const e of list.getEntries()) if (!e.hadRecentInput) m.shift += e.value;})
    .observe({type:'layout-shift', buffered:true});} catch (_) {}
  new MutationObserver(list => {for (const {target} of list) m.scripted.set(target, (m.scripted.get(target)||0)+1);})
    .observe(document, {subtree:true, attributes:true, attributeFilter:['style']});
  const tick = now => {
    if (last) m.frames.push(now-last);
    last = now;
    for (const a of document.getAnimations()) {
      if (seen.has(a) || !a.effect?.getKeyframes) continue;
      seen.add(a);
      const time = a.effect.getTiming(), scroll = a.timeline && !(a.timeline instanceof DocumentTimeline);
      const names = a.effect.getKeyframes().flatMap(k => Object.keys(k)).filter(name => !skip.includes(name));
      for (const name of new Set(names.map(name => /color|^fill$|^stroke$/i.test(name) ? 'colour' : name))) {
        const move = m.moves[name] ??= {count:0, longestMs:0, endless:0, scrollLinked:0};
        move.count++;
        if (scroll) move.scrollLinked++;
        else if (time.iterations === Infinity) move.endless++;
        else if (Number.isFinite(time.duration)) {
          move.longestMs = Math.max(move.longestMs, Math.round(time.duration));
          m.ends = Math.max(m.ends, now+(time.delay||0)+time.duration*time.iterations);
        }
      }
    }
    raf(tick);
  };
  raf(tick);
})();
"""

SCRIPT = r"""
const fs = require('fs');
const { pathToFileURL } = require('url');
const cfg = JSON.parse(process.argv[1]);
const { chromium } = require(cfg.module);
const scrollThrough = async (page, delay, at) => {
  const height = await page.evaluate(() => document.documentElement.scrollHeight-innerHeight);
  const steps = Math.min(80, Math.ceil(height/120));
  await page.mouse.move(Math.round(page.viewportSize().width/2), Math.round(page.viewportSize().height/2));
  for (let i = 1; i <= steps; i++) {
    await page.mouse.wheel(0, height/steps);
    await page.waitForTimeout(delay);
    if (at) await at(i, steps);
  }
  return Math.max(0, height);
};
const inspectMotion = async (page, context, route, width, prepareCapture) => {
  const index = cfg.routes.indexOf(route), layout = /^(width|height|top|left|right|bottom|margin|padding|fontSize|lineHeight|letterSpacing|grid|flex|inset)/;
  await page.setViewportSize({ width, height: cfg.height });
  await page.addInitScript(cfg.motionProbe);
  const open = async () => {
    await page.goto(new URL(route, cfg.base).href, { waitUntil: 'domcontentloaded', timeout: 30000 });
    await page.waitForTimeout(2200);
  };
  const ready = async () => {
    if (prepareCapture) await prepareCapture({page, context, route, width, height: cfg.height});
    if (cfg.readySelector) await page.locator(cfg.readySelector).first().waitFor({state:'visible',timeout:15000});
  };
  const read = () => page.evaluate(() => {
    const m = window.__gastonMotion, frames = m.frames.splice(0);
    const result = {moves:m.moves, scriptedElements:[...m.scripted.values()].filter(n => n > 4).length,
      frames:frames.length, lateFrames:frames.filter(ms => ms > 34).length, slowestFrameMs:Math.round(Math.max(0, ...frames)),
      layoutShift:Math.round(m.shift*1000)/1000, endsMs:Math.round(m.ends)};
    m.moves = {}; m.scripted.clear(); m.shift = 0; m.ends = 0;
    return result;
  });
  const measure = async reducedMotion => {
    await page.emulateMedia({reducedMotion});
    await open();
    const opening = await read();
    await ready();
    await read();
    const height = await scrollThrough(page, 24);
    await page.waitForTimeout(700);
    const {endsMs, ...scrolling} = await read();
    return {opening, scrolling, height};
  };
  const normal = await measure('no-preference');
  const hiddenText = await page.evaluate(() => {
    const found = [];
    for (const el of document.body.querySelectorAll('*')) {
      const text = [...el.childNodes].filter(n => n.nodeType === 3).map(n => n.data).join(' ').trim(), box = el.getBoundingClientRect();
      if (!text || box.height < 8 || box.width < 8 || getComputedStyle(el).visibility !== 'visible' || el.closest('[inert],[aria-hidden="true"]')) continue;
      let opacity = 1, off = false;
      for (let node = el; node && node !== document.documentElement; node = node.parentElement) {
        const style = getComputedStyle(node);
        opacity *= Number(style.opacity);
        off ||= style.pointerEvents === 'none';
      }
      if (opacity < .05 && !off) found.push(text.replace(/\s+/g, ' ').slice(0, 60));
    }
    return {count:found.length, examples:found.slice(0, 4)};
  });
  const calm = await measure('reduce');
  await page.emulateMedia({reducedMotion: 'no-preference'});
  const files = [], shots = [], session = await context.newCDPSession(page);
  session.on('Page.screencastFrame', event => {
    shots.push([event.metadata.timestamp, event.data]);
    session.send('Page.screencastFrameAck', {sessionId: event.sessionId}).catch(() => {});
  });
  await session.send('Page.startScreencast', {format: 'jpeg', quality: 70, maxWidth: 1280, maxHeight: 1280});
  await page.goto('about:blank');
  shots.length = 0;
  await open();
  await session.send('Page.stopScreencast');
  await session.detach();
  const save = (name, data) => {fs.writeFileSync(cfg.output + '/' + name, data); files.push(name);};
  for (const at of shots.length ? [0, 300, 700, 1200, 2000] : []) {
    const frame = shots.filter(shot => shot[0] <= shots[0][0]+at/1000+.001).pop();
    save('motion-' + index + '-open-' + String(at).padStart(4, '0') + 'ms.jpg', Buffer.from(frame[1], 'base64'));
  }
  await ready();
  if (normal.height > 0) await scrollThrough(page, 24, async (i, steps) => {
    const part = [1, 2, 3, 4, 5].find(n => i === Math.round(steps*n/6));
    if (part) save('motion-' + index + '-scroll-' + part + '.jpg', await page.screenshot({type: 'jpeg', quality: 70}));
  });
  const all = [normal.opening.moves, normal.scrolling.moves];
  return {route, width, status:'completed', opening:normal.opening, scrolling:normal.scrolling, hiddenTextAfterScroll:hiddenText,
    animatesLayout:[...new Set(all.flatMap(Object.keys))].filter(name => layout.test(name)),
    movesByItself:all.flatMap(Object.entries).filter(([, move]) => move.endless).map(([name]) => name),
    withReducedMotion:{moves:[...new Set([calm.opening.moves, calm.scrolling.moves].flatMap(Object.keys))].filter(name => !['colour','opacity','boxShadow','visibility','content'].includes(name)),
      scriptedElements:calm.opening.scriptedElements+calm.scrolling.scriptedElements},
    files};
};
(async () => {
  let browser;
  const results = [], errors = [], failed = [], motion = [];
  try {
    browser = await chromium.launch({ headless: !cfg.visible });
    const context = await browser.newContext({ serviceWorkers: 'block', storageState: cfg.storageState });
    const origins = new Set([cfg.base, ...(cfg.api ? [cfg.api] : []), ...(cfg.origins || [])].map(address => new URL(address).origin));
    await context.route('**/*', route => {
      const u = new URL(route.request().url());
      return origins.has(u.origin) || ['data:', 'blob:'].includes(u.protocol) ? route.continue() : route.abort('blockedbyclient');
    });
    const page = await context.newPage();
    page.on('pageerror', err => {const text=String(err).slice(0, 500); if (!errors.includes(text)) errors.push(text);});
    page.on('requestfailed', req => failed.push({ url: req.url().split('?')[0], reason: req.failure()?.errorText }));
    let prepareCapture;
    if (cfg.setup) {
      const { setup, prepareCapture: prepare } = await import(pathToFileURL(cfg.setup).href);
      if (typeof prepare === 'function') prepareCapture = prepare;
      if (typeof setup !== 'function') throw new Error('visual_setup must export async setup');
      await setup({ page, context, baseURL: cfg.base, apiBaseURL: cfg.api });
    }
    for (const route of cfg.routes) {
      for (const width of cfg.widths) {
        await page.setViewportSize({ width, height: cfg.height });
        const target = new URL(route, cfg.base);
        const response = await page.goto(target.href, { waitUntil: 'domcontentloaded', timeout: 30000 });
        if (!response || !response.ok() || new URL(page.url()).origin !== new URL(cfg.base).origin) {
          throw new Error('Application navigation failed: ' + route + ' / HTTP ' + (response?.status() ?? 'none'));
        }
        await page.locator('body').waitFor({ state: 'visible', timeout: 10000 });
        if (prepareCapture) await prepareCapture({page, context, route, width, height: cfg.height});
        if (cfg.readySelector) await page.locator(cfg.readySelector).first().waitFor({state:'visible',timeout:15000});
        await page.evaluate(() => document.fonts.ready);
        const diagnostics = await page.evaluate(() => {
          const root = document.documentElement;
          const controls = [...document.querySelectorAll('button, a[href], input, select, textarea, [role=button], [role=tab], [role=checkbox], [role=switch]')].filter(el => {
            const r=el.getBoundingClientRect(), style=getComputedStyle(el);
            return r.width > 0 && r.height > 0 && style.visibility === 'visible' && style.display !== 'none' && !el.closest('[inert],[aria-hidden="true"]');
          });
          // Hint only: intentional horizontal scrollers and dense controls may be valid.
          const small = controls.filter(el => {const r=el.getBoundingClientRect();return r.width<24 || r.height<24;});
          const outside = controls.filter(el => {const r=el.getBoundingClientRect();return r.right>root.clientWidth+1 || r.left< -1;});
          const describe = el => ({tag:el.tagName.toLowerCase(), role:el.getAttribute('role'), ...(() => {
            const r=el.getBoundingClientRect();return {x:Math.round(r.x),y:Math.round(r.y),width:Math.round(r.width),height:Math.round(r.height)};
          })()});
          // Facts that often make a page look basic. Each may be right in its place.
          const shown = el => {const r=el.getBoundingClientRect(), s=getComputedStyle(el);
            return r.width>1 && r.height>1 && s.visibility==='visible' && s.display!=='none' && Number(s.opacity)>0;};
          const all = [...document.body.querySelectorAll('*')].filter(shown);
          const signs = {};
          const note = (name, text) => {const s=signs[name]??={count:0,examples:[]};s.count++;
            text=String(text).replace(/\s+/g,' ').trim().slice(0,60);
            if (text && s.examples.length<4 && !s.examples.includes(text)) s.examples.push(text);};
          const typed = /[\u2190-\u21FF\u2300-\u23FF\u2500-\u25FF\u2600-\u27BF\u2900-\u297F\u2B00-\u2BFF]|\p{Extended_Pictographic}/u;
          const own = el => [...el.childNodes].filter(n=>n.nodeType===3).map(n=>n.data).join(' ').trim();
          const sizes = new Map();
          for (const el of all) {
            const text = own(el), style = getComputedStyle(el), size = parseFloat(style.fontSize);
            if (typed.test(text)) note('typedCharactersAsIcons', text);
            for (const part of ['::before','::after']) {
              const content = getComputedStyle(el, part).content;
              if (/^["']/.test(content) && typed.test(content)) note('typedCharactersAsIcons', content);
            }
            if (text) {
              sizes.set(size, (sizes.get(size)||0)+text.length);
              if (size < 12) note('textBelow12px', text);
              if (/^\s*(?:"?times|serif\b)/i.test(style.fontFamily)) note('browserDefaultFont', text);
              if (style.backgroundClip==='text' && style.backgroundImage.includes('gradient')) note('gradientText', text);
              if (el.scrollWidth>el.clientWidth+1 && /hidden|clip/.test(style.overflowX)) note('cutOffText', text);
            }
            const tag = el.tagName;
            if (tag==='SELECT' && style.appearance!=='none' && style.appearance!=='base-select') note('browserDefaultControls', 'select '+(el.name||el.id));
            if (tag==='BUTTON' && style.borderTopStyle==='outset') note('browserDefaultControls', 'button '+text);
            if (tag==='INPUT' && style.borderTopStyle==='inset' && !['checkbox','radio','range','color','file'].includes(el.type)) note('browserDefaultControls', 'input '+(el.name||el.type));
            if (tag==='IMG' && el.complete) {
              const box = el.getBoundingClientRect(), name = el.alt||el.currentSrc.split('/').pop();
              const vector = /\.svg(?:[?#]|$)|^data:image\/svg/.test(el.currentSrc);
              if (!el.naturalWidth) note('missingPictures', name);
              else if (!vector && Math.max(box.width/el.naturalWidth, box.height/el.naturalHeight) > 1.1
                       && ['cover','fill'].includes(style.objectFit)) note('enlargedPictures', name);
            }
          }
          const body = [...sizes].sort((a,b)=>b[1]-a[1])[0]?.[0], largest = Math.max(0,...sizes.keys());
          if (body && largest < body*1.5) note('flatTypeScale', 'largest '+largest+'px, body '+body+'px');
          return {basicLookSigns:signs,viewportWidth:root.clientWidth,documentWidth:root.scrollWidth,
            horizontalOverflow:Math.max(0,root.scrollWidth-root.clientWidth),
            visibleControlCount:controls.length,smallControlCount:small.length,
            outsideViewportCount:outside.length,smallControls:small.slice(0,20).map(describe),
            outsideControls:outside.slice(0,20).map(describe)};
        });
        let accessibility = {status:'not_available'};
        if (cfg.axe) {
          try {
            if (!await page.evaluate(() => Boolean(window.axe))) await page.addScriptTag({path:cfg.axe});
            accessibility = await page.evaluate(async () => {
              const result=await Promise.race([
                window.axe.run({runOnly:{type:'tag',values:['wcag2a','wcag2aa','wcag21a','wcag21aa']}}),
                new Promise((_,reject)=>setTimeout(()=>reject(new Error('axe timeout')),10000))
              ]);
              return {status:'completed',violations:result.violations.map(v=>({id:v.id,impact:v.impact,count:v.nodes.length})),
                incompleteCount:result.incomplete.length};
            });
          } catch (_) {accessibility={status:'failed'};}
        }
        if (cfg.fullPage) {
          // Content that appears on scroll would otherwise be missing from the picture.
          await scrollThrough(page, 40);
          await page.evaluate(() => scrollTo({top:0, behavior:'instant'}));
          await page.waitForTimeout(400);
        }
        const file = 'route-' + cfg.routes.indexOf(route) + '-' + width + '.png';
        await page.screenshot({ path: cfg.output + '/' + file, animations: 'disabled', fullPage: cfg.fullPage, timeout: 15000 });
        results.push({ route, width, height: cfg.height, file, finalPath: new URL(page.url()).pathname, status: response.status(), diagnostics, accessibility });
      }
    }
    // The look in motion: measured first, then filmed, because filming slows the page.
    const width = Math.max(...cfg.widths);
    for (const route of cfg.routes.slice(0, 2)) {
      try {
        motion.push(await inspectMotion(page, context, route, width, prepareCapture));
      } catch (err) {motion.push({route, width, status:'failed', reason:String(err).slice(0, 300)});}
    }
    await context.close();
  } catch (err) {
    errors.push(String(err).slice(0, 1000));
  } finally {
    if (browser) await browser.close();
    fs.writeFileSync(cfg.output + '/report.json', JSON.stringify({ results, errors, failed, motion }, null, 2));
  }
  process.exitCode = errors.length || results.length !== cfg.routes.length * cfg.widths.length ? 1 : 0;
})().catch(e => { console.error(String(e)); process.exitCode = 1; });
"""


# Serve only public static assets on loopback. No directory listings or
# private files; this does not execute project scripts or install dependencies.
STATIC_SERVER = r"""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, unquote
import mimetypes, shutil, socketserver, sys

root = Path(sys.argv[1]).resolve()
allowed = {'.html','.htm','.css','.js','.mjs','.svg','.png','.jpg','.jpeg',
           '.webp','.avif','.gif','.ico','.woff','.woff2','.ttf','.otf',
           '.mp3','.wav','.ogg','.mp4','.webm'}
private = {'node_modules','venv','target','build','dist','credentials','secrets','tests','e2e','playwright'}
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def asset(self):
        try:
            raw = unquote(urlsplit(self.path).path, errors='strict')
            parts = raw.lstrip('/').split('/')
            if parts[-1] == '': parts[-1] = 'index.html'
            if any(not p or p.startswith('.') or p.lower() in private
                   or '\\' in p or ':' in p or '\x00' in p for p in parts):
                return None
            path = root.joinpath(*parts)
            if (path.suffix.lower() not in allowed and path.name not in ('robots.txt','sitemap.xml')) or not path.resolve().is_relative_to(root):
                return None
            for item in (path, *path.parents):
                if item == root: break
                if item.is_symlink() or getattr(item,'is_junction',lambda:False)():return None
            if not path.is_file() or path.stat().st_nlink != 1:return None
            return path
        except (OSError, ValueError, UnicodeError):
            return None
    def send_asset(self, body):
        path = self.asset()
        if path is None:
            self.send_error(404);return
        try:
            with path.open('rb') as source:
                self.send_response(200)
                self.send_header('Content-Type',mimetypes.guess_type(path.name)[0] or 'application/octet-stream')
                self.send_header('Content-Length',str(path.stat().st_size))
                self.send_header('X-Content-Type-Options','nosniff')
                self.end_headers()
                if body:shutil.copyfileobj(source,self.wfile)
        except OSError:
            self.close_connection=True
    def do_GET(self):self.send_asset(True)
    def do_HEAD(self):self.send_asset(False)

class LocalServer(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer.server_bind performs reverse DNS even on loopback.
        # This listener has a fixed address and needs no resolver at all.
        socketserver.TCPServer.server_bind(self)
        self.server_name = 'localhost'
        self.server_port = self.server_address[1]

with LocalServer(('127.0.0.1', 0), Handler) as server:
    # Publish the actual port only after binding and listening. Avoid the
    # race between reserving a port in a parent and binding in a child.
    ready = Path(sys.argv[2])
    temp = ready.with_suffix('.tmp')
    temp.write_text(str(server.server_port), encoding='ascii')
    temp.replace(ready)
    server.serve_forever()
"""


def _static_ready_port(process, ready, deadline):
    while process.poll() is None and time.monotonic() < deadline:
        try:
            port = int(ready.read_text(encoding='ascii'))
            if 1 <= port <= 65535 and process.poll() is None:
                return port
        except (FileNotFoundError, ValueError):
            pass
        time.sleep(.05)
    raise RuntimeError('Owned static server did not report its listening port')


# Starts the servers the way the project's own browser tests do, so that an API
# and its data are there. Always new servers: one that is already running can
# belong to work with real data.
TEST_CONFIG=r'''
import given from %(config)s;
import { dirname, isAbsolute, resolve } from 'node:path';
const base: any = (given as any)?.default ?? given, home = dirname(%(config)s), at = (p: any) => typeof p !== 'string' || isAbsolute(p) ? p : resolve(home, p);
const servers = [base.webServer ?? []].flat();
const files = (value: any) => Array.isArray(value) ? value.map(at) : value === undefined ? undefined : at(value);
const use = { ...base.use, ...(base.projects?.find((p: any) => /chrom/i.test(p.name ?? '')) ?? base.projects?.[0])?.use };
const address = (s: any) => s.url ?? (s.port ? `http://127.0.0.1:${s.port}` : undefined);
const { globalSetup, globalTeardown } = base;
export default {
  testDir: %(output)s, testMatch: /explore\.spec\.ts$/, outputDir: %(output)s + '/tests', timeout: %(timeout)d, workers: 1, retries: 0, reporter: 'line',
  globalSetup: files(globalSetup), globalTeardown: files(globalTeardown),
  webServer: servers.map((s: any) => ({ ...s, cwd: at(s.cwd ?? '.'), reuseExistingServer: false })),
  use: { ...use, trace: 'off', video: 'off', screenshot: 'off' },
  metadata: { base: use.baseURL ?? servers.map(address).filter(Boolean).at(-1), origins: servers.map(address).filter(Boolean), signedIn: typeof use.storageState === 'string' ? at(use.storageState) : use.storageState },
};
'''
TEST_SPEC=r'''
import { spawnSync } from 'node:child_process';
import { existsSync, readFileSync } from 'node:fs';
const { test } = require(%(module)s);
test('uses the application', async ({}, info: any) => {
  const { base, origins, signedIn } = info.config.metadata, cfg = JSON.parse(readFileSync(%(output)s + '/cfg.json', 'utf8'));
  if (!base) throw new Error('The Playwright configuration names no baseURL or webServer address');
  const known = typeof signedIn !== 'string' || existsSync(signedIn) ? signedIn : undefined;
  const done = spawnSync(process.execPath, [%(output)s + '/browser.cjs', JSON.stringify({ ...cfg, base, origins, storageState: known })], { stdio: 'inherit' });
  if (done.status) throw new Error('The browser run ended with ' + done.status);
});
'''


def test_setup(root,project):
    """(folder, config, runner) of the browser tests that start this application, or None."""
    root=Path(root).resolve();suites=workspace_checks.web_layout(root)[1]
    for rel in [project,*sorted(r for r,owner in suites.items() if owner==project)]:
        folder=(root/rel).resolve()
        if not folder.is_relative_to(root):continue
        configs=[folder/n for n in workspace_checks.CONFIGS if (folder/n).is_file() and not (folder/n).is_symlink()]
        runner=workspace_checks.installed_package(root,folder,'@playwright/test/cli.js')
        if len(configs)==1 and runner and re.search(r'\bwebServer\b',configs[0].read_text(encoding='utf-8',errors='replace')):return folder,configs[0],runner
    return None


def _vite_serves(folder):
    """Vite also comes with Vitest, in projects that another server delivers."""
    return (folder/'index.html').is_file() or any(
        re.search(r'\broot\s*[:,]',path.read_text(encoding='utf-8',errors='replace')) for path in folder.glob('vite.config.*') if path.is_file())


def _several_servers(setup):
    return bool(setup) and bool(re.search(r'\bwebServer\b["\']?\s*:\s*\[',setup[1].read_text(encoding='utf-8',errors='replace')))


def _run_with_tests(setup,node,output,script,cfg,env,timeout):
    folder,config,runner=setup;q=lambda value:json.dumps(Path(value).as_posix())
    values={'config':q(config),'output':q(output),'module':q(runner.parent),'timeout':timeout*1000}
    (output/'browser.cjs').write_text(script.replace('JSON.parse(process.argv[1])','JSON.parse(process.argv[2])'),encoding='utf-8')
    (output/'cfg.json').write_text(json.dumps(cfg),encoding='utf-8')
    (output/'explore.config.ts').write_text(TEST_CONFIG%values,encoding='utf-8')
    (output/'explore.spec.ts').write_text(TEST_SPEC%values,encoding='utf-8')
    return web.execute_owned([node,str(runner),'test','--config',str(output/'explore.config.ts')],cwd=folder,env=env,timeout=timeout+120,log_dir=output)


def _contract(root, project, routes, widths, height, visible):
    folder = web._project(root, project)
    if type(visible) is not bool:
        raise ValueError('visible must be boolean')
    if visible and os.name != 'nt' and __import__('platform').system() != 'Darwin' and not (os.environ.get('DISPLAY') or os.environ.get('WAYLAND_DISPLAY')):
        raise ValueError('No desktop display; use headless visual inspection')
    if not isinstance(routes, list) or not 1 <= len(routes) <= 8 or len(set(routes)) != len(routes):
        raise ValueError('Supply one to eight distinct local routes')
    for route in routes:
        if not isinstance(route, str) or not route.startswith('/') or route.startswith('//') or '\\' in route or urlsplit(route).netloc or any(ord(ch) < 32 for ch in route):
            raise ValueError('Only local application routes are supported')
    if not isinstance(widths, list) or not 1 <= len(widths) <= 8 or len(set(widths)) != len(widths) or any(type(x) is not int or not 300 <= x <= 2400 for x in widths):
        raise ValueError('Supply one to eight distinct widths from 300 to 2400')
    if type(height) is not int or not 400 <= height <= 1800:
        raise ValueError('height must be from 400 to 1800')
    node = shutil.which('node')
    vite = workspace_checks.installed_package(root, folder, 'vite/bin/vite.js')
    static=not (folder/'package.json').exists() and (folder/'index.html').is_file() and not (folder/'index.html').is_symlink()
    if not node or (not static and vite is None and not test_setup(root,project)):
        raise ValueError('Visual runner requires Node and existing local Vite, a standalone index.html, or a Playwright configuration with webServer; no automatic installation')
    if static:vite=None
    import playwright_tools
    manifest = (workspace_checks.installed_package(root, folder, '@playwright/test/package.json')
                or playwright_tools.package_manifest(root))
    if manifest is None:
        raise ValueError('Installed Playwright Test/Chromium is required; no automatic download')
    module = manifest.parent
    descriptor = folder/'gaston-web-e2e.json'
    cfg = json.loads(descriptor.read_text(encoding='utf-8')) if descriptor.is_file() else {}
    if descriptor.is_symlink() or not isinstance(cfg, dict):
        raise ValueError('Invalid visual application descriptor')
    backend = web._backend_for(root, folder)
    setup = None
    if cfg.get('visual_setup') is not None:
        raw=cfg['visual_setup']
        if not isinstance(raw,str) or Path(raw).is_absolute() or '..' in Path(raw).parts:
            raise ValueError('visual_setup must be a project-relative test module')
        source=folder/raw
        setup=source.resolve()
        if not setup.is_relative_to(folder) or source.is_symlink() or setup.suffix not in ('.mjs','.js') or not setup.is_file() or not set(setup.relative_to(folder).parts)&{'e2e','tests','playwright'}:
            raise ValueError('visual_setup must be an existing project-owned test module')
    api_env=cfg.get('api_env')
    if api_env is not None and (not isinstance(api_env,str) or not re.fullmatch(r'VITE_[A-Z0-9_]+',api_env)):
        raise ValueError('api_env must name the explicit VITE_* public API URL variable')
    return folder,node,vite,module,backend,setup,api_env


def run(root,project,*,routes=None,widths=None,height=900,visible=False,full_page=False,explorer=None,with_tests=False):
    """Start the application and inspect its look, or run explorer's script on it instead."""
    root=Path(root).resolve()
    routes=['/'] if routes is None else routes
    widths=[1440,820,390] if widths is None else widths
    try:
        if type(full_page) is not bool:
            raise ValueError('full_page must be boolean')
        folder,node,vite,module,backend,setup,api_env=_contract(root,project,routes,widths,height,visible)
        descriptor=folder/'gaston-web-e2e.json'
        settings=json.loads(descriptor.read_text(encoding='utf-8')) if descriptor.is_file() else {}
        ready_selector=settings.get('visual_ready_selector')
        started=test_setup(root,project) if not backend else None
        if started and not (with_tests or _several_servers(started) or not _vite_serves(folder)):started=None
        if ready_selector is not None and (not isinstance(ready_selector,str) or not ready_selector.strip() or len(ready_selector)>500):
            raise ValueError('visual_ready_selector must be a nonempty Playwright selector')
        from ui_quality import axe_script
        axe=axe_script(root,folder)
        local=project_state(root)/'local/visual-inspections'
        local.mkdir(mode=0o700,parents=True,exist_ok=True)
        if local.is_symlink() or not local.resolve().is_relative_to(project_state(root).resolve()):
            raise ValueError('Unsafe inspection evidence directory')
        output=Path(tempfile.mkdtemp(prefix='web-',dir=local))
        from platform_compat import protect_private_path
        protect_private_path(output)
    except (OSError,ValueError,TypeError,AttributeError) as exc:
        return {'status':'blocked','project':project,'reason':str(exc)}

    def report_on(result,code):
        report=json.loads((output/'report.json').read_text(encoding='utf-8'))
        if explorer:
            result.update(status='pass',exploration=report)
            return result
        captures=report.get('results',[])
        complete=len(captures)==len(routes)*len(widths) and all(
            re.fullmatch(r'route-\d+-\d+\.png',x.get('file','')) and (output/x['file']).is_file() and (output/x['file']).stat().st_size>0 for x in captures)
        summaries=[]
        for capture in captures:
            if not re.fullmatch(r'route-\d+-\d+\.png',capture.get('file','')):
                continue
            summary={**capture,'path':(output/capture['file']).relative_to(root).as_posix()}
            # Full geometry is retained privately in report.json rather than
            # repeating up to forty DOM hints for every screenshot in model context.
            summary['diagnostics']={k:v for k,v in capture.get('diagnostics',{}).items()
                                    if k not in ('smallControls','outsideControls')}
            summaries.append(summary)
        motion=[{**row,'files':[(output/name).relative_to(root).as_posix() for name in row.get('files',[])
                                if re.fullmatch(r'motion-\d+-(?:open-\d{4}ms|scroll-\d)\.jpg',name) and (output/name).is_file()]}
                for row in report.get('motion',[])]
        result.update(motion=motion,status='pass' if code==0 and complete and not report.get('errors') else 'fail',
                      screenshots=summaries,diagnostic_report=(output/'report.json').relative_to(root).as_posix(),
                      page_error_count=len(report.get('errors',[])),request_failure_count=len(report.get('failed',[])),
                      note='Actual screenshots and diagnostic hints, not visual quality or formal E2E acceptance. Review artifacts, redirects, state and accessibility results independently. '
                           'basicLookSigns are measured facts: fix each one or say why it is right here. None found does not mean the page looks good. '
                           'motion is measured at the widest width on the first two routes, at rest and while scrolling: look at its frames, and explain late frames, layout shift, '
                           'animated layout, hidden text and what still moves with reduced motion. Slow frames can also come from this computer.')
        return result

    def inspect(api=None):
        env=web._environment()
        if visible:
            from playwright_tools import desktop_display_environment
            env.update(desktop_display_environment())
        port=None
        if vite is not None and not started:
            try:
                with socket.socket() as sock:
                    sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            except OSError as exc:
                return {'status':'blocked','project':project,'visual_only':True,'visible':visible,
                        'reason':'Local HTTP socket unavailable: '+str(exc)[:250]}
        base=f'http://127.0.0.1:{port}' if port is not None else None
        if base:env.update(PLAYWRIGHT_BASE_URL=base,GASTON_WEB_PORT=str(port))
        if api:
            env.update(GASTON_API_BASE_URL=api,AGENTIC_TEST_API_BASE_URL=api)
            if api_env:env[api_env]=api
        result={'status':'blocked','project':project,'visual_only':True,'frontend_url':base,
                'backend_url':api,'authenticated_fixture':bool(setup),'artifacts':output.relative_to(root).as_posix(),
                'visible':visible,'frontend_kind':'playwright_webServer' if started else 'static' if vite is None else 'vite'}
        frontend=browser=None
        settings_for_page={'module':str(module.resolve()),'api':api,'setup':str(setup) if setup else None,
             'routes':routes,'widths':widths,'height':height,'visible':visible,'output':str(output),
             'fullPage':full_page,'motionProbe':MOTION_PROBE,'readySelector':ready_selector,'axe':str(axe) if axe else None,
             # Without a backend of its own, a change could reach data that somebody still needs.
             'writes':bool(api) or settings.get('disposable_data') is True,
             **{k:v for k,v in (explorer or {}).items() if k!='script'}}
        script=explorer['script'] if explorer else SCRIPT;limit=explorer['seconds']+240 if explorer else 360
        try:
            with (output/'frontend.log').open('wb') as log:
                if started:
                    done=_run_with_tests(started,node,output,script,settings_for_page,env,limit);code=done.get('exit_code')
                    if not (output/'report.json').is_file():
                        said=re.sub(r'\x1b\[[\d;]*m','',(done.get('stdout') or '')+(done.get('stderr') or ''))
                        cause=next((line.strip() for line in said.splitlines() if re.search(r'(?i)error|timed out|already used',line)),done.get('reason') or '')
                        result['reason']='The servers of the Playwright configuration did not start: '+cause[:300]
                        return result
                    return report_on(result,code)
                ready_file=output/'static-port'
                command=([sys.executable,'-I','-c',STATIC_SERVER,str(folder),str(ready_file)] if vite is None
                         else [node,str(vite),'--host','127.0.0.1','--port',str(port),'--strictPort'])
                frontend=subprocess.Popen(command,cwd=folder,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,**popen_kwargs())
                opener=build_opener(ProxyHandler({}))
                deadline=time.monotonic()+60
                if vite is None:
                    port=_static_ready_port(frontend,ready_file,deadline)
                    base=f'http://127.0.0.1:{port}'
                    env.update(PLAYWRIGHT_BASE_URL=base,GASTON_WEB_PORT=str(port))
                    result['frontend_url']=base
                ready=False
                while frontend.poll() is None and time.monotonic()<deadline:
                    try:
                        with opener.open(base+('/' if vite is None else '/@vite/client'),timeout=2) as response:
                            expected='text/html' if vite is None else 'javascript'
                            ready=response.status==200 and expected in response.headers.get('Content-Type','')
                        if ready and frontend.poll() is None:break
                    except (OSError,ValueError):pass
                    time.sleep(.2)
                if not ready or frontend.poll() is not None:
                    result['reason']='Owned local application did not become ready; inspect private frontend.log'
                    said=(output/'frontend.log').read_text(encoding='utf-8',errors='replace')[:20000]
                    cause=next((line.strip() for line in re.sub(r'\x1b\[[\d;]*m','',said).splitlines() if re.search(r'(?i)\berror\b',line)),'')
                    if cause:result['reason']+=': '+cause[:300]
                    return result
                cfg={**settings_for_page,'base':base}
                with (output/'browser.log').open('wb') as blog:
                    browser=subprocess.Popen([node,'-e',script,json.dumps(cfg)],cwd=folder,env=env,stdin=subprocess.DEVNULL,stdout=blog,stderr=subprocess.STDOUT,**popen_kwargs())
                    code=browser.wait(timeout=limit)
                return report_on(result,code)
        except (OSError,ValueError,TypeError,RuntimeError,subprocess.TimeoutExpired) as exc:
            result.update(status='blocked',reason='Visual runner failed: '+type(exc).__name__+'; inspect private logs')
        finally:
            try:
                for proc in (browser,frontend):
                    if proc is not None:stop_owned(proc,isolated_group=True)
                result['process_cleanup']='complete'
            except (OSError,RuntimeError,subprocess.TimeoutExpired):
                result.update(status='blocked',process_cleanup='failed',reason='Owned process cleanup not confirmed')
        return result

    if backend:
        import managed_backend
        result=managed_backend.run(root,backend,browser_check=inspect)
        return {**result,'project':project,'visual_only':True,'backend_project':backend}
    return inspect()
