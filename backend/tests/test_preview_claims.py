"""Preview render leases hold across uvicorn worker processes.

Production runs two workers. A lease kept in one process's memory let a
poll served by the other worker hand the same window to a second render.
"""
import fcntl
import os
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from app.config import get_settings
from app.services import clip_previews

BACKEND = Path(__file__).resolve().parents[1]


def _claim_in_other_process(root: Path, candidate_id: int, release: bool = False) -> bool:
    """Run _claim (then optionally _release) in a separate Python process."""
    code = (
        "import sys, time\n"
        "from app.services import clip_previews\n"
        f"ok = clip_previews._claim({candidate_id}, time.time())\n"
        f"if {release} and ok: clip_previews._release({candidate_id}, ok)\n"
        "sys.stdout.write('1' if ok else '0')\n"
    )
    env = {**os.environ, "MEDIA_CACHE_ROOT": str(root), "PYTHONPATH": f"{BACKEND}:{BACKEND.parent}"}
    out = subprocess.run([sys.executable, "-c", code], cwd=BACKEND, env=env,
                         capture_output=True, text=True, check=True)
    return out.stdout.endswith("1")


def test_a_lease_taken_by_another_worker_blocks_this_one(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "media_cache_root", str(tmp_path))
    assert _claim_in_other_process(tmp_path, 41)
    assert clip_previews._claim(41, time.time()) is None
    assert clip_previews._claim(42, time.time())


def test_a_lease_released_by_another_worker_is_free_again(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "media_cache_root", str(tmp_path))
    assert _claim_in_other_process(tmp_path, 7, release=True)
    assert clip_previews._claim(7, time.time())


def test_an_expired_lease_is_taken_over(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "media_cache_root", str(tmp_path))
    now = time.time()
    assert clip_previews._claim(9, now)
    assert clip_previews._claim(9, now + clip_previews.JOB_CLAIM_TTL_S - 1) is None
    assert clip_previews._claim(9, now + clip_previews.JOB_CLAIM_TTL_S + 1)


def test_a_render_that_outlived_its_lease_cannot_drop_the_lease_that_replaced_it(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "media_cache_root", str(tmp_path))
    now = time.time()
    first = clip_previews._claim(9, now)
    second = clip_previews._claim(9, now + clip_previews.JOB_CLAIM_TTL_S + 1)  # first render ran long
    clip_previews._release(9, first)  # its upload fails late
    assert clip_previews._claim(9, now + clip_previews.JOB_CLAIM_TTL_S + 2) is None
    clip_previews._release(9, second)
    assert clip_previews._claim(9, now + clip_previews.JOB_CLAIM_TTL_S + 2)


def test_an_upload_without_a_lease_token_leaves_the_lease_to_expire(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "media_cache_root", str(tmp_path))
    now = time.time()
    assert clip_previews._claim(4, now)
    clip_previews._release(4, None)  # an agent that predates lease tokens
    assert clip_previews._claim(4, now + 1) is None
    assert clip_previews._claim(4, now + clip_previews.JOB_CLAIM_TTL_S + 1)


def test_cleanup_drops_leases_a_crashed_render_left(tmp_path, monkeypatch, test_db):
    monkeypatch.setattr(get_settings(), "media_cache_root", str(tmp_path))
    stale, live = time.time() - clip_previews.JOB_CLAIM_TTL_S - 5, time.time()
    assert clip_previews._claim(1, stale) and clip_previews._claim(2, live)
    clip_previews.cleanup_previews(test_db)
    assert sorted(p.name for p in clip_previews._claims_dir().iterdir()) == ["2"]


def test_cleanup_keeps_a_lease_another_worker_took_over_after_the_scan(tmp_path, monkeypatch, test_db):
    monkeypatch.setattr(get_settings(), "media_cache_root", str(tmp_path))
    assert clip_previews._claim(3, time.time() - clip_previews.JOB_CLAIM_TTL_S - 5)
    lease = clip_previews._claims_dir() / "3"
    real_lock = clip_previews._claims_locked

    @contextmanager
    def takeover_before_lock():
        os.utime(lease, None)  # the other worker leases it between scan and lock
        with real_lock():
            yield

    monkeypatch.setattr(clip_previews, "_claims_locked", takeover_before_lock)
    clip_previews.cleanup_previews(test_db)
    assert lease.exists()


def test_releasing_a_lease_waits_for_the_lease_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(get_settings(), "media_cache_root", str(tmp_path))
    token = clip_previews._claim(5, time.time())
    lease = clip_previews._claims_dir() / "5"
    with open(clip_previews._root() / ".claims.lock", "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)  # another worker is mid claim
        releaser = threading.Thread(target=clip_previews._release, args=(5, token))
        releaser.start()
        releaser.join(0.3)
        assert releaser.is_alive() and lease.exists()
    releaser.join(5)
    assert not releaser.is_alive() and not lease.exists()
