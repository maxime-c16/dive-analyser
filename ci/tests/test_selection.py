"""Regression checks for skipped coverage and a falsely green aggregate gate."""
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

CI = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('select_tiers', CI / 'select-tiers.py')
selection = importlib.util.module_from_spec(spec)
spec.loader.exec_module(selection)


class SelectionTests(unittest.TestCase):
    def test_frontend_and_release_note_do_not_run_backend_or_agent(self):
        self.assertEqual(selection.select(['frontend/src/pages/Library.tsx',
                                          'backend/release-notes/search.json']), ['fast', 'frontend', 'playback'])
        self.assertEqual(selection.select(['backend/release-notes/search.json']), ['fast'])
        # Only JSON catalog entries are documentation; executable files are code.
        self.assertIn('backend', selection.select(['backend/release-notes/script.py']))

    def test_unknown_and_ci_changes_run_every_check(self):
        for path in ['new-component/main.py', 'ci/gate.sh', '.github/workflows/ci.yml']:
            self.assertEqual(selection.select([path]), list(selection.ALL))

    def test_dependencies_and_proxies_build_images(self):
        for path in ['backend/requirements.txt', 'frontend/package-lock.json',
                     'frontend/package.json', 'docker-compose.yml', 'nginx/conf.d/default.conf',
                     'ops/tailscale/nginx.conf']:
            self.assertIn('images', selection.select([path]), path)
        self.assertIn('postgres', selection.select(['backend/app/api/v1/users.py']))
        self.assertEqual(selection.select(['mac-agent/src/agent.py']), ['fast', 'agent'])

    def test_bad_diff_fails_closed(self):
        run = subprocess.run(['python3', str(CI / 'select-tiers.py'), '--base', 'invalid-base',
                              '--head', 'invalid-head'], capture_output=True, text=True, check=True)
        self.assertEqual(run.stdout.split(), list(selection.ALL))

    def test_complete_diff_keeps_earlier_commits_and_deleted_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = Repository(tmp)
            repo.write('backend/name with spaces.py', 'legacy')
            base = repo.commit('base')
            (repo.root / 'backend/name with spaces.py').unlink()
            repo.commit('delete backend module')
            repo.write('README.md', 'docs tip')
            repo.commit('docs')
            self.assertEqual(repo.select('--base', base, '--head', 'HEAD').split(), ['fast', 'backend', 'postgres'])

    def test_cross_surface_rename_checks_both_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
            env.update(GIT_AUTHOR_NAME='CI test', GIT_AUTHOR_EMAIL='ci@example.invalid',
                       GIT_COMMITTER_NAME='CI test', GIT_COMMITTER_EMAIL='ci@example.invalid')

            def git(*args):
                return subprocess.check_output(['git', *args], cwd=root, env=env, text=True)

            git('init', '-q')
            git('config', 'diff.renames', 'true')
            (root / 'backend').mkdir()
            (root / 'frontend').mkdir()
            (root / 'backend/café file.py').write_text('pass\n')
            git('add', '.')
            git('commit', '-qm', 'base')
            git('mv', 'backend/café file.py', 'frontend/café file.py')
            git('commit', '-qm', 'move source')

            tiers = subprocess.check_output(
                ['python3', str(CI / 'select-tiers.py'), '--base', 'HEAD^', '--head', 'HEAD'],
                cwd=root, env=env, text=True,
            ).split()
            self.assertEqual(tiers, ['fast', 'frontend', 'playback', 'backend', 'postgres'])



