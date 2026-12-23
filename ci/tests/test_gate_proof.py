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
        proof = gate_proof.find_proof(fake_github(head_runs=[run(HEAD)]), MERGE, TREE)
        self.assertIn('PR #7 head hhhhhhh', proof)

    def test_green_gate_on_the_commit_itself_is_proof(self):
        self.assertIn('commit', gate_proof.find_proof(fake_github(merge_runs=[run(MERGE)]), MERGE, TREE))

    def test_different_tree_is_not_proof(self):
        # A PR merged without being up to date with master: master's tree was never tested.
        with self.assertRaises(gate_proof.NoProof):
            gate_proof.find_proof(fake_github(head_tree='x' * 40, head_runs=[run(HEAD)]), MERGE, TREE)

    def test_failed_pending_foreign_or_other_checks_are_not_proof(self):
        for runs in ([run(HEAD, 'failure')], [run(HEAD, None, status='in_progress')],
                     [run(HEAD, app='some-other-app')], [run(HEAD, name='checks (frontend)')], [run(HEAD, 'skipped')],
                     [run('o' * 40)], []):
            with self.subTest(runs=runs), self.assertRaises(gate_proof.NoProof):
                gate_proof.find_proof(fake_github(head_runs=runs), MERGE, TREE)

    def test_unmerged_pr_head_is_ignored(self):
        with self.assertRaises(gate_proof.NoProof):
            gate_proof.find_proof(fake_github(head_runs=[run(HEAD)], merged=False), MERGE, TREE)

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
            return fake_github(head_tree='x' * 40, merge_runs=[run(MERGE)] if done else [])(path)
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
