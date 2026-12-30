"""Using the application like a person finds planted mistakes, and only those."""
import os
import socket
from pathlib import Path
import unittest
from unittest.mock import patch

import completion
import eng
import orchestration as orch
import project_tools
import test_completion
import verification_mcp as vm
import web_explorer

PAGE = '''<!doctype html><html lang="en"><head><title>%s</title><meta name="viewport" content="width=device-width"></head><body>
<nav><a href="index.html">Home</a> <a href="search.html">Search</a></nav><h1>%s</h1>%s</body></html>'''


def problem(key='uncaught_error|x', kind='uncaught_error', page='/'):
    return {'key': key, 'kind': kind, 'text': 'x is not defined', 'page': page, 'count': 1,
            'steps': [{'do': 'open', 'path': '/', 'width': 1280}], 'how': ['open /', 'click button "Pay"']}


def report(*problems, pages=('/',), **more):
    return {'pages': [{'page': p, 'title': 'Shop', 'heading': 'Shop', 'controls': ['button "Pay"'], 'example': p} for p in pages],
            'problems': list(problems), 'repeated': [], 'steps': 9, 'limited': False, **more}


class Application(test_completion.Project):
    def setUp(self):
        super().setUp()
        self.write('shop/index.html', PAGE % ('Shop', 'Shop', ''))

    def explore(self, found, **options):
        with patch('visual_web.run', return_value={'status': 'pass', 'artifacts': 'here', 'exploration': found}) as used:
            result = web_explorer.run(self.root, 'shop', **options)
        self.asked = used.call_args.kwargs['explorer']
        return result


class RecordTests(Application):
    def test_a_problem_ends_only_when_its_own_steps_work_on_corrected_source(self):
        self.assertEqual(self.explore(report(problem()))['status'], 'fail')
        # Another random run that misses it proves nothing about unchanged source.
        self.assertEqual(self.explore(report(repeated=[{'key': problem()['key'], 'again': False, 'whole': True}]))['problem_count'], 1)
        self.assertEqual(self.asked['repeat'], [{'key': problem()['key'], 'steps': problem()['steps']}])
        self.write('shop/pay.js', 'corrected')
        self.assertEqual(self.explore(report())['problem_count'], 1)
        self.write('shop/pay.js', 'corrected again')
        result = self.explore(report(repeated=[{'key': problem()['key'], 'again': False, 'whole': True}]))
        self.assertEqual((result['status'], result['solved_since_last_time'][0]['result']), ('pass', 'works now'))

    def test_a_page_that_disappeared_is_a_problem_until_it_is_back(self):
        self.explore(report(pages=('/', '/orders')))
        self.write('shop/pay.js', 'changed')
        self.assertEqual(self.explore(report(limited=True))['problem_count'], 0)
        self.write('shop/pay.js', 'changed again')
        self.assertIn('/orders', self.explore(report())['problems'][0]['what'])
        self.assertEqual(self.explore(report())['problem_count'], 1)
        self.assertEqual(self.explore(report(pages=('/', '/orders')))['problem_count'], 0)

    def test_a_run_that_opened_nothing_or_ended_early_is_not_a_pass(self):
        self.assertEqual(self.explore(report(pages=()))['status'], 'blocked')
        self.assertEqual(self.explore(report(fatal='Target closed'))['status'], 'blocked')
        self.assertIsNone(web_explorer.record(self.root, 'shop')['source'])
        self.assertEqual(web_explorer.run(self.root, 'shop', seconds=1)['status'], 'blocked')

    def test_a_managed_backend_wraps_the_result(self):
        inner = {'status': 'pass', 'artifacts': 'here', 'exploration': report({**problem(), 'file': 'problem-1.jpg'})}
        with patch('visual_web.run', return_value={'status': 'pass', 'backend_project': 'api', 'browser': inner}):
            result = web_explorer.run(self.root, 'shop')
        self.assertEqual((result['status'], result['backend_project'], result['problems'][0]['picture']), ('fail', 'api', 'here/problem-1.jpg'))

    def test_the_source_ignores_tests_and_the_readme(self):
        first = web_explorer.fingerprint(self.root, 'shop')
        self.write('shop/tests/pay.spec.ts', 'x')
        self.write('shop/README.md', 'x')
        self.assertEqual(web_explorer.fingerprint(self.root, 'shop'), first)
        self.write('shop/style.css', 'x')
        self.assertNotEqual(web_explorer.fingerprint(self.root, 'shop'), first)


