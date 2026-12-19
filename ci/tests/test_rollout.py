"""Zero-downtime container replacement (ci/rollout.sh) with fake docker/compose."""
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]

DOCKER = r"""#!/bin/sh
printf 'docker %s\n' "$*" >> "$CALLS"
case "$1" in
  inspect) echo true ;;
  ps) echo bridge-id ;;
  exec)
    case "$3" in
      python|wget) case "$2" in *"$PROBE_FAIL"*) [ -n "$PROBE_FAIL" ] && exit 1 ;; esac ;;
      nginx)
        if [ "$4" = -s ] && [ -n "$RELOAD_FAIL" ]; then
          n=$(cat "$CALLS.reloads" 2>/dev/null || echo 0); echo $((n + 1)) > "$CALLS.reloads"
          [ "$RELOAD_FAIL" = always ] || [ "$n" -lt "$RELOAD_FAIL" ] && exit 1
        fi ;;
    esac ;;
esac
exit 0
"""

COMPOSE = r"""#!/bin/sh
printf 'compose %s\n' "$*" >> "$CALLS"
exit 0
"""


class RolloutTests(unittest.TestCase):
    def run_rollout(self, *args, probe_fail="", reload_fail="", min_avail_kb="0"):
        with tempfile.TemporaryDirectory() as tmp:
            bin_dir = Path(tmp) / "bin"
            bin_dir.mkdir()
            for name, body in {"docker": DOCKER, "fake-compose": COMPOSE}.items():
                (bin_dir / name).write_text(body)
                (bin_dir / name).chmod(0o755)
            calls = Path(tmp) / "calls"
            env = {
                **os.environ,
                "PATH": f"{bin_dir}:{os.environ['PATH']}",
                "CALLS": str(calls),
                "PROBE_FAIL": probe_fail,
                "RELOAD_FAIL": reload_fail,
                "DIVE_DEPLOY_ROOT": tmp,
                "DIVE_COMPOSE_CMD": "fake-compose",
                "DIVE_PROXIES": "proxy-1",
                "DIVE_ROLLOUT_TIMEOUT": "2",
                "DIVE_ROLLOUT_MIN_AVAIL_KB": min_avail_kb,
            }
            result = subprocess.run(
                ["bash", str(ROOT / "ci/rollout.sh"), *args],
                env=env, capture_output=True, text=True, timeout=60,
            )
            log = calls.read_text().splitlines() if calls.exists() else []
            return result, log

    @staticmethod
    def first(log, *needles):
        for i, line in enumerate(log):
            if all(n in line for n in needles):
                return i
        raise AssertionError(f"no call with {needles} in:\n" + "\n".join(log))

    def test_traffic_moves_to_a_ready_twin_before_the_old_container_stops(self):
        result, log = self.run_rollout("backend")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        steps = [
            self.first(log, "compose run -d --no-deps --name dive-analyser-backend-bridge-",
                       "--label dive.analyser.rollout=backend backend"),
            self.first(log, "docker exec dive-analyser-backend-bridge-", "python"),
            self.first(log, "docker exec proxy-1 sh -c", "dive-analyser-backend-bridge-", ":8000"),
            self.first(log, "compose up -d --no-deps --force-recreate backend"),
            self.first(log, "docker exec dive-analyser-backend-1 python"),
            self.first(log, "docker exec proxy-1 sh -c", "backend.conf backend:8000"),
            self.first(log, "docker stop -t 30 bridge-id"),
        ]
        self.assertEqual(steps, sorted(steps), "\n".join(log))
        # The twin must not take the service name before it is ready.
        self.assertNotIn("--use-aliases", "\n".join(log))

    def test_a_twin_that_never_answers_leaves_the_running_container_alone(self):
        result, log = self.run_rollout("backend", probe_fail="bridge")
        self.assertNotEqual(result.returncode, 0)
        joined = "\n".join(log)
        self.assertNotIn("--force-recreate", joined)
        self.assertNotIn("docker exec proxy-1 sh -c", joined)
        self.first(log, "docker rm -f dive-analyser-backend-bridge-")

    def test_a_failed_reload_restores_routes_before_the_twin_goes(self):
        result, log = self.run_rollout("backend", reload_fail="1")
        self.assertNotEqual(result.returncode, 0)
        restored = self.first(log, "docker exec proxy-1 sh -c", "mv", "backend.conf")
        removed = self.first(log, "docker rm -f dive-analyser-backend-bridge-")
        self.assertLess(restored, removed)
        self.assertNotIn("--force-recreate", "\n".join(log))

    def test_low_memory_only_skips_the_backend_twin(self):
        if not Path("/proc/meminfo").exists():
            self.skipTest("needs /proc/meminfo")
        huge = str(10**12)
        result, log = self.run_rollout("backend", min_avail_kb=huge)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("compose run", "\n".join(log))
        self.first(log, "docker stop -t 30 bridge-id")  # leftover twins go too
        result, log = self.run_rollout("frontend", min_avail_kb=huge)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.first(log, "compose run -d --no-deps --name dive-analyser-frontend-bridge-")

    def test_twin_stays_up_while_a_proxy_may_still_use_it(self):
        result, log = self.run_rollout("backend", reload_fail="always")
        self.assertNotEqual(result.returncode, 0)
        joined = "\n".join(log)
        self.assertNotIn("docker rm -f dive-analyser-backend-bridge-", joined)
        self.assertNotIn("--force-recreate", joined)

    def test_frontend_probe_and_port(self):
        result, log = self.run_rollout("frontend")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.first(log, "docker exec dive-analyser-frontend-bridge-", "wget")
        self.first(log, "docker exec proxy-1 sh -c", "frontend.conf frontend:80")
        # The running release's assets reach the shared volume before the twin serves.
        seeded = self.first(log, "docker exec dive-analyser-frontend-1 tar -cf - -C /usr/share/nginx/html assets")
        routed = self.first(log, "docker exec proxy-1 sh -c", "frontend-bridge-")
        self.assertLess(seeded, routed)

    def test_unknown_service_is_refused(self):
        result, log = self.run_rollout("postgres")
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("compose", "\n".join(log))


