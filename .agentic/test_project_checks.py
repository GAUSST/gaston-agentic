"""Finished work passes the lint, type, unit test and build checks of its project."""
import json
import unittest
from unittest.mock import patch

import before_after
import completion
import orchestration as orch
import project_checks
import test_completion
import verification_brief
import web_acceptance

ESLINT = '''
/work/shop/src/a.js
  {line}:3  error  'x' is not defined  no-undef

✖ 1 problem (1 error, 0 warnings)
'''


class Case(test_completion.Project):
    def setUp(self):
        super().setUp()
        self.package(test='vitest run', lint='eslint .', build='vite build')
        self.write('shop/index.html', '<h1>Shop</h1>')
        self.write('shop/node_modules/x/package.json', '{}')
        self.exits = {}
        self.output = {}
        self.ran = []

    def package(self, **scripts):
        self.write('shop/package.json', json.dumps({'name': 'shop', 'dependencies': {'vite': '8', 'react': '19'}, 'scripts': scripts}))

    def execute(self, argv, **options):
        self.ran.append(argv[-1])
        return {'exit_code': self.exits.get(argv[-1], 0), 'stdout': self.output.get(argv[-1], 'ok'), 'stderr': ''}

    def run_checks(self, project='shop', **options):
        with patch.object(web_acceptance.shutil, 'which', return_value='npm'):
            return web_acceptance.run_local(self.root, project, execute=self.execute, **options)


class DiscoveryTests(Case):
    def names(self, project='shop'):
        return list(project_checks.commands(self.root, project))

    def test_scripts_that_change_files_or_never_end_are_not_checks(self):
        self.package(lint='eslint . --fix', typecheck='tsc --noEmit --watch', build='vite build')
        self.assertEqual(self.names(), ['build'])

    def test_configured_checks_of_other_stacks(self):
        self.write('api/pyproject.toml', '[project]\nname="x"\n[tool.ruff]\nline-length=100\n[tool.mypy]\nstrict=true\n')
        self.write('go/go.mod', 'module x\n')
        self.write('plain/pyproject.toml', '[project]\nname="x"\n')
        self.assertEqual((self.names('api'), self.names('go'), self.names('plain')), (['ruff', 'mypy'], ['go vet'], []))

    def test_final_acceptance_demands_them_for_every_changed_project(self):
        self.write('api/pyproject.toml', '[project]\nname="x"\ndependencies=["fastapi","pytest"]\n[tool.ruff]\n')
        self.write('api/main.py', 'x = 1\n')
        self.write('shop/src/a.js', 'x')
        def gates(*files, **options):
            plan = verification_brief.produce(self.root, {'goal': 'x'}, {'changed_files': list(files)}, {}, **options)
            return {(c['name'].split('__')[0], c['cwd']) for c in plan['selected_checks']}
        self.assertEqual(gates('shop/src/a.js', 'api/main.py', local_checks=True) & {('web_verify', 'shop'), ('web_verify', 'api')},
                         {('web_verify', 'shop'), ('web_verify', 'api')})
        self.assertNotIn(('web_verify', 'api'), gates('shop/src/a.js', local_checks=True))
        # A selection cannot leave out linting; only an unfinished slice may choose.
        chosen = {'web_verify': {'project': 'shop', 'reason': 'Only a style changed', 'selections': [{'local_check': 'build'}]}}
        def selected(**task):
            plan = verification_brief.produce(self.root, {'goal': 'x', **task}, {'changed_files': ['shop/src/a.js']}, {}, local_checks=True, focused_checks=chosen)
            return plan['focused_checks']
        self.assertEqual(selected(), {})
        self.assertEqual(selected(work_plan_id='p', work_item_id='s'), chosen)
        # Work that began under an earlier release keeps its rules.
        self.assertNotIn(('web_verify', 'shop'), gates('shop/src/a.js'))


