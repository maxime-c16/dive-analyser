#!/usr/bin/env python3
"""The required `gate` check: green once every Linux job is green.

It starts with the other jobs and watches them, so it answers about two seconds
after the last one; a final job with `needs:` would first wait for a runner.

It does not wait for the player specs: they need hosted Macs, which take up to
two minutes and sometimes a queue. Their `playback` checks answer on their own,
and nothing is deployed without them (ci/gate-proof.py).

Anything but success fails it: a needed job that failed, was cancelled or
skipped, a job missing from GitHub's list, or a GitHub API that stays silent.
"""
import json
import os
import sys
import time
import urllib.request

POLL = 2  # seconds
LIMIT = 11 * 60  # longer than any job may take
SILENCE = 60  # how long the API may fail in a row


def verdict(jobs, expected):
    """(True, False or None for not yet, why) from GitHub's list of jobs."""
    needed = [job for job in jobs if job['name'] != 'gate' and not job['name'].startswith('playback ')]
    bad = [f"{job['name']}: {job['conclusion']}" for job in needed
           if job['status'] == 'completed' and job['conclusion'] != 'success']
    if bad:
        return False, ', '.join(bad)
    if len(jobs) != expected:
        return None, f'{len(jobs)} jobs listed instead of {expected}'
    running = [job['name'] for job in needed if job['status'] != 'completed']
    if running:
        return None, 'waiting for ' + ', '.join(running)
    return True, f'{len(needed)} jobs passed; the player specs answer in the playback checks'


def make_fetch():
    url = (f"{os.environ['GITHUB_API_URL']}/repos/{os.environ['GITHUB_REPOSITORY']}/actions/runs/"
           f"{os.environ['GITHUB_RUN_ID']}/attempts/{os.environ['GITHUB_RUN_ATTEMPT']}/jobs?per_page=100")
    request = urllib.request.Request(url, headers={
        'Accept': 'application/vnd.github+json', 'Authorization': f"Bearer {os.environ['GH_TOKEN']}"})

    def fetch():
        with urllib.request.urlopen(request, timeout=10) as response:
            return json.load(response)['jobs']
    return fetch


def watch(fetch, expected, clock=time.monotonic, sleep=time.sleep):
    start = answered = clock()
    told = None
    while True:
        try:
            result, why = verdict(fetch(), expected)
            answered = clock()
        except (OSError, ValueError, KeyError) as error:
            result, why = None, f'GitHub API: {error}'
            if clock() - answered > SILENCE:
                result = False
        if result is None and clock() - start > LIMIT:
            result, why = False, f'gave up: {why}'
        if why != told or result is not None:
            print(why, flush=True)
            told = why
        if result is not None:
            return result
        sleep(POLL)


def main():
    return not watch(make_fetch(), int(os.environ['JOBS']))


if __name__ == '__main__':
    sys.exit(main())
