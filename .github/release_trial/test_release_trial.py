"""Rules of the release trial that a green trial would not show."""
import random
import re
import unittest

import journeys
import releases


def release(tag, published='2026-01-01T00:00:00Z', draft=False):
    return {'tag_name': tag, 'published_at': published, 'draft': draft, 'prerelease': False}


class Pair(unittest.TestCase):
    ALL = [release('v2.10.0'), release('v2.9.2'), release('v3.0.0', '2026-02-01T10:00:00Z'), release('v3.1.0', draft=True)]

    def test_numbers_are_compared_as_numbers_and_drafts_are_ignored(self):
        self.assertEqual(releases.pair(self.ALL), ('v3.0.0', 'v2.10.0'))
        self.assertEqual(releases.pair(self.ALL, asked='v2.10.0'), ('v2.10.0', 'v2.9.2'))

    def test_a_run_that_published_nothing_starts_no_trial(self):
        self.assertIsNone(releases.pair(self.ALL, since='2026-02-01T10:00:01Z'))
        self.assertEqual(releases.pair(self.ALL, since='2026-02-01T09:00:00Z'), ('v3.0.0', 'v2.10.0'))


class Crash(unittest.TestCase):
    def test_a_refusal_in_plain_words_is_not_a_crash(self):
        for answer in ({'status': 'blocked', 'reason': 'Unknown plan'}, {'status': 'ready'},
                       {'status': 'blocked', 'reason': 'Verification tool error: ValueError: Choose existing files'}):
            self.assertIsNone(journeys.crashed(answer), answer)

    def test_a_python_error_or_an_incident_is_a_crash(self):
        self.assertIn('KeyError', journeys.crashed({'status': 'blocked', 'reason': "Verification tool error: KeyError: 'id'"}))
        self.assertIn('x.py:1:f', journeys.crashed({'repair_incident': {'exception_type': 'TypeError', 'locations': ['x.py:1:f']}}))
        self.assertTrue(journeys.crashed(['not an object']))


class Journeys(unittest.TestCase):
    def test_every_trap_names_why_it_must_be_refused(self):
        traps = [journey for name, journey in journeys.JOURNEYS.items() if name.startswith('trap-')]
        self.assertGreaterEqual(len(traps), 5)
        for journey in traps:
            self.assertFalse(journey['accepted'])
            self.assertTrue(journey['because'])
            re.compile(journey['because'])

    def test_the_same_seed_repeats_the_same_input(self):
        schema = {'type': 'object', 'required': ['a'], 'properties': {'a': {'type': 'string'}, 'b': {'type': 'array', 'items': {'type': 'integer'}}}}
        made = [[journeys.value(schema, rng, ['known']) for _ in range(50)] for rng in (random.Random(7), random.Random(7))]
        self.assertEqual(*made)


if __name__ == '__main__':
    unittest.main()
