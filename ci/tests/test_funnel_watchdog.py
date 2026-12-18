"""Funnel watchdog: one Telegram message per outage, staging yields; no network.

Runs ops/funnel-watchdog.sh with stub curl/docker/tailscale/systemctl/date on
PATH and a fake clock, one call per 5-minute timer tick.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
WATCHDOG = ROOT / 'ops' / 'funnel-watchdog.sh'

STUBS = {
    'curl': r'''#!/bin/bash
args="$*"
case "$args" in
  *--doh-url*) printf '%s' "$(cat "$T/probe")" ;;
  *controlplane.tailscale.com*) [[ -f "$T/offline" ]] && exit 7 ;;
  *api.telegram.org*)
    for a in "$@"; do case "$a" in text=*) printf '%s\n' "${a#text=}" >>"$T/messages" ;; esac; done ;;
esac
exit 0
''',
    'docker': r'''#!/bin/bash
echo "docker $*" >>"$T/calls"
case "$1" in
  ps) cat "$T/staging" 2>/dev/null ;;
  stop) [[ -f "$T/stop_fails" ]] && exit 1; rm -f "$T/staging" ;;
esac
''',
    'tailscale': '#!/bin/bash\necho "tailscale $*" >>"$T/calls"\n',
    'systemctl': '#!/bin/bash\necho "systemctl $*" >>"$T/calls"\n',
    'sleep': '#!/bin/bash\n',
    'flock': '#!/bin/bash\n',
    # GNU timeout options are skipped, then the command runs.
    'timeout': '#!/bin/bash\nwhile [[ "$1" == -* ]]; do shift; done; shift; exec "$@"\n',
    'date': r'''#!/bin/bash
case "$1" in
  +%s) cat "$T/now" ;;
  -d) t=${2#@}; printf '%02d:%02d\n' $(((t / 3600) % 24)) $(((t / 60) % 60)) ;;
  *) printf '00:00\n' ;;
esac
''',
}


class FunnelWatchdogTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.t = Path(temp.name)
        bin_dir = self.t / 'bin'
        bin_dir.mkdir()
        for name, body in STUBS.items():
            (bin_dir / name).write_text(body)
            (bin_dir / name).chmod(0o755)
        self.env = {**os.environ, 'PATH': f'{bin_dir}:{os.environ["PATH"]}', 'T': str(self.t),
                    'STATE_DIR': str(self.t / 'state'),
                    'TELEGRAM_BOT_TOKEN': 'x', 'TELEGRAM_CHAT_ID': '1'}
        self.now = 17 * 3600  # 17:00

    def tick(self, up):
        (self.t / 'probe').write_text('200' if up else '000')
        (self.t / 'now').write_text(str(self.now))
        result = subprocess.run(['bash', str(WATCHDOG)], env=self.env, capture_output=True,
                                text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.now += 300

    def messages(self):
        path = self.t / 'messages'
        return path.read_text().splitlines() if path.exists() else []

    def calls(self):
        path = self.t / 'calls'
        return path.read_text() if path.exists() else ''

    def test_flapping_server_sends_one_down_and_one_back_message(self):
        # 2026-12-18 shape: down, repaired, up 5-10 min, down again, several times.
        for _ in range(4):
            self.tick(False)
            self.tick(False)
            self.tick(True)
            self.tick(True)
        self.assertEqual(len(self.messages()), 1, self.messages())
        self.assertIn('down since 17:00', self.messages()[0])
        self.assertGreaterEqual(self.calls().count('tailscale funnel --bg'), 4)

        for _ in range(3):  # stable for 15 min (the countdown started one tick earlier)
            self.tick(True)
        messages = self.messages()
        self.assertEqual(len(messages), 2, messages)
        self.assertIn('public again since 18:10', messages[1])
        self.assertIn('outage from 17:00', messages[1])
        self.assertIn('4 automatic repair(s)', messages[1])

        for _ in range(3):  # a later healthy period stays quiet
            self.tick(True)
        self.assertEqual(len(self.messages()), 2)

    def test_single_failed_probe_is_silent(self):
        self.tick(False)
        self.tick(True)
        for _ in range(4):
            self.tick(True)
        self.assertEqual(self.messages(), [])
        self.assertNotIn('tailscale', self.calls())

    def test_long_outage_escalates_without_extra_messages(self):
        for _ in range(10):
            self.tick(False)
        self.assertEqual(len(self.messages()), 1, self.messages())
        self.assertIn('systemctl restart tailscaled', self.calls())

    def test_staging_stack_is_stopped_while_production_is_down(self):
        (self.t / 'staging').write_text('abc123\ndef456\n')
        self.tick(False)
        self.assertNotIn('docker stop', self.calls())  # one failed probe is not an outage
        self.tick(False)
        self.assertIn('docker stop -t 20 abc123 def456', self.calls())
        for _ in range(4):
            self.tick(True)
        self.assertIn('staging stack was stopped', self.messages()[-1])
        self.assertEqual(len(self.messages()), 2)

    def test_failed_staging_stop_is_not_reported_as_stopped(self):
        (self.t / 'staging').write_text('abc123\n')
        (self.t / 'stop_fails').write_text('')
        self.tick(False)
        self.tick(False)
        self.assertIn('docker stop', self.calls())
        for _ in range(4):
            self.tick(True)
        self.assertEqual(len(self.messages()), 2, self.messages())
        self.assertNotIn('staging', self.messages()[-1])

    def test_later_failed_stop_clears_an_earlier_successful_one(self):
        (self.t / 'staging').write_text('abc123\n')
        self.tick(False)
        self.tick(False)  # stopped
        (self.t / 'staging').write_text('abc123\n')  # someone restarts staging mid-outage
        (self.t / 'stop_fails').write_text('')
        self.tick(False)
        for _ in range(4):
            self.tick(True)
        self.assertEqual(len(self.messages()), 2, self.messages())
        self.assertNotIn('staging', self.messages()[-1])

    def test_staging_yields_even_when_the_internet_check_fails(self):
        (self.t / 'staging').write_text('abc123\n')
        (self.t / 'offline').write_text('')
        self.tick(False)
        self.assertNotIn('docker stop', self.calls())
        self.tick(False)
        self.assertIn('docker stop -t 20 abc123', self.calls())

    def test_failed_probe_without_internet_restarts_the_stable_countdown(self):
        self.tick(False)
        self.tick(False)  # outage open
        self.tick(True)  # countdown starts
        (self.t / 'offline').write_text('')
        for _ in range(4):
            self.tick(False)  # 20 min with no internet
        (self.t / 'offline').unlink()
        self.tick(True)  # countdown restarts here, not from the stale start
        recovered = [m for m in self.messages() if 'public again' in m]
        self.assertEqual(recovered, [], self.messages())
        for _ in range(3):
            self.tick(True)
        self.assertEqual(len([m for m in self.messages() if 'public again' in m]), 1, self.messages())


if __name__ == '__main__':
    unittest.main()