class RunTests(Case):
    def test_one_round_shows_everything_that_is_wrong(self):
        self.exits = {'lint': 1, 'test': 1}
        result = self.run_checks()
        self.assertEqual((result['status'], self.ran, result['reason']), ('fail', ['lint', 'test', 'build'], 'Did not pass: lint, test'))

    def judged(self, before, after, **parameters):
        folder = self.task()
        def outcomes(run):
            self.exits, self.output = run
            name = self.run_checks()['outcomes_file']
            return name, before_after.native_test_runner.load_outcomes(self.root, name)
        orch.put(folder/before_after.BEFORE, {'web_verify:shop': {'recorded_at': 1, 'outcomes': outcomes(before)[1]}})
        name, rows = outcomes(after)
        orch.put(folder/'test-outcomes'/name, rows)
        return before_after.judge(folder, {'kind': 'web_verify', 'result': 'fail' if any(after[0].values()) else 'pass',
                                           'parameters': {'project': 'shop', **parameters}, 'evidence': {'outcomes_file': name}})

    def test_an_old_problem_is_reported_and_not_blamed_even_when_its_line_moved(self):
        entry = self.judged(({'lint': 1}, {'lint': ESLINT.format(line=4)}), ({'lint': 1}, {'lint': ESLINT.format(line=9)}))
        self.assertEqual(entry['result'], 'pass')
        self.assertTrue(entry['evidence']['comparison']['only_known_failures'])

    def test_a_new_problem_beside_old_ones_is_found(self):
        more = ESLINT.format(line=4).replace('\n\n✖', "\n  8:1  error  'y' is not defined  no-undef\n\n✖")
        entry = self.judged(({'lint': 1}, {'lint': ESLINT.format(line=4)}), ({'lint': 1}, {'lint': more}))
        self.assertEqual(entry['result'], 'fail')
        self.assertIn("'y' is not defined", ' '.join(entry['evidence']['comparison']['new_failures']))

    def test_a_check_that_disappeared_must_be_explained(self):
        folder = self.task()
        orch.put(folder/before_after.BEFORE, {'web_verify:shop': {'recorded_at': 1, 'outcomes': {'lint': {'pass': 1}, 'build': {'pass': 1}}}})
        orch.put(folder/'test-outcomes/now.json', {'build': {'pass': 1}})
        entry = {'kind': 'web_verify', 'result': 'pass', 'parameters': {'project': 'shop'}, 'evidence': {'outcomes_file': 'now.json'}}
        self.assertEqual(before_after.judge(folder, entry)['result'], 'blocked')
        entry['parameters']['local_check'] = 'build'
        self.assertEqual(before_after.judge(folder, entry)['result'], 'pass')

    def test_the_state_before_the_work_includes_them(self):
        self.assertIn(('web_verify', 'shop', None), before_after.targets(self.root, ['shop/src/a.js']))
        self.assertNotIn(('web_verify', 'shop', None), before_after.targets(self.root, ['docs']))


class WeakerCheckTests(Case):
    def texts(self, folder, kind):
        return [p['text'] for p in completion.points(self.root, folder) if p['kind'] == kind]

    def test_looser_settings_and_fewer_assertions_are_open_points(self):
        self.write('shop/eslint.config.js', "export default [{ rules: { 'no-undef': 'error', 'no-old': 'off' } }];\n")
        self.write('shop/a.test.js', 'expect(a).toBe(1);\nexpect(b).toBe(2);\n')
        folder = self.task()
        self.write('shop/eslint.config.js', "export default [{ rules: { 'no-undef': 'error', 'no-old': 'off' } }];\n// more\nexport const y = { 'no-undef': 'off' };\n")
        self.write('shop/tsconfig.json', '{"compilerOptions": {\n"strict": false,\n"noEmit": true}}')
        self.package(test='vitest run --passWithNoTests || true', build='vite build')
        self.write('shop/a.test.js', 'expect(a).toBe(1);\n')
        self.build(folder, 'shop/eslint.config.js', 'shop/tsconfig.json', 'shop/package.json', 'shop/a.test.js')
        self.assertEqual(len(self.texts(folder, 'looser_rules')), 3, self.texts(folder, 'looser_rules'))
        self.assertIn('2 assertions before this work, 1 now', self.texts(folder, 'weaker_test')[0])

    def test_a_new_project_needs_rules_and_an_old_one_is_left_alone(self):
        folder = self.task()
        self.write('new/package.json', '{"name":"new","dependencies":{"express":"5"},"scripts":{"test":"node --test"}}')
        self.write('new/server.js', 'x')
        self.write('shop/src/a.js', 'x')
        self.build(folder, 'new/server.js')
        self.assertEqual(len(self.texts(folder, 'no_checks')), 1)
        self.write('new/package.json', '{"name":"new","dependencies":{"express":"5"},"scripts":{"lint":"eslint ."}}')
        self.assertEqual(self.texts(folder, 'no_checks'), [])

    def test_a_parameterised_test_proves_with_its_reported_name(self):
        folder = self.task()
        self.write('shop/a.test.js', "test.each(['a'])('refuses %s', () => {});\n")
        self.passed(folder, 'refuses 12,345')
        completion.record(self.root, folder, None, {'1': {'proof': ['shop/a.test.js::refuses 12,345']}})
        self.assertEqual(completion.report(self.root, folder, final=True)['requirements_tested'], 1)


if __name__ == '__main__':
    unittest.main()