class MapTests(Application):
    def test_the_builder_gets_the_map_of_the_applications_in_its_scope(self):
        self.explore(report())
        with patch.object(eng, 'ROOT', self.root):
            prompt = eng.build_prompt({'write_scope': ['shop/index.html']}, {})
            other = eng.build_prompt({'write_scope': ['api']}, {})
        self.assertIn('- / "Shop": button "Pay"', prompt)
        self.assertNotIn('MAP OF THE APPLICATION', other)

    def test_a_long_map_is_cut_and_says_where_the_rest_is(self):
        self.explore(report(pages=[f'/page-{n}' for n in range(60)]))
        text = web_explorer.map_text(self.root, limit=800)
        self.assertLess(len(text), 1200)
        self.assertIn('local/app-maps', text)


class AcceptanceTests(Application):
    def finished(self, folder):
        self.write('shop/index.html', PAGE % ('Shop', 'Shop', '<button>Pay</button>'))
        self.build(folder, 'shop/index.html')

    def points(self, folder, available=True):
        with patch.object(web_explorer, 'available', return_value=available):
            return {p['kind']: p for p in completion.points(self.root, folder)}

    def test_changed_screens_must_have_been_used_since_the_last_change(self):
        folder = self.task()
        self.finished(folder)
        self.assertIn('explore_web_application(project="shop")', self.points(folder)['not_explored']['text'])
        self.assertEqual(self.points(folder, available=False), {})
        self.assertEqual(completion.points(self.root, folder, application=False), [])
        self.explore(report())
        self.assertEqual(self.points(folder), {})
        self.write('shop/pay.js', 'later change')
        self.assertIn('not_explored', self.points(folder))

    def test_an_application_that_could_not_save_was_only_half_used(self):
        folder = self.task()
        self.finished(folder)
        self.explore(report(blockedWrites=42))
        point = self.points(folder)['saving_not_tried']
        self.assertIn('disposable_data', point['text'])
        with patch.object(web_explorer, 'available', return_value=True), self.assertRaisesRegex(ValueError, 'Run it'):
            completion.record(self.root, folder, {point['id']: {'result': 'done', 'proof': ['shop/index.html::Shop']}})
        self.explore(report())
        self.assertEqual(self.points(folder), {})

    def test_logic_of_an_application_counts_and_its_tests_do_not(self):
        folder = self.task()
        self.write('shop/total.js', 'export const total = 1;')
        self.write('shop/tests/total.test.js', 'x')
        self.build(folder, 'shop/tests/total.test.js')
        self.assertEqual(self.points(folder), {})
        self.build(folder, 'shop/total.js')
        self.assertIn('not_explored', self.points(folder))

    def test_a_problem_cannot_be_talked_away_but_can_be_named(self):
        folder = self.task()
        self.finished(folder)
        self.explore(report(problem()))
        point = self.points(folder)['app_problem']
        self.assertIn('click button "Pay"', point['text'])
        with patch.object(web_explorer, 'available', return_value=True):
            with self.assertRaisesRegex(ValueError, 'explore again'):
                completion.record(self.root, folder, {point['id']: {'result': 'done', 'proof': ['shop/index.html::Shop']}})
            completion.record(self.root, folder, {point['id']: {'result': 'left_open', 'note': 'The payment provider has to correct this.'}})
            self.assertEqual(completion.report(self.root, folder, final=True)['left_open'][0]['text'], point['text'])

    def test_work_does_not_answer_for_problems_from_before(self):
        self.explore(report(problem()))
        folder = self.task()
        self.finished(folder)
        self.explore(report(problem(), problem('blank_page|y', 'blank_page')))
        self.assertIn('stays empty', self.points(folder)['app_problem']['text'])


class ToolTests(unittest.TestCase):
    def test_the_lead_can_call_it_and_is_told_when(self):
        self.assertIn('explore_web_application', {t['name'] for t in vm.TOOLS})
        self.assertIn('explore_web_application', project_tools.BROWSER_CHECKS)
        self.assertIn('explore_web_application', eng.LEAD_FINISH_GUIDANCE)
        with patch.object(vm, '_authorized_delegate', return_value=False):
            self.assertEqual(vm.explore_web_application('shop')['status'], 'blocked')


