"""Auto-deploy: a version that keeps failing stops, logs why, and never blocks the next one."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
SHIP = '''#!/bin/bash
echo "$3" >>"$T/deploys"
cat "$T/output" 2>/dev/null
rc=$(cat "$T/rc")
[ "$rc" -eq 0 ] && git checkout --quiet --detach "$3"
exit "$rc"
'''


class AutoDeployTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.t = Path(temp.name)
        self.live, self.origin = self.t / 'live', self.t / 'origin'
        self.env = {**os.environ, 'HOME': str(self.t), 'T': str(self.t), 'DIVE_LIVE_DIR': str(self.live),
                    'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@t',
                    'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@t'}
        self.env.pop('DIVE_CD_WINDOW', None)
        self.git('init', '--quiet', '-b', 'master', str(self.origin), cwd=self.t)
        self.release('v1.0.0')
        self.git('clone', '--quiet', str(self.origin), str(self.live), cwd=self.t)
        ship = self.live / 'ci' / 'ship.sh'
        ship.parent.mkdir()
        ship.write_text(SHIP)
        ship.chmod(0o755)

    def git(self, *args, cwd=None):
        return subprocess.run(['git', *args], cwd=cwd or self.origin, env=self.env, check=True,
                              capture_output=True, text=True).stdout.strip()

    def release(self, tag):
        self.git('commit', '--quiet', '--allow-empty', '-m', f'change for {tag}')
        self.git('tag', tag)
        return self.git('rev-parse', 'HEAD')

    def tick(self, rc=0, output=''):
        (self.t / 'rc').write_text(str(rc))
        (self.t / 'output').write_text(output)
        result = subprocess.run(['bash', str(ROOT / 'ops' / 'auto-deploy.sh')], env=self.env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def deploys(self):
        path = self.t / 'deploys'
        return path.read_text().split() if path.exists() else []

    def log(self):
        return (self.t / '.cache/dive-ci/auto-deploy.log').read_text().splitlines()

    def test_a_failing_version_stops_after_two_attempts_and_logs_the_reason(self):
        bad = self.release('v1.0.1')
        for _ in range(6):
            self.tick(1, '\x1b[31m  ✗ gate failed — not deploying\x1b[0m\n')
        self.assertEqual(self.deploys(), [bad, bad])
        self.assertIn(f'gave up on {bad[:7]} after 2 failures', self.log()[-1])
        self.assertTrue(self.log()[-1].endswith(' ✗ gate failed — not deploying'), self.log())
        # The crontab line sleeps 9 min while this is the last line.
        self.assertNotIn('deploy finished', self.log()[-1])

    def test_the_next_version_deploys_and_clears_the_count(self):
        self.release('v1.0.1')
        for _ in range(3):
            self.tick(1)
        fixed = self.release('v1.0.2')
        self.tick(1)
        self.tick(0)
        self.tick(0)  # nothing left to do
        self.assertEqual(self.deploys()[2:], [fixed, fixed])
        self.assertFalse((self.t / '.cache/dive-ci/auto-deploy.failures').exists())

    def test_a_busy_server_is_not_a_failure(self):
        sha = self.release('v1.0.1')
        for _ in range(4):
            self.tick(3, '✗ another deploy holds /x/deploy.lock (remove it if stale)\n')
        self.assertEqual(self.deploys(), [sha] * 4)


if __name__ == '__main__':
    unittest.main()
