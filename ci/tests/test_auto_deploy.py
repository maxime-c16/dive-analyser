"""Auto-deploy: a version that keeps failing stops, tells the operator once, and never blocks the next one."""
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
        for name, body in {'ci/ship.sh': SHIP, 'ops/notify.sh': '#!/bin/bash\n[ -f "$T/offline" ] && exit 1\nprintf "%s\\0" "$1" >>"$T/messages"\n'}.items():
            path = self.live / name
            path.parent.mkdir()
            path.write_text(body)
            path.chmod(0o755)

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

    def messages(self):
        path = self.t / 'messages'
        return path.read_text().split('\0')[:-1] if path.exists() else []

    def log(self):
        return (self.t / '.cache/dive-ci/auto-deploy.log').read_text().splitlines()

    def test_a_failing_version_stops_after_two_attempts_with_one_message(self):
        bad = self.release('v1.0.1')
        for _ in range(6):
            self.tick(1, '\x1b[31m  ✗ gate failed — not deploying\x1b[0m\n')
        self.assertEqual(self.deploys(), [bad, bad])
        self.assertEqual(len(self.messages()), 1)
        self.assertIn(bad[:7], self.messages()[0])
        self.assertIn('change for v1.0.1', self.messages()[0])
        self.assertTrue(self.messages()[0].endswith('\n✗ gate failed — not deploying'), self.messages())
        # The crontab line sleeps 9 min while this is the last line.
        self.assertNotIn('deploy finished', self.log()[-1])

    def test_the_next_version_deploys_and_a_recovery_is_reported(self):
        self.release('v1.0.1')
        for _ in range(3):
            self.tick(1)
        fixed = self.release('v1.0.2')
        self.tick(1)
        self.tick(0)
        self.tick(0)  # nothing left to do
        self.assertEqual(self.deploys()[2:], [fixed, fixed])
        self.assertEqual(len(self.messages()), 2)
        self.assertIn('is live after 1 failed attempt', self.messages()[1])
        self.assertFalse((self.t / '.cache/dive-ci/auto-deploy.failures').exists())

    def test_a_message_telegram_did_not_take_is_sent_later_without_deploying_again(self):
        bad = self.release('v1.0.1')
        (self.t / 'offline').touch()
        for _ in range(3):
            self.tick(1)
        self.assertEqual(self.messages(), [])
        (self.t / 'offline').unlink()
        self.tick(1)
        self.tick(1)
        self.assertEqual(self.deploys(), [bad, bad])
        self.assertEqual(len(self.messages()), 1)
        self.assertIn('failed to deploy 2 times', self.messages()[0])

    def test_a_busy_server_is_not_a_failure(self):
        sha = self.release('v1.0.1')
        for _ in range(4):
            self.tick(3, '✗ another deploy holds /x/deploy.lock (remove it if stale)\n')
        self.assertEqual(self.deploys(), [sha] * 4)
        self.assertEqual(self.messages(), [])

    def test_a_clean_deploy_is_silent(self):
        self.release('v1.0.1')
        self.tick(0)
        self.assertEqual(self.messages(), [])


class NotifyTests(unittest.TestCase):
    def run_notify(self, home, **env):
        stub = Path(home) / 'bin'
        stub.mkdir(exist_ok=True)
        (stub / 'curl').write_text('#!/bin/bash\nprintf "%s\\n" "$@" >"$HOME/args"; cat >"$HOME/stdin"\n')
        (stub / 'curl').chmod(0o755)
        return subprocess.run(['bash', str(ROOT / 'ops' / 'notify.sh'), 'hello & co'], capture_output=True, text=True,
                              env={'HOME': str(home), 'PATH': f"{stub}:{os.environ['PATH']}", **env})

    def test_the_token_stays_off_the_command_line(self):
        with tempfile.TemporaryDirectory() as home:
            config = Path(home) / 'alerts.env'
            config.write_text('TELEGRAM_BOT_TOKEN=sekret\nTELEGRAM_CHAT_ID=42\n')
            result = self.run_notify(home, DIVE_ALERTS_ENV=str(config))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertNotIn('sekret', (Path(home) / 'args').read_text())
            self.assertIn('botsekret/', (Path(home) / 'stdin').read_text())
            self.assertIn('text=hello & co', (Path(home) / 'args').read_text())

    def test_missing_configuration_is_an_error(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertEqual(self.run_notify(home).returncode, 1)


if __name__ == '__main__':
    unittest.main()
