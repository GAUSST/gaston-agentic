"""A shortage may be retried; a real failure must never be."""
import unittest
from unittest import mock

import retry_unassigned_runners as retry

SHORTAGE = [{'message': 'Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times.'},
            {'message': 'The job was not acquired by Runner of type hosted even after multiple attempts'}]


def job(name, conclusion='success', runner='GitHub Actions 1', steps=({'name': 'x'},), notes=()):
    return {'id': name, 'name': name, 'conclusion': conclusion, 'runner_name': runner,
            'steps': list(steps), 'notes': list(notes)}


def unassigned(name='macos-15 / Python 3.10', **changes):
    return {**job(name, 'cancelled', '', (), SHORTAGE), **changes}


class FakeGitHub:
    def __init__(self, jobs, tips=('abc',), **run):
        self.run = {'id': 7, 'status': 'completed', 'conclusion': 'failure', 'run_attempt': 1,
                    'head_sha': 'abc', 'head_branch': 'main', **run}
        self._jobs, self.tips, self.reruns = jobs, list(tips), 0

    def get(self, path):
        return dict(self.run)

    def jobs(self, run):
        return self._jobs

    def annotations(self, item):
        return item['notes']

    def branch_tip(self, branch):
        return self.tips.pop(0) if len(self.tips) > 1 else self.tips[0]

    def rerun_failed(self, run):
        self.reruns += 1


class RetryTests(unittest.TestCase):
    def outcome(self, github, attempt=1, sleep=lambda seconds: None):
        with mock.patch.object(retry, 'report'):
            started = retry.retry(github, 7, attempt, sleep)
        self.assertEqual(github.reruns, int(started))
        return started

    def test_shortage_alone_is_retried(self):
        self.assertTrue(self.outcome(FakeGitHub([job('ubuntu'), unassigned(), unassigned('macos-15 / Python 3.13')])))

    def test_real_failure_is_never_retried_even_beside_a_shortage(self):
        failed = job('macos-15 / Python 3.11', 'failure')
        self.assertFalse(self.outcome(FakeGitHub([failed])))
        self.assertFalse(self.outcome(FakeGitHub([failed, unassigned()])))

    def test_other_endings_without_a_result_are_not_shortages(self):
        for other in (unassigned(notes=[]),                               # cancelled while queued
                      unassigned(runner_name='GitHub Actions 2'),         # cancelled while running
                      unassigned(steps=[{'name': 'x'}]),
                      unassigned(conclusion='timed_out'),
                      unassigned(conclusion=None)):
            with self.subTest(other=other):
                self.assertFalse(self.outcome(FakeGitHub([other])))

    def test_success_and_cancelled_runs_are_left_alone(self):
        for conclusion in ('success', 'cancelled'):
            self.assertFalse(self.outcome(FakeGitHub([unassigned()], conclusion=conclusion)))

    def test_attempts_are_bounded(self):
        last = retry.MAX_ATTEMPTS
        self.assertTrue(self.outcome(FakeGitHub([unassigned()], run_attempt=last - 1), last - 1))
        self.assertFalse(self.outcome(FakeGitHub([unassigned()], run_attempt=last), last))

    def test_superseded_or_deleted_branch_is_not_retried(self):
        self.assertFalse(self.outcome(FakeGitHub([unassigned()], tips=['newer'])))
        self.assertFalse(self.outcome(FakeGitHub([unassigned()], tips=[None])))
        self.assertFalse(self.outcome(FakeGitHub([unassigned()], tips=['abc', 'newer'])))

    def test_attempt_started_by_a_person_during_the_wait_wins(self):
        github = FakeGitHub([unassigned()])
        self.assertFalse(self.outcome(github, sleep=lambda seconds: github.run.update(run_attempt=2)))


if __name__ == '__main__':
    unittest.main()