class Repository:
    """A throwaway repository, isolated from the hook's Git variables."""

    def __init__(self, path):
        self.root = Path(path)
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'GITHUB_'))}
        self.env.update(GIT_AUTHOR_NAME='CI test', GIT_AUTHOR_EMAIL='ci@example.invalid',
                        GIT_COMMITTER_NAME='CI test', GIT_COMMITTER_EMAIL='ci@example.invalid')
        self.git('init', '-q', '-b', 'master')

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root, env=self.env, text=True).strip()

    def write(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def commit(self, message):
        self.git('add', '-A')
        self.git('commit', '-qm', message)
        return self.git('rev-parse', 'HEAD')

    def select(self, *args, **env):
        return subprocess.check_output(['python3', str(CI / 'select-tiers.py'), *args],
                                       cwd=self.root, env={**self.env, **env}, text=True)

    def job(self, *tiers, event='pull_request'):
        output = self.root.parent / 'outputs'
        output.write_text('')
        self.select('--job', *tiers, GITHUB_EVENT_NAME=event, GITHUB_OUTPUT=str(output))
        return dict(line.split('=', 1) for line in output.read_text().splitlines())


class HostedJobTests(unittest.TestCase):
    """Each hosted job decides alone whether the pull request concerns it."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        (Path(temporary.name) / 'repo').mkdir()
        self.repo = Repository(Path(temporary.name) / 'repo')
        self.repo.write('backend/app.py', 'one')
        self.repo.write('frontend/app.ts', 'one')
        self.repo.commit('base')

    def merge(self, *paths):
        """What GitHub checks out: the branch merged into a master that moved on."""
        self.repo.git('checkout', '-qb', 'branch')
        for number, path in enumerate(paths):
            self.repo.write(path, 'changed')
            self.repo.commit(f'change {number}')
        self.repo.git('checkout', '-q', 'master')
        self.repo.write('mac-agent/unrelated.py', 'merged meanwhile')
        self.repo.commit('someone else')
        self.repo.git('merge', '-q', '--no-ff', '-m', 'merge', 'branch')

    def running(self, **options):
        return set(self.repo.job(*selection.TOOLS, **options)['run'].split())

    def test_only_the_jobs_the_branch_concerns_run(self):
        # Every commit of the branch counts, and nothing that master gained.
        self.merge('frontend/app.ts', 'docs/tip.md')
        self.assertEqual(self.running(), {'fast', 'frontend', 'bundle', 'playback'})

    def test_docs_only_run_the_static_guards(self):
        self.merge('docs/tip.md')
        self.assertEqual(self.repo.job('fast', 'agent'), {'run': 'fast', 'tools': 'python'})
        self.assertEqual(self.repo.job('backend'), {'run': '', 'tools': ''})

    def test_a_push_to_master_runs_everything(self):
        self.merge('docs/tip.md')
        self.assertEqual(self.running(event='push'), set(selection.TOOLS))

    def test_an_unexpected_checkout_runs_everything(self):
        self.repo.write('docs/tip.md', 'not a merge commit')
        self.repo.commit('tip')
        self.assertEqual(self.running(), set(selection.TOOLS))


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        import yaml
        self.jobs = yaml.safe_load((CI.parent / '.github/workflows/ci.yml').read_text())['jobs']
        self.matrix = self.jobs['tests']['strategy']['matrix']['include']

    def test_every_tier_has_all_its_parts(self):
        self.assertEqual({tier for entry in self.matrix for tier in entry['tier'].split()}, set(selection.TOOLS))
        for tier in selection.TOOLS:
            parts = [entry.get('part') for entry in self.matrix if tier in entry['tier'].split()]
            if tier == 'images':
                self.assertEqual(sorted(parts), ['backend', 'frontend'])
            elif len(parts) == 1:
                self.assertEqual(parts, [None], tier)
            else:
                self.assertEqual(parts, [f'{n}/{len(parts)}' for n in range(1, len(parts) + 1)], tier)

    def test_all_jobs_fit_in_the_runners_github_gives_at_once(self):
        self.assertLessEqual(len(self.matrix), 20)
        self.assertLessEqual(sum('macos' in entry.get('os', '') for entry in self.matrix), 5)

    def test_only_an_unneeded_job_may_skip_its_tier(self):
        steps = [step for step in self.jobs['tests']['steps'] if 'ci/gate.sh' in step.get('run', '')]
        self.assertEqual([step['if'] for step in steps], ['steps.select.outputs.run'])
        for step in self.jobs['tests']['steps']:
            self.assertNotIn('continue-on-error', step)
        self.assertNotIn('if', self.jobs['tests'])

    def test_gate_accepts_nothing_but_success(self):
        # Exercise the shell shipped in the workflow.
        job = self.jobs['gate']
        self.assertEqual(job['if'], 'always()')
        self.assertEqual(job['needs'], 'tests')
        for result in ('success', 'failure', 'cancelled', 'skipped', ''):
            run = subprocess.run(['bash', '-e', '-c', job['steps'][0]['run']], env=dict(os.environ, TESTS=result))
            self.assertEqual(run.returncode == 0, result == 'success', result)


class TierInvocationTests(unittest.TestCase):
    def test_hosted_tier_omits_fast_and_local_command_keeps_it(self):
        # Execute the real argument dispatcher with stubbed expensive tiers.
        # This exercises the CLI boundary without installing application packages.
        source = (CI / 'gate.sh').read_text()
        main = source[source.index('main() {'):source.rindex('\nmain "$@"')]
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ, DIVE_CI_CACHE=tmp)
            script = '''
source "$1/lib.sh"
flock() { return 0; }
nproc() { echo 2; }
tier_fast() { echo FAST_SENTINEL; }
tier_backend() { echo BACKEND_SENTINEL; }
''' + main + '\nmain "${@:2}"\n'
            for args, expected in [(['--tier', 'backend'], ['BACKEND_SENTINEL']),
                                   (['--tier', 'fast', 'backend'], ['FAST_SENTINEL', 'BACKEND_SENTINEL']),
                                   (['backend'], ['FAST_SENTINEL', 'BACKEND_SENTINEL'])]:
                run = subprocess.run(['bash', '-c', script, '_', str(CI), *args],
                                     env=env, capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual([l for l in run.stdout.splitlines() if l.endswith('_SENTINEL')], expected)
            for args in [['--tier'], ['--tier', 'all'], ['--tier', 'backend', 'nonsense']]:
                run = subprocess.run(['bash', '-c', script, '_', str(CI), *args],
                                     env=env, capture_output=True, text=True)
                self.assertNotEqual(run.returncode, 0)