@unittest.skipUnless(os.environ.get('GASTON_LIVE_WEB_MODULES'), 'opt-in actual browser integration')
class RealBrowserTests(Application):
    def setUp(self):
        super().setUp()
        (self.root/'shop/node_modules').symlink_to(Path(os.environ['GASTON_LIVE_WEB_MODULES']).resolve(), target_is_directory=True)

    def site(self, home, search):
        self.write('shop/index.html', PAGE % ('Shop', 'Shop', home))
        self.write('shop/search.html', PAGE % ('Search', 'Search', search))

    def test_planted_mistakes_are_found_and_end_with_their_correction(self):
        self.site('''<button onclick="lines.push(1)">Add line</button><a href="old.html">Old offers</a>
            <label>Quantity <input oninput="total.textContent = 'Total: ' + parseInt(this.value) * 3"></label><p id="total"></p>''',
                  '''<label>Find <input oninput="out.innerHTML = this.value"></label><p id="out"></p><div style="width:700px">Results</div>''')
        found = web_explorer.run(self.root, 'shop', seconds=20, seed=5)
        text = '\n'.join(p['what'] for p in found['problems'])
        for expected in ('lines is not defined', '/old.html answers 404', 'Total: NaN', 'div is wider than the screen', 'Typed text runs as code'):
            self.assertIn(expected, text)
        self.assertEqual(found['problem_count'], 5, text)
        self.assertEqual(found['process_cleanup'], 'complete')
        self.assertTrue(all((self.root/p['picture']).is_file() for p in found['problems'] if 'picture' in p))
        self.site('''<button onclick="total.textContent = 'Added'">Add line</button>
            <label>Quantity <input oninput="total.textContent = 'Total: ' + (parseInt(this.value) || 0) * 3"></label><p id="total"></p>''',
                  '''<label>Find <input oninput="out.textContent = this.value"></label><p id="out" style="overflow-wrap:anywhere"></p><div>Results</div>''')
        fixed = web_explorer.run(self.root, 'shop', seconds=15, seed=5)
        self.assertEqual((fixed['status'], len(fixed['solved_since_last_time'])), ('pass', 5), fixed)
        self.assertIn('textbox "Find"', web_explorer.map_text(self.root))

    def test_an_application_starts_the_way_its_browser_tests_start_it(self):
        with socket.socket() as free:
            free.bind(('127.0.0.1', 0))
            port = free.getsockname()[1]
        (self.root/'shop/index.html').unlink()
        self.write('shop/package.json', '{"name":"shop","dependencies":{"@playwright/test":"1"}}')
        self.write('shop/playwright.config.ts', f'''import {{ defineConfig }} from '@playwright/test';
export default defineConfig({{ testDir: 'e2e', webServer: {{ command: 'node server.cjs', url: 'http://127.0.0.1:{port}', reuseExistingServer: true }} }});''')
        self.write('shop/e2e/a.spec.ts', '')
        page = PAGE % ('Orders', 'Orders', '''<ul id="rows"></ul><script>fetch('/rows').then(r => r.json()).then(all => {
            for (const row of all) {const b = document.createElement('button'); b.textContent = 'Open ' + row.name;
              b.onclick = () => fetch('/changed', {method: 'POST'}).then(() => row.customer.name); rows.append(b);}});</script>''')
        self.write('shop/server.cjs', f'''const page = {page!r}; let changes = 0;
require('http').createServer((q, r) => {{ if (q.method === 'POST') require('fs').writeFileSync('changed.txt', String(++changes));
  if (q.url === '/rows') {{ r.setHeader('content-type', 'application/json'); r.end('[{{"name":"Ana"}}]'); }}
  else {{ r.setHeader('content-type', 'text/html'); r.end(page); }} }}).listen({port}, '127.0.0.1');''')
        self.assertTrue(web_explorer.available(self.root, 'shop'))
        found = web_explorer.run(self.root, 'shop', seconds=15, seed=2)
        self.assertEqual(found['frontend_kind'], 'playwright_webServer', found)
        self.assertIn('POST /changed after a double click', ' '.join(p['what'] for p in found['problems']))
        self.assertIn('button "Open Ana"', web_explorer.map_text(self.root))
        self.assertFalse((self.root/'shop/changed.txt').exists())
        # The project says that this data may change, so what follows the change is seen too.
        self.write('shop/gaston-web-e2e.json', '{"disposable_data": true}')
        found = web_explorer.run(self.root, 'shop', seconds=15, seed=2)
        self.assertTrue((self.root/'shop/changed.txt').exists())
        self.assertIn("reading 'name'", ' '.join(p['what'] for p in found['problems']))

    def test_without_its_own_backend_nothing_is_changed(self):
        self.site('''<form onsubmit="event.preventDefault(); fetch('/orders', {method: 'POST'})"><button>Order</button></form>''', '')
        found = web_explorer.run(self.root, 'shop', seconds=15, seed=1)
        self.assertEqual([p['what'] for p in found['problems']],
                         ['A double click sends the same change twice: POST /orders after a double click on "Order"'])
        self.assertIn('could reach real data', ' '.join(found['limits']))


if __name__ == '__main__':
    unittest.main()
