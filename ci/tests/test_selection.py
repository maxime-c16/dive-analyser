"""Regression checks for skipped coverage and a falsely green aggregate gate."""
import importlib.util
import os
from pathlib import Path
import shutil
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
                                          'backend/release-notes/search.json']), ['fast', 'frontend'])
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

    def test_player_specs_run_for_everything_the_player_is_made_of(self):
        def needed(*paths, **options):
            return 'playback' in selection.select(paths, **options)
        for path in ['frontend/src/components/clip-viewer/ClipViewer.tsx', 'frontend/src/utils/playbackPolicy.ts',
                     'frontend/src/components/clip-viewer/clipViewer.css', 'frontend/src/index.css',
                     'frontend/src/contexts/AuthContext.tsx', 'frontend/package-lock.json', 'frontend/vite.config.ts',
                     'frontend/tailwind.config.js', 'frontend/public/anything.png', 'frontend/new-file',
                     'frontend/playwright.playback.config.ts', 'frontend/e2e/tests/progressivePlayback.spec.ts']:
            self.assertTrue(needed(path), path)
        for path in ['frontend/src/pages/ClipTriage.tsx', 'frontend/src/utils/playbackPolicy.test.ts',
                     'backend/app/main.py', 'docs/README.md']:
            self.assertFalse(needed(path), path)
        self.assertTrue(needed('frontend/src/pages/ClipTriage.tsx', 'frontend/src/index.css'))
        # Only a string the specs look for matters, and they run in English.
        self.assertFalse(needed('frontend/src/i18n/locales/fr.ts'))
        words = 'frontend/src/i18n/locales/en.ts'
        self.assertTrue(needed(words))
        self.assertTrue(needed(words, reworded=lambda path: True))
        self.assertFalse(needed(words, reworded=lambda path: False))

    def test_unreadable_player_sources_select_the_player_specs(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            page = root / selection.PLAYER_PAGE
            elsewhere = ['frontend/src/other.ts']
            self.assertTrue(selection.player_needs(elsewhere, root))  # no page
            page.parent.mkdir(parents=True)
            page.write_text("import { a } from '../../src/a'\nconst b = import('../../src/b')\nimport React from 'react'\n")
            (root / 'frontend/src').mkdir()
            (root / 'frontend/src/a.ts').write_text("export { c } from './c'\nimport './a.css'\n")
            (root / 'frontend/src/a.css').write_text("@import './d.css';\n@import url(\"./e.css\");\n")
            (root / 'frontend/src/d.css').write_text('')
            (root / 'frontend/src/e.css').write_text('')
            (root / 'frontend/src/b.tsx').write_text('')
            self.assertTrue(selection.player_needs(elsewhere, root))  # c is missing
            (root / 'frontend/src/c').mkdir()
            (root / 'frontend/src/c/index.ts').write_text('')
            self.assertFalse(selection.player_needs(elsewhere, root))
            for name in ('a.ts', 'a.css', 'b.tsx', 'c/index.ts', 'd.css', 'e.css'):
                self.assertTrue(selection.player_needs([f'frontend/src/{name}'], root), name)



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
        self.assertEqual(self.running(), {'fast', 'frontend', 'bundle', 'page', 'playback'})

    def test_only_reworded_strings_need_the_player_specs(self):
        shutil.copytree(CI, self.repo.root / 'ci', ignore=shutil.ignore_patterns('__pycache__'))
        words = 'frontend/src/i18n/locales/en.ts'
        self.repo.write(selection.PLAYER_PAGE, "import '../../src/i18n/locales/en'\n")
        self.repo.write(words, "mute: 'Mute video'\nother: 'Other'\n")
        self.repo.write(selection.PLAYER_SPECS[0], "getByRole('button', { name: 'Mute video' })\n")
        self.repo.write(selection.PLAYER_SPECS[1], '')
        self.repo.commit('strings')
        script = str(self.repo.root / 'ci/select-tiers.py')
        for text, expected in [("mute: 'Mute video'\nother: 'Reworded'\n", 'fast frontend'),
                               ("mute: 'Silence'\nother: 'Reworded'\n", 'fast frontend playback')]:
            self.repo.write(words, text)
            self.repo.commit(text)
            tiers = subprocess.check_output(['python3', script, '--base', 'HEAD^', '--head', 'HEAD'],
                                            cwd=self.repo.root, env=self.repo.env, text=True).strip()
            self.assertEqual(tiers, expected)

    def test_docs_only_run_the_static_guards(self):
        self.merge('docs/tip.md')
        self.assertEqual(self.repo.job('fast', 'agent'), {'run': 'fast', 'tools': 'python'})
        self.assertEqual(self.repo.job('backend'), {'run': '', 'tools': ''})

    def test_player_specs_that_passed_are_not_repeated_in_a_pull_request(self):
        self.merge('frontend/app.ts')
        self.repo.env['PLAYER_PASSED'] = 'true'
        self.assertEqual(self.running(), {'fast', 'frontend', 'bundle'})
        self.assertEqual(self.running(event='push'), set(selection.TOOLS))
        self.repo.env['PLAYER_PASSED'] = ''
        self.assertIn('playback', self.running())

    def test_the_player_fingerprint_follows_what_the_specs_test(self):
        for name, text in [(selection.PLAYER_PAGE, "import '../../src/player'\n"), ('frontend/src/player.ts', ''),
                           ('frontend/src/other.ts', ''), ('ci/gate.sh', '')]:
            self.repo.write(name, text)
        self.repo.commit('player')
        keys = [selection.player_key(self.repo.root)]
        self.repo.write('frontend/src/other.ts', 'changed')
        self.repo.commit('elsewhere')
        self.assertEqual(selection.player_key(self.repo.root), keys[0])
        for name in ('frontend/src/player.ts', 'ci/gate.sh', selection.PLAYER_PAGE):
            self.repo.write(name, '// changed')
            self.repo.commit(name)
            keys.append(selection.player_key(self.repo.root))
        self.assertEqual(len(set(keys)), 4)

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
        self.matrix = [entry for job in ('tests', 'playback') for entry in self.entries(job)]

    def entries(self, job):
        return [{'tier': job, **entry} for entry in self.jobs[job]['strategy']['matrix']['include']]

    def test_every_tier_has_all_its_parts(self):
        tiers = {tier for entry in self.matrix for tier in entry['tier'].split()}
        self.assertEqual(tiers, set(selection.TOOLS) - {'page'})
        for tier in tiers:
            parts = [entry.get('part') for entry in self.matrix if tier in entry['tier'].split()]
            if tier == 'images':
                self.assertEqual(sorted(parts), ['backend', 'frontend'])
            elif len(parts) == 1:
                self.assertEqual(parts, [None], tier)
            else:
                self.assertEqual(parts, [f'{n}/{len(parts)}' for n in range(1, len(parts) + 1)], tier)

    def test_all_jobs_fit_in_the_runners_github_gives_at_once(self):
        self.assertLessEqual(len(self.matrix) + 1, 20)
        self.assertLessEqual(sum('macos' in entry.get('os', '') for entry in self.matrix), 5)

    def test_only_an_unneeded_job_may_skip_its_tier(self):
        ways = {(job, step['run'].split('--tier ')[1]): step.get('if')
                for job in ('tests', 'playback') for step in self.jobs[job]['steps'] if 'ci/gate.sh' in step.get('run', '')}
        self.assertEqual(ways, {('tests', '${{ steps.select.outputs.run }}'): 'steps.select.outputs.run',
                                ('tests', 'page'): 'steps.page.outputs.run',
                                ('playback', 'playback'): 'steps.select.outputs.run'})
        for name, job in self.jobs.items():
            for key in ('if', 'needs', 'continue-on-error'):  # each would let a job go missing or start late
                self.assertNotIn(key, job, name)
            for step in job['steps']:
                self.assertNotIn('continue-on-error', step)

    def test_the_gate_watches_every_job(self):
        self.assertEqual(set(self.jobs), {'tests', 'playback', 'gate'})
        watch = self.jobs['gate']['steps'][-1]
        self.assertEqual(watch['run'], 'python3 ci/watch-jobs.py')
        self.assertEqual(watch['env']['JOBS'], len(self.matrix) + 1)
        # The names it tells apart, and ci/gate-proof.py looks for.
        self.assertEqual(self.jobs['playback']['name'], 'playback ${{ matrix.part }}')
        self.assertNotIn('name', self.jobs['gate'])
        self.assertFalse([entry for entry in self.entries('tests') if entry['tier'].startswith('playback')])

    def test_a_mac_only_remembers_the_part_it_ran_and_passed(self):
        steps = self.jobs['playback']['steps']
        run = next(i for i, step in enumerate(steps) if step.get('run') == 'ci/gate.sh --tier playback')
        self.assertFalse([step for step in steps[:run] if 'cache/save' in step.get('uses', '')])
        restore, save = [step for step in steps if (step.get('with') or {}).get('path') == 'player-passed']
        self.assertEqual(save['if'], 'steps.select.outputs.run')  # and only when all steps before it succeeded
        self.assertEqual(save['with']['key'], restore['with']['key'])
        self.assertTrue(save['with']['key'].endswith('-${{ strategy.job-index }}'))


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
