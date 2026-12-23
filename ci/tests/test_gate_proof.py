"""A deploy may skip the server gate only on an identical tree with a green GitHub gate."""
import importlib.util
from pathlib import Path
import unittest

CI = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('gate_proof', CI / 'gate-proof.py')
gate_proof = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gate_proof)

MERGE, HEAD, TREE = 'm' * 40, 'h' * 40, 't' * 40


def run(sha, conclusion='success', name='gate', app='github-actions', status='completed'):
    return {'head_sha': sha, 'name': name, 'status': status, 'conclusion': conclusion, 'app': {'slug': app}}


def macs(sha, *conclusions, suite=1):
    """The playback checks of one CI run; None is one still running."""
    return [{**run(sha, conclusion, name=f'playback {number}/{len(conclusions)}',
                   status='completed' if conclusion else 'in_progress'), 'check_suite': {'id': suite}}
            for number, conclusion in enumerate(conclusions, 1)]


def green(sha):
    return [run(sha), *macs(sha, 'success', 'success')]


def fake_github(head_tree=TREE, head_runs=(), merge_runs=(), merged=True):
    def fetch(path):
        if path == f'commits/{MERGE}/pulls':
            return [{'number': 7, 'merged_at': '2026-10-21T00:00:00Z' if merged else None, 'head': {'sha': HEAD}}]
        if path == f'git/commits/{HEAD}':
            return {'tree': {'sha': head_tree}}
        if path.startswith(f'commits/{HEAD}/check-runs'):
            return {'check_runs': list(head_runs)}
        if path.startswith(f'commits/{MERGE}/check-runs'):
            return {'check_runs': list(merge_runs)}
        raise gate_proof.NoProof(f'unexpected {path}')
    return fetch


class GateProofTests(unittest.TestCase):
    def test_green_pr_head_with_identical_tree_is_proof(self):
        proof = gate_proof.find_proof(fake_github(head_runs=green(HEAD)), MERGE, TREE)
        self.assertIn('PR #7 head hhhhhhh', proof)

    def test_green_gate_on_the_commit_itself_is_proof(self):
        self.assertIn('commit', gate_proof.find_proof(fake_github(merge_runs=green(MERGE)), MERGE, TREE))

    def test_different_tree_is_not_proof(self):
        # A PR merged without being up to date with master: master's tree was never tested.
        with self.assertRaises(gate_proof.NoProof):
            gate_proof.find_proof(fake_github(head_tree='x' * 40, head_runs=green(HEAD)), MERGE, TREE)

    def test_failed_pending_foreign_or_other_checks_are_not_proof(self):
        player = macs(HEAD, 'success', 'success')
        for runs in ([run(HEAD, 'failure')], [run(HEAD, None, status='in_progress')],
                     [run(HEAD, app='some-other-app')], [run(HEAD, name='checks (frontend)')], [run(HEAD, 'skipped')],
                     [run('o' * 40)], []):
            with self.subTest(runs=runs), self.assertRaises(gate_proof.NoProof):
                gate_proof.find_proof(fake_github(head_runs=[*player, *runs]), MERGE, TREE)

    def refused(self, *player, **more):
        try:
            gate_proof.find_proof(fake_github(head_runs=[run(HEAD), *player], **more), MERGE, TREE)
        except gate_proof.PlayerNotProven:
            return True
        except gate_proof.NoProof:
            return False
        self.fail('this is a proof')

    def test_red_or_unfinished_player_specs_forbid_the_deploy(self):
        # `gate` is green without them, and the server's own gate cannot run them.
        for conclusion in ('failure', 'cancelled', 'skipped', None):
            self.assertTrue(self.refused(*macs(HEAD, 'success', conclusion)), conclusion)
        self.assertTrue(self.refused(*macs(HEAD, 'success', 'success')[:1]))  # one is missing
        # Halves of two runs do not make a green one.
        self.assertTrue(self.refused(*macs(HEAD, 'success', 'failure'), *macs(HEAD, 'failure', 'success', suite=2)))

    def test_a_commit_without_player_checks_is_left_to_the_server_gate(self):
        # Such as a rollback to a version from before these checks existed.
        self.assertFalse(self.refused())

    def test_the_commits_own_run_makes_up_for_a_red_pull_request(self):
        red = [run(HEAD), *macs(HEAD, 'failure')]
        self.assertIn('commit', gate_proof.find_proof(fake_github(head_runs=red, merge_runs=green(MERGE)), MERGE, TREE))
        # Player specs passed on this tree, only the gate is missing: the server can run that.
        self.assertFalse(self.refused(*macs(HEAD, 'failure'), merge_runs=macs(MERGE, 'success')))

    def test_unmerged_pr_head_is_ignored(self):
        with self.assertRaises(gate_proof.NoProof):
            gate_proof.find_proof(fake_github(head_runs=green(HEAD), merged=False), MERGE, TREE)

    def test_api_failure_is_not_proof(self):
        def down(path):
            raise gate_proof.NoProof('GitHub API down')
        with self.assertRaises(gate_proof.NoProof):
            gate_proof.find_proof(down, MERGE, TREE)

    def wait(self, ci_states, gate_after=True, limit=60):
        """Run with a CI run on the merge commit that goes through these states."""
        states, slept = list(ci_states), []

        def fetch(path):
            if path.startswith(f'actions/runs?head_sha={MERGE}'):
                return {'workflow_runs': [{'head_sha': MERGE, 'path': gate_proof.CI_WORKFLOW,
                                           'status': states.pop(0) if len(states) > 1 else states[0]}]}
            done = gate_after and len(slept) >= len(ci_states) - 1
            return fake_github(head_tree='x' * 40, merge_runs=green(MERGE) if done else [])(path)
        try:
            return gate_proof.wait_for_proof(fetch, MERGE, TREE, limit, sleep=slept.append), slept
        except gate_proof.NoProof:
            return None, slept

    def test_a_running_ci_is_waited_for(self):
        proof, slept = self.wait(['queued', 'in_progress', 'completed'])
        self.assertIn('commit', proof)
        self.assertEqual(len(slept), 2)

    def test_waiting_ends_with_the_run_or_at_the_limit_and_never_proves_anything(self):
        self.assertEqual(self.wait(['in_progress', 'completed'], gate_after=False), (None, [gate_proof.POLL]))
        self.assertEqual(self.wait(['in_progress'], gate_after=False), (None, [gate_proof.POLL] * 4))
        self.assertEqual(self.wait(['in_progress'], gate_after=False, limit=0), (None, []))


if __name__ == '__main__':
    unittest.main()
