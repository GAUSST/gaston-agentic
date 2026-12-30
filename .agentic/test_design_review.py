"""Screens need a judgement of their quality, apart from tests and defects."""
from pathlib import Path
import json
import os
import tempfile
import unittest
from unittest.mock import patch

import design_review
import ui_quality

DIRECTION = {name: {'rule': 'Agreed '+name, 'source': 'Developer request'} for name in design_review.DIRECTION}
JSX = 'export const App = () => <main>Requests</main>\n'


def judged(**changes):
    return {'verdict': 'meets_direction', 'comparison': 'As dense as the references', 'icons': 'One outline set',
            'controls': 'Own selects', 'imagery_and_charts': 'Charts use the palette', 'motion': 'The list settles quickly',
            'weakest': [{'point': f'Point {n}', 'decision': 'keep', 'reason': 'Minor'} for n in range(3)], **changes}


class DesignReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root/'.gaston').mkdir()
        (self.root/'.gaston/project.json').write_text(json.dumps({'schema': 1, 'kind': 'gaston-project', 'engine': 'gaston-agentic-cli', 'created_with': '2.10.0'}))
        mode = patch.dict(os.environ, {'GASTON_ENGINE_MODE': 'central'})
        mode.start()
        self.addCleanup(mode.stop)
        self.write('shot.png', 'pixels')

    def write(self, name, text):
        path = self.root/name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return name

    def task(self, name, changed, **fields):
        folder = self.root/'.gaston/runs'/name
        folder.mkdir(parents=True, exist_ok=True)
        (folder/'task.json').write_text(json.dumps({'design_review_policy': design_review.POLICY, **fields}))
        (folder/'build.json').write_text(json.dumps({'changed_files': changed}))
        return folder

    def review(self, **changes):
        return {'change': 'new_or_redesigned', 'findings': [], 'quality': judged(), 'surfaces': [
            {'surface': 'Requests', 'state': 'loaded', 'viewport': '1440x900', 'observations': 'Clear', 'evidence': ['shot.png']}], **changes}

    def test_recognises_what_people_see(self):
        seen = {'web/App.tsx': JSX, 'web/app.css': 'a{}', 'mobile/Home.js': "import {View} from 'react-native'\nexport default () => <View/>",
                'lib/home.dart': "import 'package:flutter/material.dart';", 'app/Main.kt': 'import androidx.compose.material3.Text',
                'app/src/main/res/layout/main.xml': '<LinearLayout/>', 'views/home.blade.php': '<h1>Hi</h1>', 'ios/Home.swift': 'import SwiftUI'}
        unseen = {'web/useData.tsx': 'export const useData = () => 1', 'api/server.ts': 'const a = 1 < 2', 'lib/money.dart': 'int a = 1;',
                  'web/App.test.tsx': JSX, 'web/tests/page.html': '<p>', 'app/Repo.kt': 'class Repo', 'pom.xml': '<project/>', 'README.md': '<br/>'}
        for name, text in {**seen, **unseen}.items():
            self.write(name, text)
        self.assertEqual({name for name in {**seen, **unseen} if design_review.is_screen(self.root, name)}, set(seen))
        for name in ('../out.css', '/etc/a.css', 'deleted.css'):
            self.assertFalse(design_review.is_screen(self.root, name))

    def test_screens_need_a_review_and_other_work_does_not(self):
        folder = self.task('new-screen', [self.write('web/App.tsx', JSX)])
        problem, = design_review.open_work(self.root, folder, None, 'r1')
        self.assertIn('web/App.tsx', problem)
        self.assertEqual(design_review.open_work(self.root, self.task('only-api', [self.write('api/a.py', '')]), None, 'r1'), [])
        older = self.task('older-task', ['web/App.tsx'], design_review_policy=None)
        self.assertEqual(design_review.open_work(self.root, older, None, 'r1'), [])

    def test_new_screens_need_a_direction_and_a_quality_judgement(self):
        folder = self.task('new-screen', [self.write('web/App.tsx', JSX)])
        problems = design_review.open_work(self.root, folder, self.review(quality=None), 'r1')
        self.assertEqual(len(problems), 2, problems)
        ui_quality.design_context(self.root, 'other', DIRECTION)
        self.assertIn('no complete design direction', design_review.open_work(self.root, folder, self.review(), 'r1')[0])
        ui_quality.design_context(self.root, 'web', DIRECTION)
        self.assertEqual(design_review.open_work(self.root, folder, self.review(), 'r1'), [])
        for wrong in ({'icons': ' '}, {'weakest': []}, {'verdict': 'fine'}, {'verdict': 'below_direction'}):
            with self.subTest(wrong):
                self.assertTrue(design_review.open_work(self.root, folder, self.review(quality=judged(**wrong)), 'r1'))

    def test_a_defect_free_screen_can_still_go_back(self):
        folder = self.task('new-screen', [self.write('web/App.tsx', JSX)])
        weakest = judged()['weakest']
        weakest[0]['decision'] = 'send_back'
        result = design_review.record(self.root, folder, self.review(quality=judged(verdict='below_direction', weakest=weakest)), 'r1')
        self.assertEqual(result['status'], 'changes_required')
        self.assertFalse(design_review.is_current(self.root, result, 'r1'))
        self.assertIn('not good enough', design_review.verdict(self.root, folder)['text'])

    def test_a_review_expires_with_the_revision_and_the_pictures(self):
        folder = self.task('new-screen', [self.write('web/App.tsx', JSX)])
        design_review.record(self.root, folder, self.review(), 'r1')
        self.assertEqual(design_review.open_work(self.root, folder, None, 'r1'), [])
        self.assertTrue(design_review.open_work(self.root, folder, None, 'r2'))
        self.write('shot.png', 'other pixels')
        self.assertTrue(design_review.open_work(self.root, folder, None, 'r1'))

    def test_a_judgement_expires_when_the_direction_changes(self):
        ui_quality.design_context(self.root, 'web', DIRECTION)
        folder = self.task('new-screen', [self.write('web/App.tsx', JSX)])
        design_review.record(self.root, folder, self.review(), 'r1')
        ui_quality.design_context(self.root, 'web', DIRECTION)
        ui_quality.design_context(self.root, 'other', DIRECTION)
        self.assertEqual(design_review.open_work(self.root, folder, None, 'r1'), [])
        ui_quality.design_context(self.root, 'web', {'colour': {'rule': 'Warm sand', 'source': 'Developer request'}})
        self.assertTrue(design_review.open_work(self.root, folder, None, 'r1'))
        design_review.record(self.root, folder, self.review(), 'r1')
        self.assertEqual(design_review.open_work(self.root, folder, None, 'r1'), [])

    def test_a_refused_review_keeps_the_good_one(self):
        folder = self.task('new-screen', [self.write('web/App.tsx', JSX)])
        design_review.record(self.root, folder, self.review(), 'r1')
        with self.assertRaises(ValueError):
            design_review.record(self.root, folder, self.review(quality=judged(weakest=[])), 'r1')
        self.assertEqual(design_review.verdict(self.root, folder)['status'], 'judged')
        shown = design_review.verdict(self.root, folder)['show_the_developer']
        self.assertTrue(shown and all(Path(p).is_file() for p in shown), shown)

    def test_unchanged_look_needs_only_a_reason(self):
        folder = self.task('refactor', [self.write('web/App.tsx', JSX)])
        with self.assertRaises(ValueError):
            design_review.record(self.root, folder, {'change': 'no_visual_change'}, 'r1')
        design_review.record(self.root, folder, {'change': 'no_visual_change', 'reason': 'Renamed a prop'}, 'r1')
        self.assertEqual(design_review.open_work(self.root, folder, None, 'r1'), [])
        combined = self.task('combined-work', ['web/App.tsx'], source_tasks=['refactor'])
        self.assertEqual(design_review.screens(self.root, combined), [])
        self.task('visible-part', ['web/App.tsx'])
        combined = self.task('combined-work', ['web/App.tsx'], source_tasks=['refactor', 'visible-part'])
        self.assertEqual(design_review.screens(self.root, combined), ['web/App.tsx'])

    def test_screens_nobody_could_open_are_reported_not_praised(self):
        ui_quality.design_context(self.root, '.', DIRECTION)
        folder = self.task('no-browser', [self.write('web/App.tsx', JSX)])
        gap = self.review(quality=None, surfaces=[{'surface': 'Requests', 'state': 'loaded', 'viewport': '1440', 'observations': 'Not opened', 'evidence_gap': 'No browser here'}])
        self.assertEqual(design_review.open_work(self.root, folder, gap, 'r1'), [])
        design_review.record(self.root, folder, gap, 'r1')
        self.assertEqual(design_review.verdict(self.root, folder)['status'], 'not_judged')
        self.assertIn('No browser here', design_review.summary_lines(self.root, folder, 'ready for human release review')[0])

    def test_shows_the_first_screens_once(self):
        ui_quality.design_context(self.root, 'web', DIRECTION)
        folder = self.task('new-screen', [self.write('web/App.tsx', JSX)])
        review = design_review.record(self.root, folder, self.review(), 'r1')
        look = design_review.first_look(self.root, folder, review)
        self.assertEqual(look['screenshots'], [str(self.root/'shot.png')])
        self.assertIn('Do not wait', look['next_step'])
        self.assertIsNone(design_review.first_look(self.root, folder, review))

    def test_reminds_before_code_only_when_a_direction_is_missing(self):
        for text in ('Build a React dashboard', 'A mobile app for expenses', 'Create a hotel website'):
            self.assertIn('record_ui_design', design_review.plan_note(self.root, [text], ['web']) or '')
        for text in ('Add pagination to the orders API', 'Fix the migration', None):
            self.assertIsNone(design_review.plan_note(self.root, [text], ['api']))
        ui_quality.design_context(self.root, 'web', DIRECTION)
        self.assertIsNone(design_review.plan_note(self.root, ['Build a dashboard'], ['web/src']))
        self.assertIsNotNone(design_review.plan_note(self.root, ['Build a dashboard'], ['admin']))

    def test_deals_starting_points_once_until_the_direction_is_settled(self):
        first = design_review.starting_points(self.root, 'web')
        self.assertEqual(set(first), set(design_review.STARTING_POINTS))
        self.assertTrue(all(first[topic] in choices for topic, choices in design_review.STARTING_POINTS.items()))
        self.assertEqual(first, design_review.starting_points(self.root, 'web'))
        others = [design_review.starting_points(self.root, f'site{n}') for n in range(5)]
        self.assertTrue(any(other != first for other in others))
        ui_quality.design_context(self.root, 'web', DIRECTION)
        self.assertIsNone(design_review.starting_points(self.root, 'web'))

    def test_the_lead_gets_starting_points_when_reading_only(self):
        import verification_mcp
        with patch.object(verification_mcp, 'ROOT', self.root), patch.object(verification_mcp, '_authorized_delegate', return_value=True):
            self.assertIn('starting_points', json.dumps(verification_mcp._ui_design({'project': 'web'})))
            self.assertNotIn('starting_points', json.dumps(verification_mcp._ui_design({'project': 'web', 'decisions': DIRECTION})))


if __name__ == '__main__':
    unittest.main()
