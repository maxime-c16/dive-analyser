"""Triage alarm: one message per problem, resent until Telegram takes it."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
STUBS = {
    'bin/docker': '#!/bin/bash\n[ -f "$T/broken" ] && exit 1\ncat "$T/found"\n',
    'bin/timeout': '#!/bin/bash\nshift; exec "$@"\n',
    'ops/notify.sh': '#!/bin/bash\n[ -f "$T/offline" ] && exit 1\necho "$1" >>"$T/messages"\n',
}
MISSING = 'previews\t133 clips to review have no preview\n'
STALLS = 'stalls\t7 of the 40 clips stalled\n'


class TriageHealthCronTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.t = Path(temp.name)
        for name, body in STUBS.items():
            path = self.t / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(body)
            path.chmod(0o755)
        shutil.copy(ROOT / 'ops' / 'triage-health.sh', self.t / 'ops')
        self.env = {**os.environ, 'HOME': str(self.t), 'T': str(self.t),
                    'PATH': f"{self.t / 'bin'}:{os.environ['PATH']}"}

    def tick(self, found=''):
        (self.t / 'found').write_text(found)
        result = subprocess.run(['bash', str(self.t / 'ops/triage-health.sh')], env=self.env,
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def messages(self):
        path = self.t / 'messages'
        return path.read_text().splitlines() if path.exists() else []

    def test_healthy_is_silent(self):
        self.tick()
        self.assertEqual(self.messages(), [])

    def test_one_message_when_it_starts_and_one_when_previews_are_back(self):
        for found in (MISSING, MISSING, MISSING + STALLS, '', ''):
            self.tick(found)
        self.assertEqual([m.split(': ')[1][:12] for m in self.messages()],
                         ['133 clips to', '7 of the 40 ', 'the missing '])

    def test_a_message_telegram_did_not_take_is_sent_again(self):
        (self.t / 'offline').touch()
        self.tick(MISSING)
        (self.t / 'offline').unlink()
        self.tick(MISSING)
        self.assertEqual(len(self.messages()), 1)

    def test_a_check_that_keeps_failing_is_reported_once(self):
        (self.t / 'broken').touch()
        self.tick()
        self.tick()
        self.assertEqual(self.messages(), [])  # a deploy costs a check or two
        self.tick()
        self.tick()
        self.assertEqual(len(self.messages()), 1)
        self.assertIn('failed 3 times', self.messages()[0])


if __name__ == '__main__':
    unittest.main()
