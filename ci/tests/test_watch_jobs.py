"""The `gate` check must never answer green for a job that did not succeed."""
import importlib.util
from pathlib import Path
import unittest

CI = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('watch_jobs', CI / 'watch-jobs.py')
watch_jobs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(watch_jobs)


def job(name, conclusion='success'):
    return {'name': name, 'status': 'completed' if conclusion else 'in_progress', 'conclusion': conclusion}


GATE = job('gate', None)


class WatchJobsTests(unittest.TestCase):
    def verdict(self, *jobs, expected=None, playback=True):
        return watch_jobs.verdict([GATE, *jobs], expected or len(jobs) + 1, playback)[0]

    def test_green_needs_every_job(self):
        self.assertIs(self.verdict(job('fast'), job('playback 1/4')), True)
        self.assertIsNone(self.verdict(job('fast'), job('playback 1/4', None)))
        self.assertIsNone(self.verdict(job('fast'), expected=3))  # one is not listed
        self.assertIsNone(self.verdict(job('fast'), job('backend 1/5'), job('extra'), expected=3))

    def test_anything_but_success_fails_at_once(self):
        for conclusion in ('failure', 'cancelled', 'skipped', 'timed_out', 'neutral', 'action_required', 'stale'):
            self.assertIs(self.verdict(job('fast', conclusion), job('backend 1/5', None)), False, conclusion)

    def test_macs_only_count_when_the_player_changed(self):
        for conclusion in (None, 'failure', 'cancelled'):
            self.assertIs(self.verdict(job('fast'), job('playback 1/4', conclusion), playback=False), True)
        self.assertIs(self.verdict(job('playback', 'failure'), playback=False), False)

    def watch(self, answers):
        """Run against these answers; the last one repeats."""
        now, answers = [0.0], list(answers)

        def fetch():
            answer = answers.pop(0) if len(answers) > 1 else answers[0]
            if isinstance(answer, Exception):
                raise answer
            return answer

        def sleep(seconds):
            now[0] += seconds
        return watch_jobs.watch(fetch, 2, True, clock=lambda: now[0], sleep=sleep), now[0]

    def test_it_waits_and_survives_a_short_api_failure(self):
        running, done = [GATE, job('fast', None)], [GATE, job('fast')]
        self.assertEqual(self.watch([running, OSError('down'), running, done]), (True, 3 * watch_jobs.POLL))

    def test_a_silent_api_or_an_endless_job_fails(self):
        result, after = self.watch([OSError('down')])
        self.assertFalse(result)
        self.assertLess(after, watch_jobs.SILENCE + 5)
        result, after = self.watch([[GATE, job('fast', None)]])
        self.assertFalse(result)
        self.assertGreater(after, watch_jobs.LIMIT)


if __name__ == '__main__':
    unittest.main()
