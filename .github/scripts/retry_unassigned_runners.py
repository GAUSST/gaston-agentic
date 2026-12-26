"""Retry a validation run whose only problem is that GitHub had no machine for a job.

A job that GitHub never assigned to a machine ran none of our checks, so it says
nothing about the commit. This asks GitHub to run those same jobs again on the same
commit. It never reports a result of its own: the validation run stays failed, and
nothing is published, until every job has really run and passed.

Any other failure or cancellation, alone or next to a shortage, is left untouched.
"""
from __future__ import annotations

import json
import os
import subprocess
import time

# GitHub's annotation is the only thing that tells an unassigned job from one that
# somebody cancelled while it was queued; both have no runner and no steps.
UNASSIGNED = 'was not acquired by Runner of type hosted'
FINISHED_WELL = ('success', 'skipped')
# The longest recorded shortage lasted about four hours. Each attempt already
# waits about 15 minutes in GitHub's queue before it is given up.
MAX_ATTEMPTS = 8
WAIT_SECONDS = 600


def is_unassigned(job, annotations):
    return (job['conclusion'] == 'cancelled' and not job.get('runner_name') and not job.get('steps')
            and any(UNASSIGNED in item.get('message', '') for item in annotations))


def decide(run, jobs, annotations_for, branch_tip):
    """Return (retry, reason) for one completed attempt."""
    if run['status'] != 'completed' or run['conclusion'] != 'failure':
        return False, 'The run is not a finished failure.'
    unfinished = [job for job in jobs if job['conclusion'] not in FINISHED_WELL]
    if not unfinished:
        return False, 'No failed job was found.'
    real = [job['name'] for job in unfinished if not is_unassigned(job, annotations_for(job))]
    if real:
        return False, 'These jobs failed for another reason: ' + ', '.join(real)
    names = ', '.join(job['name'] for job in unfinished)
    if branch_tip != run['head_sha']:
        return False, 'The branch has moved on, so this commit no longer needs a machine for: ' + names
    if run['run_attempt'] >= MAX_ATTEMPTS:
        return False, (f'No machine after {MAX_ATTEMPTS} attempts for: {names}. The run stays failed; '
                       'use "Re-run failed jobs" when capacity returns.')
    return True, 'GitHub never assigned a machine to: ' + names


class GitHub:
    def __init__(self, repository):
        self.prefix = f'repos/{repository}/'

    def get(self, path):
        return json.loads(subprocess.check_output(['gh', 'api', self.prefix + path], text=True))

    def jobs(self, run):
        jobs, page = [], 1
        while True:
            batch = self.get(f"actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs"
                             f'?per_page=100&page={page}')['jobs']
            jobs += batch
            if len(batch) < 100:
                return jobs
            page += 1

    def annotations(self, job):
        return self.get(f"check-runs/{job['id']}/annotations?per_page=100")

    def branch_tip(self, branch):
        # matching-refs answers an empty list, not an error, for a deleted branch.
        ref = 'refs/heads/' + branch
        return next((item['object']['sha'] for item in self.get('git/matching-refs/heads/' + branch)
                     if item['ref'] == ref), None)

    def rerun_failed(self, run):
        subprocess.run(['gh', 'api', '-X', 'POST',
                        self.prefix + f"actions/runs/{run['id']}/rerun-failed-jobs"], check=True)


def report(message):
    print(message)
    summary = os.environ.get('GITHUB_STEP_SUMMARY')
    if summary:
        with open(summary, 'a', encoding='utf-8') as out:
            out.write(message + '\n\n')


def retry(github, run_id, attempt, sleep=time.sleep):
    def look():
        run = github.get(f'actions/runs/{run_id}')
        if run['run_attempt'] != attempt:
            return run, False, 'Someone already started another attempt.'
        return (run, *decide(run, github.jobs(run), github.annotations, github.branch_tip(run['head_branch'])))

    run, wanted, reason = look()
    report(f'Attempt {attempt}: {reason}')
    if not wanted:
        return False
    sleep(WAIT_SECONDS)
    # A person may have re-run it, or pushed a newer commit, during the wait.
    run, wanted, reason = look()
    if not wanted:
        report(f'Not retrying after the wait: {reason}')
        return False
    github.rerun_failed(run)
    report(f'Started attempt {attempt + 1} of at most {MAX_ATTEMPTS} on the same commit.')
    return True


if __name__ == '__main__':
    retry(GitHub(os.environ['REPOSITORY']), int(os.environ['RUN_ID']), int(os.environ['RUN_ATTEMPT']))
