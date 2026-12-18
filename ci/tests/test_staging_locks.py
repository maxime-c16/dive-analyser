"""Staging must never remove a lock it does not own; stdlib only.

Drives the server script embedded in ci/staging.sh through its `__server`
test hook, with HOME pointed at a temp dir. Nothing here reaches docker: the
`up` runs stop at the memory guard, right after the locks are taken.
"""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
STAGING = ROOT / 'ci' / 'staging.sh'


def proc_start(pid):
    out = subprocess.run(['ps', '-o', 'lstart=', '-p', str(pid)], capture_output=True, text=True,
                         env={**os.environ, 'LC_ALL': 'C'}).stdout
    return ' '.join(out.split())


def boot_id():
    try:
        return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except OSError:
        return ''


class StagingLockTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        self.state = self.home / '.cache' / 'dive-ci'
        self.state.mkdir(parents=True)
        self.stage = self.home / 'dive-staging'
        self.slock = self.state / 'staging.lock'
        self.dlock = self.state / 'deploy.lock'
        # Host pressure as /proc/pressure shows it; empty = calm host.
        self.psi = self.home / 'psi'
        self.psi.mkdir()

    def server(self, *args, **env):
        return subprocess.run(
            ['bash', str(STAGING), '__server', *args], capture_output=True, text=True, timeout=60,
            env={**os.environ, 'HOME': str(self.home), 'DIVE_STAGING_ROOT': str(self.stage),
                 'DIVE_STAGING_GIT_ROOT': str(ROOT), 'DIVE_STAGING_PSI_DIR': str(self.psi), **env})

    def stream(self, run):
        """What the client streams before `up`: staged code and trusted config."""
        incoming = self.stage / 'incoming' / run
        (incoming / 'src' / 'backend').mkdir(parents=True)
        for name in ('docker-compose.staging.yml', 'nginx/staging.conf', 'ci/lib.sh'):
            target = incoming / 'trusted' / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text((ROOT / name).read_text())
        return incoming

    def up(self, run):
        # An unreachable memory floor stops the run just after it locked.
        return self.server('up', 'a' * 40, 'aaaaaaa', 'none', '0', '0', '0', 'loopback', run,
                           DIVE_STAGING_MIN_AVAIL_KB='999999999999')

    def hold(self, alive, tag_deploy=True):
        """Locks as a staging run leaves them, owned by a live or dead process."""
        proc = subprocess.Popen(['sleep', '60'])
        self.addCleanup(lambda: (proc.kill(), proc.wait()))
        token = f'run.{proc.pid}.1.1'
        self.slock.mkdir()
        (self.slock / token).write_text(f'{proc.pid}\n{proc_start(proc.pid)}\n{boot_id()}\nup test\n')
        self.dlock.mkdir(exist_ok=True)
        if tag_deploy:
            (self.dlock / token).write_text('')
        if not alive:
            proc.kill()
            proc.wait()
        return token

    def test_up_releases_its_own_locks_and_run_directory(self):
        incoming = self.stream('run-1')
        result = self.up('run-1')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('MemAvailable', result.stdout)
        self.assertFalse(self.slock.exists())
        self.assertFalse(self.dlock.exists())
        self.assertFalse(incoming.exists())

    def test_up_leaves_a_production_deploy_lock_alone(self):
        self.dlock.mkdir()   # ci/ship.sh: a bare mkdir
        self.stream('run-1')
        result = self.up('run-1')
        self.assertEqual(result.returncode, 3)
        self.assertIn('production deploy holds', result.stdout)
        self.assertTrue(self.dlock.is_dir())
        self.assertFalse(self.slock.exists())

    def test_live_run_keeps_its_locks(self):
        token = self.hold(alive=True)
        self.assertEqual(self.server('unlock').returncode, 3)
        self.stream('run-2')
        result = self.up('run-2')
        self.assertEqual(result.returncode, 3)
        self.assertIn('another staging run holds', result.stdout)
        self.assertEqual(self.server('precheck').returncode, 3)
        self.assertTrue((self.slock / token).is_file())
        self.assertTrue((self.dlock / token).is_file())

    def test_dead_run_is_reaped(self):
        self.hold(alive=False)
        result = self.server('unlock')
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertFalse(self.slock.exists())
        self.assertFalse(self.dlock.exists())

    def test_reaping_a_dead_run_spares_a_foreign_deploy_lock(self):
        # The dead run never tagged deploy.lock: it belongs to a production deploy.
        self.hold(alive=False, tag_deploy=False)
        self.assertEqual(self.server('unlock').returncode, 0)
        self.assertFalse(self.slock.exists())
        self.assertTrue(self.dlock.is_dir())

    def test_next_up_recovers_from_a_dead_run(self):
        self.hold(alive=False)
        self.stream('run-3')
        result = self.up('run-3')
        self.assertIn('cleared stale staging locks', result.stdout)
        self.assertIn('MemAvailable', result.stdout)   # it went on to take the locks itself
        self.assertFalse(self.slock.exists())
        self.assertFalse(self.dlock.exists())

    def test_lock_without_owner_record_is_never_guessed_stale(self):
        self.slock.mkdir()
        self.dlock.mkdir()
        self.assertEqual(self.server('unlock').returncode, 3)
        self.assertTrue(self.slock.is_dir())
        self.assertTrue(self.dlock.is_dir())

    def test_down_refuses_while_a_run_is_in_progress(self):
        self.hold(alive=True)
        result = self.server('down', '1')
        self.assertEqual(result.returncode, 3)
        self.assertIn('in progress', result.stdout)

    def test_run_id_cannot_escape_the_incoming_directory(self):
        (self.stage / 'keep').mkdir(parents=True)
        for bad in ('../keep', '..', 'a/b', ''):
            self.assertEqual(self.server('discard', bad).returncode, 3, bad)
        self.assertTrue((self.stage / 'keep').is_dir())

    def test_client_cannot_release_locks(self):
        self.hold(alive=True)
        for gone in ('acquire', 'release'):
            self.server(gone)
        self.assertTrue(self.slock.is_dir())
        self.assertTrue(self.dlock.is_dir())

    def pressure(self, memory, io):
        for name, full in (('memory', memory), ('io', io)):
            (self.psi / name).write_text(
                'some avg10=99.60 avg60=98.97 avg300=98.62 total=1\n'
                f'full avg10=77.39 avg60={full} avg300=73.87 total=1\n')

    def test_up_refuses_while_the_host_is_stalling(self):
        # 2026-12-18: staging on a thrashing host kept production unreachable.
        incoming = self.stream('run-p')
        self.pressure(memory='3.10', io='72.44')
        result = self.server('up', 'a' * 40, 'aaaaaaa', 'none', '0', '0', '0', 'loopback', 'run-p',
                             DIVE_STAGING_MIN_AVAIL_KB='0')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn('stalling (memory 3 %, disk 72 %', result.stdout)
        self.assertFalse(self.slock.exists())
        self.assertFalse(incoming.exists())

    def test_normal_pressure_passes_to_the_memory_floor(self):
        self.stream('run-n')
        self.pressure(memory='7.00', io='16.00')
        result = self.up('run-n')
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertNotIn('stalling', result.stdout)
        self.assertIn('MemAvailable', result.stdout)


if __name__ == '__main__':
    unittest.main()
