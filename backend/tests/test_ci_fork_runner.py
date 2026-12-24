"""ci/pytest_fork.py must never turn a failure, a crash or a lost test green."""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]

SUITE = '''
import logging, os, time
import pytest

STATE = []
early = logging.getLogger("early")
early.addHandler(logging.StreamHandler())  # keeps the stderr of the collection

@pytest.mark.parametrize("n", range(12))
def test_pass(n):
    time.sleep(0.02)

def test_isolated_from_the_others():
    STATE.append(os.getpid())
    assert len(STATE) == 1

def test_caplog(caplog):
    with caplog.at_level(logging.INFO):
        logging.info("seen")
    assert "seen" in caplog.text

def test_capsys(capsys):
    print("seen")
    assert capsys.readouterr().out == "seen\\n"

def test_handler_made_at_import_still_writes():
    early.warning("written")

@pytest.mark.skip(reason="not here")
def test_skipped():
    pass
'''


def run(tmp_path, suite, **settings):
    (tmp_path / "test_suite.py").write_text(suite)
    results = tmp_path / "results.json"
    env = {**os.environ, "PYTHONPATH": str(ROOT), "DIVE_CI_WORKERS": "3", "DIVE_CI_RESULT_FILE": str(results),
           "DIVE_CI_FRESH": "", **settings}
    env.pop("CALENDAR_TEST_DATABASE_URL", None)
    process = subprocess.run(
        [sys.executable, "-m", "pytest", "test_suite.py", "-q", "-p", "ci.pytest_results", "-p", "ci.pytest_fork",
         "-p", "no:cacheprovider"],
        cwd=tmp_path, env=env, capture_output=True, text=True)
    checked = subprocess.run([sys.executable, ROOT / "ci/check-results.py", results, str(process.returncode)],
                             capture_output=True)
    return process, json.loads(results.read_text()), checked.returncode == 0


def test_every_test_runs_once_and_reports(tmp_path):
    process, results, accepted = run(tmp_path, SUITE)
    assert process.returncode == 0, process.stdout
    assert "16 passed, 1 skipped" in process.stdout
    assert "Logging error" not in process.stdout + process.stderr
    assert len(results["outcomes"]) == results["collected"] == 17
    assert accepted


def test_one_failure_fails_the_run_and_shows_its_own_output(tmp_path):
    wrong = "\ndef test_wrong():\n    print('its output')\n    early.warning('its log')\n    assert 1 == 2\n"
    process, _, accepted = run(tmp_path, SUITE + wrong)
    assert "its output" in process.stdout and "its log" in process.stdout
    assert "Logging error" not in process.stdout
    assert process.returncode == 1
    assert "assert 1 == 2" in process.stdout
    assert not accepted


@pytest.mark.parametrize("fresh", ["", "1"])
def test_a_dead_worker_fails_the_run(tmp_path, fresh):
    process, _, accepted = run(tmp_path, SUITE + "\ndef test_crash():\n    os._exit(0)\n", DIVE_CI_FRESH=fresh)
    assert process.returncode == 1
    assert "test worker died" in process.stdout and "test_crash" in process.stdout
    assert "16 passed" in process.stdout  # the other workers take over
    assert not accepted


def test_a_fresh_process_per_test_exposes_order_dependence(tmp_path):
    suite = "SEEN = []\ndef test_first():\n    SEEN.append(1)\ndef test_second():\n    assert SEEN\n"
    assert run(tmp_path, suite, DIVE_CI_FRESH="1")[0].returncode == 1


def test_a_collection_error_fails_the_run(tmp_path):
    process, _, accepted = run(tmp_path, "import does_not_exist\n" + SUITE)
    assert process.returncode != 0
    assert not accepted