class ProxyRoutingConfigTests(unittest.TestCase):
    def test_both_front_doors_take_their_upstreams_from_the_route_files(self):
        for conf in ("nginx/conf.d/default.conf", "ops/tailscale/nginx.conf"):
            with self.subTest(conf=conf):
                text = (ROOT / conf).read_text()
                self.assertIn("include /etc/nginx/upstreams/backend.conf;", text)
                self.assertIn("include /etc/nginx/upstreams/frontend.conf;", text)
                # A hard-coded address would bypass the routes.
                self.assertNotIn("backend:8000", text)
                self.assertNotIn("frontend:80;", text)

    def test_both_proxies_write_default_routes_at_start(self):
        for compose in ("docker-compose.yml", "ops/tailscale/docker-compose.yml"):
            with self.subTest(compose=compose):
                self.assertIn("upstreams-entrypoint.sh:/docker-entrypoint.d/18-upstreams.sh:ro",
                              (ROOT / compose).read_text())
        script = ROOT / "nginx/upstreams-entrypoint.sh"
        self.assertTrue(os.access(script, os.X_OK), "nginx skips non-executable entrypoint scripts")
        text = script.read_text()
        self.assertIn("server backend:8000;", text)
        self.assertIn("server frontend:80;", text)

    def test_deploy_replaces_containers_through_rollout(self):
        deploy = (ROOT / "ci/deploy.sh").read_text()
        swap = deploy[deploy.index('ci_step "deploy: replace containers"'):deploy.index('ci_step "verify"')]
        self.assertIn("rollout $svc_list", swap)
        self.assertNotIn("--force-recreate", swap)


if __name__ == "__main__":
    unittest.main()
