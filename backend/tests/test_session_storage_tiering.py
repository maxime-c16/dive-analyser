"""Tiered review previews (local hot + B2 warm) and B2-backed clip eviction.

Covers the storage-halving work: preview LRU under the 1 GiB hot budget,
B2 warm-tier backfill/serve/reclaim, the 7-day session-original TTL, and
the verified-replica + orphan-folder reclaimers. All B2 I/O is faked;
no network, no credentials.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.models.media import MediaCacheEntry
from app.models.media_backbone import MediaBlobLocation, MediaRevision
from app.models.photos_asset import PhotosAsset
from app.models.session_clip_triage import SessionClipCandidate
from app.services import browser_upload, clip_previews
from app.services import session_clip_triage as triage_service
from tests.test_member_dive_visibility import workspace  # noqa: F401
from tests.test_session_clip_triage import clip_env  # noqa: F401


class _FakeB2ClientError(Exception):
    """Mimics botocore ClientError naming for missing keys ("404" in message)."""


_FakeB2ClientError.__name__ = "ClientError"


class FakeB2:
    """Dict-backed S3 stand-in: keys -> bytes."""

    def __init__(self):
        self.store: dict[str, bytes] = {}
        self.deleted: list[str] = []

    def head_object(self, Bucket, Key):
        if Key not in self.store:
            raise _FakeB2ClientError("404 Not Found: " + Key)
        return {"ContentLength": len(self.store[Key])}

    def upload_file(self, path, bucket, key, ExtraArgs=None):
        self.store[key] = Path(path).read_bytes()

    def delete_object(self, Bucket, Key):
        self.deleted.append(Key)
        self.store.pop(Key, None)
        return {}

    def list_objects_v2(self, Bucket, Prefix, MaxKeys=1000, ContinuationToken=None,
                        StartAfter=None):
        keys = sorted(k for k in self.store if k.startswith(Prefix))
        if StartAfter is not None:
            keys = [k for k in keys if k > StartAfter]
        page = keys[:MaxKeys]
        now = datetime.utcnow()
        out = {
            "Contents": [{"Key": k, "LastModified": now - timedelta(days=2)} for k in page],
            "IsTruncated": len(keys) > len(page),
        }
        if len(keys) > len(page):
            out["NextContinuationToken"] = page[-1]
        return out

    def generate_presigned_url(self, op, Params=None, ExpiresIn=None):
        params = Params or {}
        return f"https://b2.example/{params.get('Bucket')}/{params.get('Key')}"


@pytest.fixture
def fake_b2(monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "preview_b2_key_id", "test-preview-key")
    monkeypatch.setattr(settings, "preview_b2_key_secret", "test-preview-secret")
    monkeypatch.setattr(settings, "preview_b2_region", "eu-central-003")
    monkeypatch.setattr(settings, "preview_b2_bucket", "test-preview-bucket")
    client = FakeB2()
    monkeypatch.setattr(clip_previews, "_b2_client", lambda: client)
    monkeypatch.setattr(clip_previews, "_preview_reclaim_start_after", None)
    monkeypatch.setattr(clip_previews, "_backfill_candidate_after", 0)
    monkeypatch.setattr(clip_previews, "_lru_shard_cursor", 0)
    monkeypatch.setattr(triage_service, "_reclaim_scan_after_id", 0)
    monkeypatch.setattr(browser_upload, "remote_playback_configured", lambda: True)
    return client


def _pending_candidate(db, video_id, start_s, end_s):
    cand = SessionClipCandidate(
        session_video_id=video_id, start_s=start_s, end_s=end_s, triage_status="pending"
    )
    db.add(cand)
    db.flush()
    return cand


def _write_preview(cand, size=2048, age_s=0):
    path = clip_previews.preview_path(cand.id, cand.start_s, cand.end_s)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"p" * size)
    if age_s:
        old = path.stat().st_mtime - age_s
        import os

        os.utime(path, (old, old))
    return path


# ---------------------------------------------------------- preview LRU ---


def test_preview_lru_evicts_oldest_first_up_to_limit(clip_env, monkeypatch, fake_b2):
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    cands = [_pending_candidate(db, video_id, s, s + 10.0) for s in (100.0, 200.0, 300.0)]
    db.commit()
    for i, cand in enumerate(cands):
        _write_preview(cand, size=1024, age_s=(3 - i) * 100)
    monkeypatch.setattr(clip_previews, "PREVIEW_DISK_BUDGET_BYTES", 1500)
    # Bounded per pass, oldest first, no rescan in the loop. The single
    # capped gate walk runs once up front.
    assert clip_previews._evict_over_budget_lru(2) == 2
    assert clip_previews.existing_preview(cands[0]) is None
    assert clip_previews.existing_preview(cands[1]) is None
    assert clip_previews.existing_preview(cands[2]) is not None
    # Warm-tier copies were ensured first, oldest first.
    assert list(fake_b2.store)[0].endswith(
        f"{cands[0].id}-{int(100.0 * 1000)}-{int(110.0 * 1000)}-v{clip_previews.PREVIEW_VERSION}.mp4"
    )


def test_preview_lru_rotates_across_shards(clip_env, monkeypatch):
    """Rotating windows eventually cover every shard: no shard starves."""
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    cands = [_pending_candidate(db, video_id, s, s + 10.0) for s in (100.0, 200.0, 300.0)]
    db.commit()
    for cand in cands:
        _write_preview(cand, size=1024)
    monkeypatch.setattr(clip_previews, "LOCAL_PREVIEW_DISK_BUDGET_BYTES", 100)
    monkeypatch.setattr(clip_previews, "PREVIEW_LRU_SHARDS_PER_PASS", 1)
    monkeypatch.setattr(clip_previews, "_lru_shard_cursor", 0)
    removed = 0
    for _ in range(300):
        n = clip_previews._evict_over_budget_lru(10)
        assert n <= 10
        removed += n
        if removed >= 3:
            break
    assert removed == 3
    for cand in cands:
        assert clip_previews.existing_preview(cand) is None


def test_warm_preview_frees_headroom_before_full_but_keeps_local_copy_on_failure(clip_env, fake_b2, monkeypatch):
    db = clip_env["db"]
    cand = _pending_candidate(db, clip_env["video_id"], 100.0, 110.0)
    db.commit()
    path = _write_preview(cand, size=985)
    monkeypatch.setattr(clip_previews, "PREVIEW_DISK_BUDGET_BYTES", 1000)
    with monkeypatch.context() as failed:
        def fail_upload(*args, **kwargs):
            raise OSError("Temporary B2 failure")

        failed.setattr(fake_b2, "upload_file", fail_upload)
        assert clip_previews._evict_over_budget_lru(1) == 0
        assert path.is_file()
    # The next maintenance pass covers a different shard window.
    rotation = clip_previews._SHARD_COUNT // clip_previews.PREVIEW_LRU_SHARDS_PER_PASS
    assert sum(clip_previews._evict_over_budget_lru(1) for _ in range(rotation)) == 1
    assert not path.exists()
    assert len(fake_b2.store) == 1


def test_legacy_preview_serves_until_the_lighter_rendition_replaces_it(clip_env, monkeypatch):
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    legacy = _pending_candidate(db, video_id, 100.0, 110.0)
    missing = _pending_candidate(db, video_id, 200.0, 210.0)
    db.commit()
    legacy_id, missing_id = legacy.id, missing.id
    old = clip_previews.preview_path(legacy_id, 100.0, 110.0, version=clip_previews.LEGACY_PREVIEW_VERSIONS[0])
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_bytes(b"old")
    monkeypatch.setattr(clip_previews, "_scan_offset", 0)
    monkeypatch.setattr(clip_previews, "_claims", {})

    # Reviewers keep the old file meanwhile; its URL names its version.
    assert clip_previews.existing_preview(legacy) == old
    assert clip_previews.preview_fields(legacy)["preview_url"].endswith(
        f"-v{clip_previews.LEGACY_PREVIEW_VERSIONS[0]}"
    )
    # A window with no preview at all renders first; the upgrade comes next,
    # and only for an agent that renders the current version.
    assert [job["candidate_id"] for job in clip_previews.next_preview_jobs(db)] == [missing_id]
    assert clip_previews.next_preview_jobs(db) == []
    assert [job["candidate_id"] for job in clip_previews.next_preview_jobs(db, renders_current=True)] == [legacy_id]
    # Cleanup leaves the old file while its window is still under review.
    clip_previews.cleanup_previews(db)
    assert old.is_file()

    monkeypatch.setattr(clip_previews, "_probe_h264", lambda path: clip_previews.PREVIEW_MAX_LONG_SIDE)
    staged = clip_previews.staging_dir() / "upgrade.mp4"
    staged.write_bytes(b"new")
    new = clip_previews.publish_preview(db, candidate_id=legacy_id, start_s=100.0, end_s=110.0, staged=staged)
    assert not old.exists()
    assert clip_previews.existing_preview(legacy) == new
    assert clip_previews.preview_fields(legacy)["preview_url"].endswith(f"-v{clip_previews.PREVIEW_VERSION}")


def test_local_preview_cache_admits_work_above_the_hot_tier_budget(clip_env, monkeypatch):
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    existing = _pending_candidate(db, video_id, 100.0, 110.0)
    waiting = _pending_candidate(db, video_id, 200.0, 210.0)
    db.commit()
    waiting_id = waiting.id
    _write_preview(existing, size=1100)
    monkeypatch.setattr(clip_previews, "PREVIEW_DISK_BUDGET_BYTES", 1000)
    monkeypatch.setattr(clip_previews, "LOCAL_PREVIEW_DISK_BUDGET_BYTES", 4000)
    monkeypatch.setattr(clip_previews, "_scan_offset", 0)
    monkeypatch.setattr(clip_previews, "_claims", {})
    assert [job["candidate_id"] for job in clip_previews.next_preview_jobs(db)] == [waiting_id]
    assert clip_previews._evict_over_budget_lru(1) == 0

    staged = clip_previews.staging_dir() / "upload.mp4"
    staged.write_bytes(b"p" * 2500)
    monkeypatch.setattr(clip_previews, "_probe_h264", lambda path: clip_previews.PREVIEW_MAX_LONG_SIDE)
    published = clip_previews.publish_preview(db, candidate_id=waiting_id, start_s=200, end_s=210, staged=staged)
    assert published.stat().st_size == 2500
    assert clip_previews.disk_bytes() == 3600


def test_preview_finished_still_removed_before_lru(clip_env, monkeypatch):
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    pending = _pending_candidate(db, video_id, 100.0, 110.0)
    done = _pending_candidate(db, video_id, 200.0, 210.0)
    db.commit()
    _write_preview(pending, size=1024)
    _write_preview(done, size=1024)
    done.triage_status = "rejected"
    db.commit()
    monkeypatch.setattr(clip_previews, "PREVIEW_DISK_BUDGET_BYTES", 10 * 1024 * 1024)
    assert clip_previews.cleanup_previews(db) == 1
    assert clip_previews.existing_preview(done) is None
    assert clip_previews.existing_preview(pending) is not None


# -------------------------------------------------------------- B2 tier ---


def test_preview_b2_backfill_serve_and_reclaim(clip_env, fake_b2):
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    alice = clip_env["as_user"]("alice")
    cand = _pending_candidate(db, video_id, 500.0, 514.0)
    db.commit()
    # NOTE: every TestClient request closes the shared test session, so capture
    # plain ids up front and re-fetch ORM objects after any request.
    cand_id = cand.id
    path = _write_preview(cand)
    key = clip_previews.preview_b2_key(cand.id, cand.start_s, cand.end_s)

    assert clip_previews.backfill_missing_b2_previews(db) == 1
    assert fake_b2.store[key] == path.read_bytes()

    # Local eviction keeps the preview playable from the warm tier.
    path.unlink()
    assert clip_previews.existing_preview(cand) is None
    served = alice.get(
        f"/api/v1/clip-triage/candidates/{cand_id}/preview", follow_redirects=False
    )
    assert served.status_code == 302
    assert served.headers["location"].startswith("https://b2.example/")
    assert served.headers["location"].endswith(key)

    # Finishing the candidate reclaims the warm copy (past the grace).
    cand = db.get(SessionClipCandidate, cand_id)
    cand.triage_status = "rejected"
    db.commit()
    assert clip_previews.reclaim_finished_b2_previews(db) == 1
    assert key not in fake_b2.store

    # Live candidates are never reclaimed.
    live = _pending_candidate(db, video_id, 700.0, 714.0)
    db.commit()
    live_key = clip_previews.preview_b2_key(live.id, live.start_s, live.end_s)
    _write_preview(live)
    assert clip_previews.backfill_missing_b2_previews(db) == 1
    assert clip_previews.reclaim_finished_b2_previews(db) == 0
    assert live_key in fake_b2.store


def test_preview_serve_404_without_warm_copy(clip_env, fake_b2):
    """No local file and no warm-tier copy: API 404, never a dead B2 redirect."""
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    alice = clip_env["as_user"]("alice")
    cand = _pending_candidate(db, video_id, 500.0, 514.0)
    db.commit()
    cand_id = cand.id
    served = alice.get(
        f"/api/v1/clip-triage/candidates/{cand_id}/preview", follow_redirects=False
    )
    assert served.status_code == 404


def test_evicted_preview_stays_advertised_and_servable(clip_env, fake_b2, monkeypatch):
    """LRU-evicted previews keep their URL (warm tier) instead of vanishing."""
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    alice = clip_env["as_user"]("alice")
    cand = _pending_candidate(db, video_id, 500.0, 514.0)
    db.commit()
    cand_id = cand.id
    _write_preview(cand, size=2048)
    assert clip_previews.backfill_missing_b2_previews(db) == 1

    monkeypatch.setattr(clip_previews, "PREVIEW_DISK_BUDGET_BYTES", 1024)
    assert clip_previews.cleanup_previews(db) == 1
    assert clip_previews.existing_preview(db.get(SessionClipCandidate, cand_id)) is None

    item = alice.get("/api/v1/clip-triage/candidates").json()["items"][0]
    assert item["id"] == cand_id
    assert item["preview_url"] is not None
    assert (item["preview_start_s"], item["preview_end_s"]) == (500.0, 514.0)

    served = alice.get(item["preview_url"], follow_redirects=False)
    assert served.status_code == 302
    assert served.headers["location"].startswith("https://b2.example/")


def test_evicted_legacy_preview_keeps_serving_from_the_warm_tier(clip_env, fake_b2, monkeypatch):
    """A v2 preview evicted to B2 stays advertised, servable and un-re-rendered."""
    clip_previews._claims.clear()
    monkeypatch.setattr(clip_previews, "_scan_offset", 0)
    db = clip_env["db"]
    alice = clip_env["as_user"]("alice")
    cand = _pending_candidate(db, clip_env["video_id"], 500.0, 514.0)
    db.commit()
    cand_id = cand.id
    legacy = clip_previews.LEGACY_PREVIEW_VERSIONS[0]
    path = clip_previews.preview_path(cand_id, 500.0, 514.0, legacy)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"p" * 2048)

    monkeypatch.setattr(clip_previews, "PREVIEW_DISK_BUDGET_BYTES", 1024)
    assert clip_previews.cleanup_previews(db) == 1
    assert not path.exists()
    legacy_key = clip_previews.preview_b2_key(cand_id, 500.0, 514.0, legacy)
    assert legacy_key in fake_b2.store

    item = alice.get("/api/v1/clip-triage/candidates").json()["items"][0]
    assert item["preview_url"].endswith(f"-v{legacy}")
    served = alice.get(item["preview_url"], follow_redirects=False)
    assert served.status_code == 302
    assert served.headers["location"].endswith(legacy_key)
    # An older agent would only redo it; a current one upgrades it.
    assert clip_previews.next_preview_jobs(db, limit=4) == []
    jobs = clip_previews.next_preview_jobs(db, limit=4, renders_current=True)
    assert [j["candidate_id"] for j in jobs] == [cand_id]
    clip_previews._claims.clear()
    # Once the current version sits in the warm tier, nothing is left to render.
    clip_previews._tier_manifest_add(clip_previews.preview_b2_key(cand_id, 500.0, 514.0))
    assert clip_previews.next_preview_jobs(db, limit=4, renders_current=True) == []
    clip_previews._tier_manifest_store(
        {k: v for k, v in clip_previews._tier_manifest_load().items() if k != clip_previews.preview_b2_key(cand_id, 500.0, 514.0)}
    )

    # A lost manifest still finds the legacy copy with a HEAD.
    monkeypatch.setattr(clip_previews, "_tier_manifest_load", lambda: {})
    served = alice.get(item["preview_url"], follow_redirects=False)
    assert served.status_code == 302
    assert served.headers["location"].endswith(legacy_key)


def test_warm_tier_serves_only_the_window_and_version_the_url_names(clip_env, fake_b2):
    """An evicted preview redirects to the exact copy its URL names, or 404s."""
    db = clip_env["db"]
    alice = clip_env["as_user"]("alice")
    cand = _pending_candidate(db, clip_env["video_id"], 500.0, 514.0)
    db.commit()
    cand_id = cand.id
    legacy = clip_previews.LEGACY_PREVIEW_VERSIONS[0]
    clip_previews._root().mkdir(parents=True, exist_ok=True)  # holds the manifest
    for version in (legacy, clip_previews.PREVIEW_VERSION):
        clip_previews._tier_manifest_add(clip_previews.preview_b2_key(cand_id, 500.0, 514.0, version))
    # The 492-514 window was rendered before the reviewer trimmed back inside 500-514.
    clip_previews._tier_manifest_add(clip_previews.preview_b2_key(cand_id, 492.0, 514.0))
    item = alice.get(f"/api/v1/clip-triage/candidates/{cand_id}").json()
    assert item["preview_url"].endswith(f"?w=500000-514000-v{clip_previews.PREVIEW_VERSION}")

    def location(w):
        served = alice.get(f"/api/v1/clip-triage/candidates/{cand_id}/preview?w={w}", follow_redirects=False)
        return served.headers.get("location") if served.status_code == 302 else served.status_code

    assert location(f"500000-514000-v{clip_previews.PREVIEW_VERSION}").endswith(
        clip_previews.preview_b2_key(cand_id, 500.0, 514.0)
    )
    # A page that still holds the legacy URL keeps the legacy bytes it cached.
    assert location(f"500000-514000-v{legacy}").endswith(clip_previews.preview_b2_key(cand_id, 500.0, 514.0, legacy))
    # Not the candidate's window any more, even though the copy exists.
    assert location(f"492000-514000-v{clip_previews.PREVIEW_VERSION}") == 404
    assert location("500000-514000-v99") == 404
    # No HEAD fallback for a window the URL does not name either.
    clip_previews._tier_manifest_store({})
    fake_b2.store[clip_previews.preview_b2_key(cand_id, 492.0, 514.0)] = b"p"
    assert location(f"492000-514000-v{clip_previews.PREVIEW_VERSION}") == 404


def test_heavy_upload_never_shadows_a_light_preview_in_the_warm_tier(clip_env, fake_b2, monkeypatch):
    """A late v2 upload must not hide a v3 preview that was evicted to B2."""
    db = clip_env["db"]
    cand = _pending_candidate(db, clip_env["video_id"], 500.0, 514.0)
    db.commit()
    cand_id = cand.id
    monkeypatch.setattr(clip_previews, "_claims", {})
    monkeypatch.setattr(clip_previews, "_probe_h264", lambda path: 1280)
    staged = clip_previews.staging_dir() / "heavy.mp4"
    staged.write_bytes(b"h" * 2048)
    clip_previews._tier_manifest_add(clip_previews.preview_b2_key(cand_id, 500.0, 514.0))
    assert clip_previews.warm_preview_key(cand_id, 500.0, 514.0) is not None
    assert clip_previews.publish_preview(db, candidate_id=cand_id, start_s=500.0, end_s=514.0, staged=staged) is None
    assert not staged.exists()
    legacy = clip_previews.LEGACY_PREVIEW_VERSIONS[0]
    assert not clip_previews.preview_path(cand_id, 500.0, 514.0, legacy).exists()
    assert clip_previews.preview_fields(db.get(SessionClipCandidate, cand_id))["preview_url"].endswith(
        f"-v{clip_previews.PREVIEW_VERSION}"
    )


def test_evicted_preview_is_not_re_rendered(clip_env, fake_b2, monkeypatch):
    """A warm-tier preview suppresses Mac re-render jobs (no churn)."""
    clip_previews._claims.clear()
    monkeypatch.setattr(clip_previews, "_scan_offset", 0)
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    cand = _pending_candidate(db, video_id, 500.0, 514.0)
    db.commit()
    cand_id = cand.id
    _write_preview(cand)
    assert clip_previews.backfill_missing_b2_previews(db) == 1
    # Simulate LRU eviction without touching the warm copy.
    preview = clip_previews.preview_path(cand_id, 500.0, 514.0)
    preview.unlink()
    assert clip_previews.existing_preview(db.get(SessionClipCandidate, cand_id)) is None

    jobs = clip_previews.next_preview_jobs(db, limit=4)
    assert jobs == []
    # ...while a candidate with neither local nor warm copy still gets one.
    live = _pending_candidate(db, video_id, 700.0, 714.0)
    db.commit()
    jobs = clip_previews.next_preview_jobs(db, limit=4)
    assert [j["candidate_id"] for j in jobs] == [live.id]


def test_preview_b2_tier_inactive_without_remote_playback(clip_env, monkeypatch):
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    cand = _pending_candidate(db, video_id, 500.0, 514.0)
    db.commit()
    _write_preview(cand)
    monkeypatch.setattr(browser_upload, "remote_playback_configured", lambda: False)
    assert clip_previews.backfill_missing_b2_previews(db) == 0
    assert clip_previews.reclaim_finished_b2_previews(db) == 0


def test_preview_b2_tier_inactive_without_credential(clip_env, monkeypatch):
    """The backbone upload key cannot cover session-previews/ (prefix-locked),
    so without the dedicated PREVIEW_B2_* credential the tier stays off."""
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    cand = _pending_candidate(db, video_id, 500.0, 514.0)
    db.commit()
    _write_preview(cand)
    assert clip_previews.b2_tier_enabled() is False
    assert clip_previews.backfill_missing_b2_previews(db) == 0
    item = clip_env["as_user"]("alice").get("/api/v1/clip-triage/candidates").json()["items"][0]
    assert item["preview_url"] is not None  # local hot copy still advertised


def test_preview_b2_reclaim_rotates_past_live_head(clip_env, fake_b2, monkeypatch):
    """A capped warm-tier listing must not starve reclaimable later keys."""
    monkeypatch.setattr(clip_previews, "PREVIEW_B2_LIST_MAX_KEYS", 1)
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    live = _pending_candidate(db, video_id, 100.0, 114.0)
    done = _pending_candidate(db, video_id, 700.0, 714.0)
    db.commit()
    live_id, done_id = live.id, done.id
    for cand in (live, done):
        _write_preview(cand)
    assert clip_previews.backfill_missing_b2_previews(db) == 2
    done_key = clip_previews.preview_b2_key(done_id, 700.0, 714.0)
    live_key = clip_previews.preview_b2_key(live_id, 100.0, 114.0)
    done = db.get(SessionClipCandidate, done_id)
    done.triage_status = "rejected"
    db.commit()

    for _ in range(3):
        if done_key not in fake_b2.store:
            break
        clip_previews.reclaim_finished_b2_previews(db)
    assert done_key not in fake_b2.store
    assert live_key in fake_b2.store


# --------------------------------------- B2-backed original eviction ---


def _backed_original(db, tmp_path, video_id, *, age_days=10, status="kept",
                     extraction="ready", pinned=False, verified=True, uuid=None):
    import hashlib as _hashlib

    clip_uuid = uuid or f"clip-uuid-{age_days}-{status}-{verified}"
    asset = PhotosAsset(video_uuid=clip_uuid, original_filename="cut.mp4", media_type="video")
    db.add(asset)
    db.flush()
    cand = SessionClipCandidate(
        session_video_id=video_id,
        start_s=10.0,
        end_s=20.0,
        triage_status=status,
        extraction_status=extraction,
        clip_video_uuid=clip_uuid,
        photos_asset_id=asset.id,
    )
    db.add(cand)
    db.flush()
    folder = Path(tmp_path) / "session-clips" / f"cand-{cand.id}-r1-abc123"
    folder.mkdir(parents=True, exist_ok=True)
    mp4 = folder / "original.mp4"
    mp4.write_bytes(b"fake-cut-bytes")
    sha = _hashlib.sha256(clip_uuid.encode("utf-8")).hexdigest()
    entry = MediaCacheEntry(
        photos_asset_id=asset.id,
        media_key=f"clip-{cand.id}-original",
        rendition="original",
        storage_backend="local_fs",
        storage_path=str(mp4),
        content_type="video/mp4",
        size_bytes=mp4.stat().st_size,
        checksum_sha256=sha,
        status="ready",
        pinned=pinned,
        expires_at=datetime.utcnow() + timedelta(days=7),
    )
    db.add(entry)
    db.flush()
    entry.created_at = datetime.utcnow() - timedelta(days=age_days)
    db.add(MediaRevision(video_uuid=clip_uuid, blob_sha256=sha))
    db.add(
        MediaBlobLocation(
            blob_sha256=sha,
            environment="prod",
            storage_backend="b2",
            bucket="diveanalyzer-prod-media",
            object_key=f"media/{sha[:2]}/{sha}",
            verified=verified,
        )
    )
    db.commit()
    return cand, entry, mp4


def test_reclaim_b2_backed_originals_evicts_only_eligible(clip_env, monkeypatch):
    db = clip_env["db"]
    tmp_path = clip_env["tmp_path"]
    video_id = clip_env["video_id"]
    monkeypatch.setattr(browser_upload, "remote_playback_configured", lambda: True)
    monkeypatch.setattr(triage_service, "_reclaim_scan_after_id", 0)

    old_ready, old_entry, old_mp4 = _backed_original(db, tmp_path, video_id, age_days=10)
    fresh, fresh_entry, fresh_mp4 = _backed_original(
        db, tmp_path, video_id, age_days=1, uuid="clip-uuid-fresh")
    unverified, _, _ = _backed_original(
        db, tmp_path, video_id, age_days=10, verified=False, uuid="clip-uuid-unver")
    queued, _, _ = _backed_original(
        db, tmp_path, video_id, age_days=10, status="kept",
        extraction="queued", uuid="clip-uuid-queued")

    stats = None
    expected_bytes = old_entry.size_bytes
    old_id, fresh_id = old_entry.id, fresh_entry.id
    stats = triage_service.reclaim_b2_backed_clip_originals(db)
    assert stats["removed_entries"] == 1
    assert db.get(MediaCacheEntry, old_id) is None
    assert not old_mp4.exists()
    # Everything else stays: fresh grace, unverified bytes, active queue.
    assert db.get(MediaCacheEntry, fresh_id) is not None
    assert fresh_mp4.exists()
    assert stats["removed_bytes"] == expected_bytes


def test_reclaim_keeps_entry_whose_bytes_lack_verified_replica(
    clip_env, monkeypatch
):
    """The atomic gate verifies THESE bytes, not just the clip uuid.

    A newer verified revision for another blob must not evict a local file
    whose own bytes were never verified in B2.
    """
    import hashlib as _hashlib

    db = clip_env["db"]
    tmp_path = clip_env["tmp_path"]
    video_id = clip_env["video_id"]
    monkeypatch.setattr(browser_upload, "remote_playback_configured", lambda: True)
    monkeypatch.setattr(triage_service, "_reclaim_scan_after_id", 0)

    clip_uuid = "clip-uuid-newer-revision-only"
    asset = PhotosAsset(video_uuid=clip_uuid, original_filename="cut.mp4", media_type="video")
    db.add(asset)
    db.flush()
    cand = SessionClipCandidate(
        session_video_id=video_id, start_s=10.0, end_s=20.0,
        triage_status="kept", extraction_status="ready",
        clip_video_uuid=clip_uuid, photos_asset_id=asset.id,
    )
    db.add(cand)
    db.flush()
    folder = Path(tmp_path) / "session-clips" / f"cand-{cand.id}-r1-xyz"
    folder.mkdir(parents=True, exist_ok=True)
    mp4 = folder / "original.mp4"
    mp4.write_bytes(b"local-bytes-never-verified")
    local_sha = _hashlib.sha256(b"local-bytes-never-verified").hexdigest()
    other_sha = _hashlib.sha256(b"newer-blob").hexdigest()
    entry = MediaCacheEntry(
        photos_asset_id=asset.id,
        media_key=f"clip-{cand.id}-original",
        rendition="original",
        storage_backend="local_fs",
        storage_path=str(mp4),
        content_type="video/mp4",
        size_bytes=mp4.stat().st_size,
        checksum_sha256=local_sha,
        status="ready",
        pinned=False,
        expires_at=datetime.utcnow() + timedelta(days=7),
    )
    db.add(entry)
    db.flush()
    entry.created_at = datetime.utcnow() - timedelta(days=10)
    # Only the OTHER blob is verified in B2 — never these local bytes.
    db.add(MediaRevision(video_uuid=clip_uuid, blob_sha256=other_sha))
    db.add(
        MediaBlobLocation(
            blob_sha256=other_sha, environment="prod", storage_backend="b2",
            bucket="diveanalyzer-prod-media", object_key=f"media/{other_sha[:2]}/{other_sha}",
            verified=True,
        )
    )
    db.commit()
    entry_id = entry.id

    stats = triage_service.reclaim_b2_backed_clip_originals(db)
    assert stats == {"removed_entries": 0, "removed_bytes": 0}
    assert db.get(MediaCacheEntry, entry_id) is not None
    assert mp4.exists()


def test_reclaim_b2_backed_originals_disabled_without_remote_playback(
    clip_env, monkeypatch
):
    db = clip_env["db"]
    _backed_original(db, clip_env["tmp_path"], clip_env["video_id"], age_days=30)
    monkeypatch.setattr(browser_upload, "remote_playback_configured", lambda: False)
    stats = triage_service.reclaim_b2_backed_clip_originals(db)
    assert stats == {"removed_entries": 0, "removed_bytes": 0}


def test_reclaim_advances_past_ineligible_head(clip_env, monkeypatch):
    """An ineligible oldest row must not starve eligible later rows."""
    db = clip_env["db"]
    tmp_path = clip_env["tmp_path"]
    video_id = clip_env["video_id"]
    monkeypatch.setattr(browser_upload, "remote_playback_configured", lambda: True)
    monkeypatch.setattr(triage_service, "_reclaim_scan_after_id", 0)

    _, _, _ = _backed_original(
        db, tmp_path, video_id, age_days=10, status="kept",
        extraction="queued", uuid="clip-uuid-blocker")
    _, tail_entry, tail_mp4 = _backed_original(
        db, tmp_path, video_id, age_days=10, uuid="clip-uuid-tail")
    tail_id, tail_bytes = tail_entry.id, tail_entry.size_bytes

    assert triage_service.reclaim_b2_backed_clip_originals(db, limit=1) == {
        "removed_entries": 0, "removed_bytes": 0}
    assert triage_service.reclaim_b2_backed_clip_originals(db, limit=1) == {
        "removed_entries": 1, "removed_bytes": tail_bytes}
    db.expire_all()
    assert db.get(MediaCacheEntry, tail_id) is None
    assert not tail_mp4.exists()


def _old_dir(path: Path, age_h: float = 48.0):
    import os
    import time

    old = time.time() - age_h * 3600
    for p in [path, *(p for p in path.rglob("*") if p.is_file())]:
        os.utime(p, (old, old))


def test_reclaim_orphan_clip_folders(clip_env):
    from app.services.session_clip_triage import reclaim_orphan_clip_folders

    db = clip_env["db"]
    tmp_path = Path(clip_env["tmp_path"])
    root = tmp_path / "session-clips"
    root.mkdir(parents=True, exist_ok=True)

    # Live cut: referenced by a cache row — journal entry dropped, dir kept.
    cand, entry, mp4 = _backed_original(
        db, tmp_path, clip_env["video_id"], age_days=1, uuid="clip-uuid-orphan-ref")
    live_dir = Path(entry.storage_path).parent
    triage_service.record_clip_staging(live_dir.name)
    # Crashed upload: old, unreferenced — deleted, journal cleaned.
    stray = root / "cand-424242-r1-deadbeef"
    stray.mkdir(parents=True, exist_ok=True)
    (stray / "original.mp4").write_bytes(b"stale")
    _old_dir(stray)
    triage_service.record_clip_staging(stray.name)
    # In-flight upload: fresh folder, no row yet — kept AND kept journaled.
    fresh = root / "cand-777-r1-fresh"
    fresh.mkdir(parents=True, exist_ok=True)
    (fresh / "original.mp4").write_bytes(b"uploading")
    triage_service.record_clip_staging(fresh.name)
    # Vanished folder: stale journal entry, nothing on disk — just cleaned.
    triage_service.record_clip_staging("cand-999-r1-gone")

    stats = reclaim_orphan_clip_folders(db)
    assert stats["removed_folders"] == 1
    assert not stray.exists()
    assert mp4.exists()
    assert fresh.exists()
    assert triage_service._staging_journal_read() == [fresh.name]


# ------------------------------------------------------- TTL contract ---


def test_complete_cut_registers_seven_day_local_ttl(clip_env):
    """New cuts stay cached locally for a week, not a month (B2 is durable)."""
    from fastapi.testclient import TestClient

    from tests.test_session_clip_triage import API_KEY, ORIGIN, WORKER_KEY, _make_real_mp4_bytes

    db = clip_env["db"]
    video_id = clip_env["video_id"]
    api_client = TestClient(app)
    mp4_2s = _make_real_mp4_bytes(clip_env["tmp_path"], duration_s=2.0, name="cut_ttl.mp4")
    api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core_detection",
            "detector_version": "v1.4",
            "candidates": [{"start_s": 500.0, "end_s": 502.5, "confidence": 0.95}],
        },
    )
    admin_client = clip_env["as_user"]("alice")
    cand = admin_client.get("/api/v1/clip-triage/candidates").json()["items"][0]
    kept = admin_client.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={
            "diver_id": clip_env["alice_diver_id"],
            "dive_code": "103B",
            "height": "3m",
            "performance": "G",
            "triage_status": "kept",
            "confirm_publish": True,
        },
    )
    assert kept.status_code == 200
    lease = api_client.post(
        "/api/v1/media/clip-cuts/lease",
        headers={"X-API-Key": WORKER_KEY},
        json={"agent_id": "mac-media-01", "limit": 1},
    )
    job = lease.json()["jobs"][0]
    comp = api_client.post(
        f"/api/v1/media/clip-cuts/{cand['id']}/complete",
        headers={
            "X-API-Key": WORKER_KEY,
            "X-Media-Agent-Id": "mac-media-01",
            "X-Lease-Token": job["lease_token"],
            "X-Cut-Revision": str(job["cut_revision"]),
        },
        content=mp4_2s,
    )
    assert comp.status_code == 200
    db.expire_all()
    entry = db.query(MediaCacheEntry).filter_by(rendition="original").one()
    delta = entry.expires_at - datetime.utcnow()
    assert timedelta(days=6) < delta < timedelta(days=8)
    assert triage_service.CLIP_ORIGINAL_LOCAL_TTL == timedelta(days=7)


def test_backfill_rotates_past_scan_cap(clip_env, fake_b2, monkeypatch):
    """A capped backfill page must still reach candidates past the cap."""
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    cands = [_pending_candidate(db, video_id, s, s + 10.0) for s in (100.0, 200.0, 300.0)]
    db.commit()
    for cand in cands:
        _write_preview(cand)
    keys = [clip_previews.preview_b2_key(c.id, c.start_s, c.end_s) for c in cands]

    assert clip_previews.backfill_missing_b2_previews(db, limit=10, page_size=2) == 2
    assert clip_previews.backfill_missing_b2_previews(db, limit=10, page_size=2) == 1
    assert clip_previews.backfill_missing_b2_previews(db, limit=10, page_size=2) == 0
    for key in keys:
        assert key in fake_b2.store


def test_orphan_folders_bounded_batch_and_rotation(clip_env, monkeypatch):
    """Each pass handles a bounded journal batch; leftovers rotate to the back."""
    monkeypatch.setattr(triage_service, "ORPHAN_FOLDER_JOURNAL_BATCH", 2)
    db = clip_env["db"]
    root = Path(clip_env["tmp_path"]) / "session-clips"
    root.mkdir(parents=True, exist_ok=True)
    names = []
    for stem in ("cand-100-r1-aa", "cand-200-r1-bb", "cand-300-r1-cc"):
        folder = root / stem
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "original.mp4").write_bytes(b"stale")
        _old_dir(folder)
        triage_service.record_clip_staging(stem)
        names.append(stem)

    from app.services.session_clip_triage import reclaim_orphan_clip_folders

    assert reclaim_orphan_clip_folders(db, limit=1)["removed_folders"] == 1
    assert reclaim_orphan_clip_folders(db, limit=1)["removed_folders"] == 1
    assert reclaim_orphan_clip_folders(db, limit=1)["removed_folders"] == 1
    assert reclaim_orphan_clip_folders(db, limit=10)["removed_folders"] == 0
    for stem in names:
        assert not (root / stem).exists()
    assert triage_service._staging_journal_read() == []


def test_orphan_quarantines_bloated_folder(clip_env, monkeypatch, caplog):
    """A folder over the walk cap is quarantined, not auto-deleted."""
    import logging

    monkeypatch.setattr(triage_service, "ORPHAN_FOLDER_RGLOB_CAP", 3)
    db = clip_env["db"]
    root = Path(clip_env["tmp_path"]) / "session-clips"
    root.mkdir(parents=True, exist_ok=True)
    fat = root / "cand-555-r1-fat"
    fat.mkdir(parents=True, exist_ok=True)
    for i in range(5):
        (fat / f"part-{i}.bin").write_bytes(b"x")
    _old_dir(fat)
    triage_service.record_clip_staging(fat.name)

    from app.services.session_clip_triage import reclaim_orphan_clip_folders

    with caplog.at_level(logging.ERROR):
        stats = reclaim_orphan_clip_folders(db)
    assert stats["removed_folders"] == 0
    assert fat.exists()  # left for the operator
    assert any("quarantined" in r.message for r in caplog.records)


@pytest.mark.skipif(__import__("shutil").which("ffmpeg") is None, reason="ffmpeg not installed")
def test_upload_is_named_by_its_rendition(clip_env, monkeypatch):
    """A server deployed before the Mac agent keeps previews flowing: heavy uploads stay legacy."""
    import subprocess

    db = clip_env["db"]
    cand = _pending_candidate(db, clip_env["video_id"], 100.0, 110.0)
    db.commit()
    cand_id = cand.id
    monkeypatch.setattr(clip_previews, "_claims", {})

    def upload(size):
        staged = clip_previews.staging_dir() / f"{size}.mp4"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=c=teal:s={size}:d=1:r=15",
             "-c:v", "libx264", "-pix_fmt", "yuv420p", "-f", "mp4", "-y", str(staged)],
            check=True, timeout=30,
        )
        return clip_previews.publish_preview(db, candidate_id=cand_id, start_s=100.0, end_s=110.0, staged=staged)

    legacy = clip_previews.LEGACY_PREVIEW_VERSIONS[0]
    assert upload("1280x720") == clip_previews.preview_path(cand_id, 100.0, 110.0, legacy)
    light = upload("540x960")
    assert light == clip_previews.preview_path(cand_id, 100.0, 110.0)
    assert not clip_previews.preview_path(cand_id, 100.0, 110.0, legacy).exists()
    # A late heavy upload never replaces the light file.
    assert upload("1280x720") == light
    assert not clip_previews.preview_path(cand_id, 100.0, 110.0, legacy).exists()

    # A light upload landing while a heavy one is in flight still wins.
    light.unlink()
    real_budget = clip_previews._disk_budget

    def light_lands_meanwhile(*args, **kwargs):
        light.write_bytes(b"light")
        return real_budget(*args, **kwargs)

    monkeypatch.setattr(clip_previews, "_disk_budget", light_lands_meanwhile)
    assert upload("1280x720") == light
    assert light.read_bytes() == b"light"
    assert not clip_previews.preview_path(cand_id, 100.0, 110.0, legacy).exists()
