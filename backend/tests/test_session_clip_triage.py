"""Tests for session clip auto-detection runs, fast triage, GT export, B2 persistence, and Mac cut leases."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
from pathlib import Path
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from app.api.v1 import session_clips as session_clips_api
from app.config import get_settings
from app.main import app
from app.services import session_clip_triage as triage_service
from app.models.deposit_batch import BatchEmailOutbox, EvaluatorNote
from app.models.dive import Dive
from app.models.dive_sync_pair import DiveSyncPair
from app.models.diver import Diver, DiverAlias
from app.models.media import MediaAgent, MediaCacheEntry
from app.models.media_backbone import MediaBlobLocation, MediaRevision
from app.models.session import Session as TrainingSession
from app.models.session_clip_triage import SessionClipCandidate, SessionDetectionJob
from app.models.session_video import SessionVideo
from app.models.user_auth import AppUser, UserDiverAccess
from app.services import browser_upload, session_detection, session_videos as sv_service
from app.models.matchmaking import ReviewExclusion
from tests.test_member_dive_visibility import workspace

API_KEY = "test-api-key-1234567890abcdef"
WORKER_KEY = "test-media-worker-key-abcdef123456"
OTHER_WORKER_KEY = "test-other-worker-key-9876543210"
ORIGIN = {"Origin": "http://testserver"}


_HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
_SYNTH_MP4_PREFIX = b"SYNTHETIC-H264-MP4:"


def _make_real_mp4_bytes(tmp_path: Path, duration_s: float = 2.0, name: str = "tiny_real.mp4") -> bytes:
    """Generate a tiny real H.264 MP4 via ffmpeg when available, else a deterministic tagged payload."""
    out = tmp_path / name
    if not _HAS_FFMPEG:
        data = _SYNTH_MP4_PREFIX + f"{duration_s:.3f}".encode("ascii") + b":" + name.encode("utf-8")
        out.write_bytes(data)
        return data
    res = subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-v", "error",
            "-f", "lavfi",
            "-i", f"color=c=teal:s=160x120:d={duration_s:.1f}:r=15",
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-movflags", "+faststart",
            str(out),
        ],
        capture_output=True,
        timeout=20,
    )
    assert res.returncode == 0, f"ffmpeg failed: {res.stderr.decode('utf-8', 'replace')}"
    return out.read_bytes()


@pytest.fixture
def clip_env(workspace, monkeypatch, tmp_path):
    db, as_user, _, users, training_id = workspace
    settings = get_settings()
    monkeypatch.setattr(settings, "shared_sessions_enabled", True)
    monkeypatch.setattr(settings, "media_cache_root", str(tmp_path))

    if not _HAS_FFMPEG:
        import json as _json
        from types import SimpleNamespace as _NS

        def _fake_media_subprocess(cmd, *args, **kwargs):
            prog = str(cmd[0])
            if prog == "ffprobe":
                raw = Path(cmd[-1]).read_bytes()
                if not raw.startswith(_SYNTH_MP4_PREFIX):
                    return _NS(returncode=1, stdout=b"", stderr=b"invalid mp4")
                dur = raw[len(_SYNTH_MP4_PREFIX) :].split(b":", 1)[0].decode("ascii")
                payload = _json.dumps(
                    {
                        "streams": [
                            {"codec_type": "video", "codec_name": "h264", "width": 160, "height": 120}
                        ],
                        "format": {"duration": dur},
                    }
                ).encode("utf-8")
                return _NS(returncode=0, stdout=payload, stderr=b"")
            if prog == "ffmpeg":
                Path(cmd[-1]).write_bytes(b"\xff\xd8\xff\xe0synthetic-poster")
                return _NS(returncode=0, stdout=b"", stderr=b"")
            return subprocess.run(cmd, *args, **kwargs)

        monkeypatch.setattr(session_clips_api.subprocess, "run", _fake_media_subprocess)

    presign_calls: list[dict] = []

    def _fake_presign(bucket, key, ttl, **kw):
        presign_calls.append({"bucket": bucket, "key": key, "ttl": ttl, **kw})
        return f"https://b2.example/{bucket}/{key}?ttl={ttl}"

    monkeypatch.setattr(sv_service, "presign_get", _fake_presign)

    persisted_uploads: list[dict] = []

    def _fake_persist_original(_db, video_uuid, folder, *, register=True, source_name="original.mp4"):
        src = Path(folder) / source_name
        raw = src.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        manifest = {
            "video_uuid": video_uuid,
            "blob_sha256": sha,
            "byte_size": len(raw),
            "object_key": f"media/{sha[:2]}/{sha}",
            "storage_backend": "b2",
            "bucket": "diveanalyzer-dev-media",
            "environment": "dev",
            "media_only": True,
            "media_only_reason": "Session clip cut stored on dive record",
            "rendition_semantics": "session_clip_cut",
            "source_provenance": {"source": "session_clip_cut"},
            "ingest_impl_version": "session_clip_cut_v1",
            "codec": "h264",
            "width": 160,
            "height": 120,
        }
        persisted_uploads.append(manifest)
        return manifest

    monkeypatch.setattr(browser_upload, "persist_original", _fake_persist_original)

    agent_ok = MediaAgent(
        id="mac-media-01",
        hostname="mac-mini.local",
        api_key_sha256=hashlib.sha256(WORKER_KEY.encode()).hexdigest(),
        capabilities=["original", "poster"],
        active=True,
        leasing_enabled=True,
    )
    agent_paused = MediaAgent(
        id="mac-media-paused",
        hostname="mac-paused.local",
        api_key_sha256=hashlib.sha256(OTHER_WORKER_KEY.encode()).hexdigest(),
        capabilities=["original"],
        active=True,
        leasing_enabled=False,
    )
    db.add_all([agent_ok, agent_paused])

    admin = db.get(AppUser, users["alice"].id)
    admin.is_admin = True
    bob_user = db.get(AppUser, users["bob"].id)
    bob_user.is_admin = False
    db.flush()

    alice_diver = db.query(Diver).filter_by(canonical_name="alice").one()
    bob_diver = db.query(Diver).filter_by(canonical_name="bob").one()
    session = db.get(TrainingSession, training_id)

    video = SessionVideo(
        session_id=session.id,
        owner_user_id=admin.id,
        bucket="diveanalyzer-sessions",
        object_key="inbox/IMG_2651.MOV",
        etag="etag-v1",
        status="ready",
        recorded_at=datetime(2026, 11, 25, 17, 5, 0),
        recorded_date=date(2026, 11, 25),
        duration_seconds=1800.0,
        size_bytes=3_300_000_000,
        codec_string="hvc1.2.4.L123.B0",
        color_transfer="arib-std-b67",
        video_codec="hevc",
        width=1920,
        height=1080,
        fps=60.0,
    )
    db.add(video)
    db.commit()
    db.refresh(video)
    return {
        "db": db,
        "as_user": as_user,
        "tmp_path": tmp_path,
        "admin_id": admin.id,
        "bob_user_id": bob_user.id,
        "alice_diver_id": alice_diver.id,
        "bob_diver_id": bob_diver.id,
        "session_id": session.id,
        "video_id": video.id,
        "persisted_uploads": persisted_uploads,
        "presign_calls": presign_calls,
    }


def test_grouped_details_keep_each_diver_together_across_cursor_pages(clip_env):
    db = clip_env["db"]
    alice = clip_env["alice_diver_id"]
    bob = clip_env["bob_diver_id"]
    db.add_all([
        SessionClipCandidate(session_video_id=clip_env["video_id"], diver_id=diver_id,
                             start_s=start, end_s=start + 7, triage_status="kept")
        for diver_id, start in [(alice, 10), (bob, 20), (alice, 30), (alice, 30), (bob, 40)]
    ])
    db.commit()
    client = clip_env["as_user"]("alice")
    url = "/api/v1/clip-triage/candidates"
    params = {"tab": "incomplete", "group_by_diver": True, "limit": 2}
    clips = []
    for page_number in range(3):
        response = client.get(url, params=params)
        assert response.status_code == 200
        page = response.json()
        clips.extend(page["items"])
        assert page["has_more"] == (page_number < 2)
        params["cursor"] = page["next_cursor"]
    assert [(clip["diver_id"], clip["start_s"]) for clip in clips] == [
        (alice, 10), (alice, 30), (alice, 30), (bob, 20), (bob, 40),
    ]
    assert len({clip["id"] for clip in clips}) == 5


def test_assign_multiple_dives_then_review_by_diver_and_export_one_detection(clip_env):
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    alice, bob = clip_env["alice_diver_id"], clip_env["bob_diver_id"]
    client = clip_env["as_user"]("alice")
    url = "/api/v1/clip-triage/candidates"
    submit = {
        "detector_name": "DiveSensei", "detector_version": "v1",
        "candidates": [{"start_s": 10, "end_s": 17, "meta": {"t": 13}}],
    }
    run_url = f"/api/v1/session-videos/{video_id}/clip-runs"
    assert client.post(run_url, headers={"X-API-Key": API_KEY}, json=submit).status_code == 201
    root_id = client.get(url).json()["items"][0]["id"]
    update = {"triage_status": "kept", "diver_id": alice, "additional_diver_ids": [bob]}
    assert client.patch(f"{url}/{root_id}", headers=ORIGIN, json={**update, "additional_diver_ids": [alice]}).status_code == 422
    for _ in range(2):
        kept = client.patch(f"{url}/{root_id}", headers=ORIGIN, json=update)
        assert kept.status_code == 200, kept.text
    assignments = db.query(SessionClipCandidate).filter_by(session_video_id=video_id).all()
    assert sorted(row.diver_id for row in assignments) == sorted([alice, bob])
    assert all(row.extraction_status == "queued" and not row.publish_requested_at for row in assignments)
    assert len({row.clip_video_uuid for row in assignments}) == 2
    child = next(row for row in assignments if row.id != root_id)
    assert (child.assignment_parent_id, child.start_s, child.end_s) == (root_id, 10, 17)
    child_id = child.id

    params = {"tab": "incomplete", "chronological": True, "limit": 1}
    page = client.get(url, params=params).json()
    assert [item["id"] for item in page["items"]] == [root_id]
    next_page = client.get(url, params={**params, "cursor": page["next_cursor"]}).json()
    assert [item["id"] for item in next_page["items"]] == [child_id]
    filtered = client.get(url, params={**params, "diver_id": bob}).json()
    assert [item["id"] for item in filtered["items"]] == [child_id]

    assert client.patch(f"{url}/{root_id}", headers=ORIGIN, json={"triage_status": "rejected"}).status_code == 200
    assert client.post(run_url, headers={"X-API-Key": API_KEY}, json=submit).json()["deduped_count"] == 1
    gt = f"/api/v1/session-videos/{video_id}/clip-gt"
    for route in (gt, f"{gt}/export"):
        report = client.get(route, headers={"X-API-Key": API_KEY}).json()
        assert report["counts"] == {"positives": 1, "negatives": 0, "trimmed": 0}
        assert report["positives"][0]["candidate_id"] == root_id
        assert report["runs"][0]["recall"] == 1


def test_create_and_search_diver_then_publish_reviewed_synchro_on_low_platform(clip_env):
    db = clip_env["db"]
    roster = "/api/v1/clip-triage/divers"
    name = {"display_name": "  Éloïse   Martin "}
    assert clip_env["as_user"]("bob").post(roster, headers=ORIGIN, json=name).status_code == 403
    client = clip_env["as_user"]("alice")
    created = client.post(roster, headers=ORIGIN, json=name)
    assert created.status_code == 200, created.text
    diver = created.json()
    assert diver["display_name"] == "Éloïse Martin"
    assert client.post(roster, headers=ORIGIN, json=name).json()["id"] == diver["id"]
    db.add(DiverAlias(diver_id=diver["id"], alias="Lili", canonical_alias="lili"))
    db.commit()
    for q in ("mart eloi", "LILI"):
        assert client.get(roster, params={"q": q}).json()["items"][0]["id"] == diver["id"]

    candidate = SessionClipCandidate(
        session_video_id=clip_env["video_id"], start_s=20, end_s=27,
        extraction_status="ready", source_etag="etag-v1",
    )
    db.add(candidate)
    db.commit()
    candidate_id = candidate.id
    url = f"/api/v1/clip-triage/candidates/{candidate_id}"
    first = clip_env["alice_diver_id"]
    assignment = {"triage_status": "kept", "diver_id": first, "sync_partner_id": diver["id"]}
    assert client.patch(url, headers=ORIGIN, json={**assignment, "sync_partner_id": first}).status_code == 422
    kept = client.patch(url, headers=ORIGIN, json=assignment)
    assert kept.status_code == 200, kept.text
    assert kept.json()["sync_partner_name"] == "Éloïse Martin"
    assert kept.json()["dive_id"] is None
    filtered = client.get("/api/v1/clip-triage/candidates", params={"tab": "incomplete", "diver_id": diver["id"]}).json()
    assert [item["id"] for item in filtered["items"]] == [candidate_id]
    assert client.patch(url, headers=ORIGIN, json={"height": "5m", "platform_type": "springboard"}).status_code == 422

    # Synchro dives mandate one rating per diver before publishing.
    single_rating = client.patch(url, headers=ORIGIN, json={
        "dive_code": "103B", "height": "3m", "platform_type": "platform",
        "performance": "G", "confirm_publish": True,
    })
    assert single_rating.status_code == 422

    published = client.patch(url, headers=ORIGIN, json={
        "dive_code": "103B", "height": "3m", "platform_type": "platform",
        "performance": "G", "partner_performance": "P", "confirm_publish": True,
    })
    assert published.status_code == 200, published.text
    assert published.json()["partner_performance"] == "P"
    dive = db.get(Dive, published.json()["dive_id"])
    assert (dive.is_sync, dive.platform_type, dive.height) == (True, "platform", "3m")
    # An owner's triaged clip is shared with the club by default, like a
    # browser upload: club-only rooms, and out of automatic reviews.
    assert (dive.visibility, dive.club_members_only) == ("public", True)
    assert db.get(ReviewExclusion, dive.id).excluded is True
    # The primary diver's score is their own letter only (docs/SCORING.md);
    # the partner's letter lives on the pair, never in the phase columns.
    assert (dive.performance, dive.phase1_performance, dive.phase2_performance) == ("G", None, None)
    pair = db.get(DiveSyncPair, dive.id)
    assert (pair.evidence["rating_mode"], pair.evidence["first_diver_performance"],
            pair.evidence["second_diver_performance"]) == ("per_diver", "G", "P")
    assert (pair.first_diver_id, pair.second_diver_id, pair.complete, pair.source) == (
        first, diver["id"], True, "reviewed",
    )

    orphan_candidate = SessionClipCandidate(
        session_video_id=clip_env["video_id"], start_s=36, end_s=43,
        extraction_status="ready", source_etag="etag-v1",
    )
    db.add(orphan_candidate)
    db.commit()
    orphan_url = f"/api/v1/clip-triage/candidates/{orphan_candidate.id}"
    deposited = client.patch(
        orphan_url, headers=ORIGIN,
        json={
            "diver_id": diver["id"], "triage_status": "kept", "dive_code": "103B",
            "height": "3m", "platform_type": "platform", "performance": "G", "confirm_publish": True,
        },
    )
    assert deposited.status_code == 200, deposited.text
    orphan_dive = db.get(Dive, deposited.json()["dive_id"])
    assert orphan_dive.diver_id == diver["id"] and orphan_dive.visibility == "public" and orphan_dive.accepted_at
    orphan_edit = {"published_dive_id": orphan_dive.id, "dive_code": "104C"}
    assert client.get(orphan_url).json()["can_edit_published_details"] is True
    assert client.patch(orphan_url, headers=ORIGIN, json=orphan_edit).status_code == 200

    db.add(UserDiverAccess(user_id=clip_env["bob_user_id"], diver_id=diver["id"], access_kind="OWNER"))
    db.commit()
    assert client.get(orphan_url).json()["can_edit_published_details"] is False
    assert client.patch(orphan_url, headers=ORIGIN, json=orphan_edit).status_code == 404


def test_publish_lineup_with_two_phase_grades_on_platform(clip_env):
    db = clip_env["db"]
    candidate = SessionClipCandidate(
        session_video_id=clip_env["video_id"], start_s=45, end_s=53,
        extraction_status="ready", source_etag="etag-v1",
    )
    db.add(candidate)
    db.commit()
    client = clip_env["as_user"]("alice")
    url = f"/api/v1/clip-triage/candidates/{candidate.id}"
    assignment = {"diver_id": clip_env["alice_diver_id"], "triage_status": "kept"}
    assert client.patch(url, headers=ORIGIN, json=assignment).status_code == 200
    assert client.patch(url, headers=ORIGIN, json={"dive_code": "020C junk"}).status_code == 422
    response = client.patch(url, headers=ORIGIN, json={
        "dive_code": "020C", "height": "5m", "platform_type": "platform",
        "phase1_performance": "G", "phase2_performance": "M", "confirm_publish": True,
    })
    assert response.status_code == 200, response.text
    dive_id = response.json()["dive_id"]
    dive = db.get(Dive, dive_id)
    assert dive.is_lineup is True
    assert (dive.dive_code, dive.position, dive.direction) == ("020C", "C", None)
    assert (dive.height, dive.platform_type) == ("5m", "platform")
    assert (dive.phase1_performance, dive.phase2_performance) == ("G", "M")

    original_video_and_cut = (dive.video_uuid, response.json()["cut_revision"])
    # A delayed draft autosave cannot mutate a published dive.
    assert client.patch(url, headers=ORIGIN, json={"dive_code": "103B"}).status_code == 409
    assert client.patch(url, headers=ORIGIN, json={"published_dive_id": dive_id + 1, "dive_code": "103B"}).status_code == 409
    assert client.patch(url, headers=ORIGIN, json={"published_dive_id": dive_id, "triage_status": "pending"}).status_code == 422

    assert client.put(f"/api/v1/dives/{dive_id}", headers=ORIGIN, json={"notes": "From the library"}).status_code == 200
    details = client.get(url).json()
    assert details["can_edit_published_details"] is True
    assert details["notes"] == "From the library"

    correction = client.patch(url, headers=ORIGIN, json={
        "published_dive_id": dive_id, "dive_code": "103B", "height": "3m", "platform_type": "platform",
        "performance": "B", "phase1_performance": None, "phase2_performance": None,
    })
    assert correction.status_code == 200, correction.text
    dive = db.get(Dive, dive_id)
    assert (dive.video_uuid, correction.json()["cut_revision"]) == original_video_and_cut
    assert correction.json()["dive_id"] == dive.id and correction.json()["extraction_status"] == "published"
    assert (dive.dive_code, dive.dive_number, dive.position, dive.direction, dive.is_lineup) == ("103B", "103", "B", 1, False)
    assert (dive.height, dive.platform_type, dive.performance, dive.performance_numeric) == ("3m", "platform", "B", 1)
    assert dive.phase1_performance is None and dive.phase2_performance is None
    assert dive.notes == "From the library"

def test_submit_dedup_after_aggressive_trim_and_gt_pagination(clip_env):
    video_id = clip_env["video_id"]
    api_client = TestClient(app)
    as_user = clip_env["as_user"]

    res = api_client.get(
        "/api/v1/clip-triage/resolve-video",
        params={"filename": "IMG_2651.MOV"},
        headers={"X-API-Key": API_KEY},
    )
    assert res.status_code == 200
    assert res.json()["items"][0]["id"] == video_id

    # Push run v1.0 with intra-run overlap + out-of-range detection
    r1 = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core_detection",
            "detector_version": "v1.0",
            "candidates": [
                {"start_s": 100.0, "end_s": 110.0, "confidence": 0.91},
                {"start_s": 100.4, "end_s": 110.2, "confidence": 0.95},  # intra-run overlap
                {"start_s": 250.0, "end_s": 261.0, "confidence": 0.55},
                {"start_s": 1850.0, "end_s": 1860.0, "confidence": 0.80},  # out of range -> dropped
            ],
        },
    )
    assert r1.status_code == 201
    assert r1.json()["created_count"] == 2
    assert r1.json()["deduped_count"] == 1

    # Aggressively trim [100,110] -> [108,110] and reject #2
    admin_client = as_user("alice")
    items = admin_client.get("/api/v1/clip-triage/candidates", params={"tab": "pending"}).json()["items"]
    c1, c2 = items[0], items[1]

    keep_res = admin_client.patch(
        f"/api/v1/clip-triage/candidates/{c1['id']}",
        headers=ORIGIN,
        json={
            "diver_id": clip_env["bob_diver_id"],
            "trimmed_start_s": 108.0,
            "trimmed_end_s": 110.0,
            "triage_status": "kept",
        },
    )
    assert keep_res.status_code == 200
    admin_client.patch(
        f"/api/v1/clip-triage/candidates/{c2['id']}",
        headers=ORIGIN,
        json={"triage_status": "rejected", "reject_reason": "false_positive"},
    )

    # Identical detector rerun [100,110] MUST STILL dedup against original bounds (never recreate a duplicate!)
    r2 = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core_detection",
            "detector_version": "v1.1",
            "candidates": [
                {"start_s": 100.0, "end_s": 110.0, "confidence": 0.96},
                {"start_s": 249.5, "end_s": 261.5, "confidence": 0.50},
                {"start_s": 420.0, "end_s": 433.0, "confidence": 0.88},
            ],
        },
    )
    assert r2.status_code == 201
    assert r2.json()["created_count"] == 1
    assert r2.json()["deduped_count"] == 2
    assert r2.json()["preserved_triaged_count"] == 2

    # Paginated GT export preserves full-scope counts
    gt_p1 = api_client.get(
        f"/api/v1/session-videos/{video_id}/clip-gt",
        params={"limit": 1, "offset": 0},
        headers={"X-API-Key": API_KEY},
    ).json()
    assert gt_p1["counts"] == {"positives": 1, "negatives": 1, "trimmed": 1}
    assert gt_p1["has_more"] is True
    assert gt_p1["next_offset"] == 1


def test_ignored_clips_leave_assignment_and_stay_out_of_detector_negatives(clip_env):
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    legacy = SessionClipCandidate(
        session_video_id=video_id, start_s=5, end_s=10, skipped_at=datetime(2026, 11, 25, 18),
    )
    pending = SessionClipCandidate(session_video_id=video_id, start_s=15, end_s=20)
    rejected = SessionClipCandidate(
        session_video_id=video_id, start_s=25, end_s=30,
        triage_status="rejected", reject_reason="false_positive",
    )
    db.add_all([legacy, pending, rejected])
    db.commit()
    legacy_id, pending_id, rejected_id = legacy.id, pending.id, rejected.id
    client = clip_env["as_user"]("alice")
    queue = "/api/v1/clip-triage/candidates"
    summary_url = "/api/v1/clip-triage/summary"
    assert [row["id"] for row in client.get(queue).json()["items"]] == [pending_id]
    assert client.get(summary_url).json()["pending_count"] == 1

    response = client.patch(f"{queue}/{pending_id}", headers=ORIGIN, json={"skip": True})
    assert response.status_code == 200, response.text
    skipped = response.json()
    assert skipped["skipped_at"] and skipped["triage_status"] == "pending"
    assert skipped["reject_reason"] is None and skipped["extraction_status"] == "none"
    assert client.get(queue).json()["items"] == []
    summary = client.get(summary_url).json()
    assert summary["pending_count"] == summary["sessions"][0]["pending"] == 0
    assert summary["rejected_count"] == 1
    recent = {row["id"]: row for row in client.get(queue, params={"tab": "recent"}).json()["items"]}
    assert recent[legacy_id]["skipped_at"] and recent[pending_id]["skipped_at"]
    assert recent[rejected_id]["skipped_at"] is None

    gt_path = f"/api/v1/session-videos/{video_id}/clip-gt"
    gt = client.get(gt_path, headers={"X-API-Key": API_KEY}).json()
    assert [row["candidate_id"] for row in gt["negatives"]] == [rejected_id]

    restored = client.patch(f"{queue}/{legacy_id}", headers=ORIGIN, json={"triage_status": "pending"})
    assert restored.status_code == 200 and restored.json()["skipped_at"] is None
    assert [row["id"] for row in client.get(queue).json()["items"]] == [legacy_id]


def test_shrinking_pending_queue_with_exclude_ids_never_skips(clip_env):
    video_id = clip_env["video_id"]
    api_client = TestClient(app)
    as_user = clip_env["as_user"]

    # Push 80 distinct non-overlapping candidates (spaced 20s apart)
    cands = [{"start_s": float(i * 20), "end_s": float(i * 20 + 5)} for i in range(80)]
    r = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={"detector_name": "core", "detector_version": "v1", "candidates": cands},
    )
    assert r.status_code == 201
    assert r.json()["created_count"] == 80

    admin = as_user("alice")
    page1 = admin.get("/api/v1/clip-triage/candidates", params={"tab": "pending", "limit": 50, "offset": 0}).json()
    assert len(page1["items"]) == 50
    assert page1["has_more"] is True

    # Reject 45 items from page 1, leaving 5 locally hosted
    for item in page1["items"][:45]:
        res = admin.patch(
            f"/api/v1/clip-triage/candidates/{item['id']}",
            headers=ORIGIN,
            json={"triage_status": "rejected"},
        )
        assert res.status_code == 200

    remaining_local = [item["id"] for item in page1["items"][45:]]
    # Refetch at offset=0 with exclude_ids of the 5 locally hosted items -> gets ALL 30 remaining!
    page2 = admin.get(
        "/api/v1/clip-triage/candidates",
        params={
            "tab": "pending",
            "limit": 50,
            "offset": 0,
            "exclude_ids": ",".join(str(i) for i in remaining_local),
        },
    ).json()
    assert len(page2["items"]) == 30
    assert page2["has_more"] is False
    assert set(remaining_local).isdisjoint({i["id"] for i in page2["items"]})


def test_access_control_anti_oracle_and_non_admin_diver_masking(clip_env):
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    api_client = TestClient(app)
    as_user = clip_env["as_user"]

    api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core_detection",
            "detector_version": "v1.2",
            "candidates": [{"start_s": 30.0, "end_s": 42.0, "confidence": 0.9}],
        },
    )
    admin_cand = as_user("alice").get("/api/v1/clip-triage/candidates").json()["items"][0]

    # Non-manager Bob gets empty list, divers=[], and uniform 404 on direct candidate & video endpoints
    bob_q = as_user("bob").get("/api/v1/clip-triage/candidates").json()
    assert bob_q["items"] == []
    assert bob_q["divers"] == []
    assert as_user("bob").get(f"/api/v1/clip-triage/candidates/{admin_cand['id']}").status_code == 404
    assert as_user("bob").get("/api/v1/clip-triage/candidates/999999").status_code == 404
    assert as_user("bob").get(f"/api/v1/session-videos/{video_id}/clip-runs").status_code == 404
    assert as_user("bob").get(f"/api/v1/session-videos/{video_id}/clip-gt").status_code == 404

    # Bob owns his own video; admin assigns Alice to a clip on Bob's video -> Bob MUST NOT see Alice's name!
    bob_video = SessionVideo(
        session_id=clip_env["session_id"],
        owner_user_id=clip_env["bob_user_id"],
        bucket="diveanalyzer-sessions",
        object_key="inbox/BOB_OWN.MOV",
        status="ready",
        recorded_date=date(2026, 11, 25),
        duration_seconds=600.0,
        size_bytes=100_000,
    )
    db.add(bob_video)
    db.commit()
    db.refresh(bob_video)
    bob_video_id = bob_video.id

    as_user("bob").post(
        f"/api/v1/session-videos/{bob_video_id}/clip-runs",
        headers=ORIGIN,
        json={"detector_name": "core", "detector_version": "v1", "candidates": [{"start_s": 10.0, "end_s": 20.0}]},
    )
    bob_list = as_user("bob").get("/api/v1/clip-triage/candidates").json()
    cand_id = bob_list["items"][0]["id"]
    assert [d["id"] for d in bob_list["divers"]] == [clip_env["bob_diver_id"]]

    # Bob cannot assign Alice (403)
    assert as_user("bob").patch(
        f"/api/v1/clip-triage/candidates/{cand_id}",
        headers=ORIGIN,
        json={"diver_id": clip_env["alice_diver_id"], "triage_status": "kept"},
    ).status_code == 403

    # Admin assigns Alice on Bob's video -> Bob's list, direct GET, and GT export mask Alice's diver_id & diver_name!
    assert as_user("alice").patch(
        f"/api/v1/clip-triage/candidates/{cand_id}",
        headers=ORIGIN,
        json={"diver_id": clip_env["alice_diver_id"], "triage_status": "kept"},
    ).status_code == 200

    bob_recent = as_user("bob").get("/api/v1/clip-triage/candidates", params={"tab": "recent"}).json()["items"][0]
    assert bob_recent["diver_id"] is None
    assert bob_recent["diver_name"] is None
    bob_direct = as_user("bob").get(f"/api/v1/clip-triage/candidates/{cand_id}").json()
    assert bob_direct["diver_id"] is None
    assert bob_direct["diver_name"] is None
    bob_gt = as_user("bob").get(f"/api/v1/session-videos/{bob_video_id}/clip-gt").json()
    assert bob_gt["positives"][0]["diver_id"] is None
    assert bob_gt["positives"][0]["diver_name"] is None

    # Bob CANNOT confirm_publish on a clip assigned to Alice (403, cannot piggyback on admin's keep!)
    confirm_forbid = as_user("bob").patch(
        f"/api/v1/clip-triage/candidates/{cand_id}",
        headers=ORIGIN,
        json={"dive_code": "103B", "height": "3m", "performance": "G", "confirm_publish": True},
    )
    assert confirm_forbid.status_code == 403


def test_worker_auth_fencing_confirm_invalidation_recut_and_guardrails(clip_env, monkeypatch):
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    api_client = TestClient(app)
    as_user = clip_env["as_user"]
    mp4_2s = _make_real_mp4_bytes(clip_env["tmp_path"], duration_s=2.0, name="cut_2s.mp4")
    mp4_3s = _make_real_mp4_bytes(clip_env["tmp_path"], duration_s=3.0, name="cut_3s.mp4")

    # Candidate window is 2.5s ([500.0, 502.5]) so 2.0s and 3.0s cuts are within duration tolerance!
    api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core_detection",
            "detector_version": "v1.4",
            "candidates": [{"start_s": 500.0, "end_s": 502.5, "confidence": 0.95}],
        },
    )
    admin_client = as_user("alice")
    cand = admin_client.get("/api/v1/clip-triage/candidates").json()["items"][0]

    # Confirm at 3m, then edit height to None -> prior confirmation MUST be cleared!
    kept = admin_client.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={
            "diver_id": clip_env["bob_diver_id"],
            "dive_code": "103B",
            "height": "3m",
            "performance": "G",
            "notes": "Super appel",
            "visibility": "public",
            "triage_status": "kept",
            "confirm_publish": True,
        },
    )
    assert kept.status_code == 200
    assert kept.json()["publish_requested"] is True

    # Editing height clears publish_requested!
    cleared = admin_client.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"height": None},
    )
    assert cleared.status_code == 200
    assert cleared.json()["publish_requested"] is False

    # Worker auth binding checks: wrong key -> 403, leasing-disabled -> 403
    assert api_client.post(
        "/api/v1/media/clip-cuts/lease",
        headers={"X-API-Key": OTHER_WORKER_KEY},
        json={"agent_id": "mac-media-01", "limit": 1},
    ).status_code == 403
    assert api_client.post(
        "/api/v1/media/clip-cuts/lease",
        headers={"X-API-Key": OTHER_WORKER_KEY},
        json={"agent_id": "mac-media-paused", "limit": 1},
    ).status_code == 403

    # Valid lease includes source_etag and passes if_match to presign_get!
    lease = api_client.post(
        "/api/v1/media/clip-cuts/lease",
        headers={"X-API-Key": WORKER_KEY},
        json={"agent_id": "mac-media-01", "limit": 1},
    )
    assert lease.status_code == 200
    job1 = lease.json()["jobs"][0]
    assert job1["source_etag"] == "etag-v1"
    assert clip_env["presign_calls"][-1]["if_match"] == "etag-v1"

    # Upload guardrails: 413 oversized Content-Length, 429 busy semaphore, 507 disk full, 422 garbage
    oversized = api_client.post(
        f"/api/v1/media/clip-cuts/{cand['id']}/complete",
        headers={
            "X-API-Key": WORKER_KEY,
            "X-Media-Agent-Id": "mac-media-01",
            "X-Lease-Token": job1["lease_token"],
            "X-Cut-Revision": str(job1["cut_revision"]),
            "Content-Length": str(session_clips_api.MAX_CUT_UPLOAD_BYTES + 1),
        },
        content=b"",
    )
    assert oversized.status_code == 413

    assert session_clips_api._COMPLETE_SLOTS.acquire(blocking=False) is True
    try:
        busy = api_client.post(
            f"/api/v1/media/clip-cuts/{cand['id']}/complete",
            headers={
                "X-API-Key": WORKER_KEY,
                "X-Media-Agent-Id": "mac-media-01",
                "X-Lease-Token": job1["lease_token"],
                "X-Cut-Revision": str(job1["cut_revision"]),
            },
            content=mp4_2s,
        )
        assert busy.status_code == 429
    finally:
        session_clips_api._COMPLETE_SLOTS.release()

    orig_disk = shutil.disk_usage
    monkeypatch.setattr(shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(1000, 999, 1))
    disk_full = api_client.post(
        f"/api/v1/media/clip-cuts/{cand['id']}/complete",
        headers={
            "X-API-Key": WORKER_KEY,
            "X-Media-Agent-Id": "mac-media-01",
            "X-Lease-Token": job1["lease_token"],
            "X-Cut-Revision": str(job1["cut_revision"]),
        },
        content=mp4_2s,
    )
    assert disk_full.status_code == 507
    monkeypatch.setattr(shutil, "disk_usage", orig_disk)

    # Confirm semaphore was NOT leaked by 507!
    assert session_clips_api._COMPLETE_SLOTS.acquire(blocking=False) is True
    session_clips_api._COMPLETE_SLOTS.release()

    # Garbage bytes -> 422
    assert api_client.post(
        f"/api/v1/media/clip-cuts/{cand['id']}/complete",
        headers={
            "X-API-Key": WORKER_KEY,
            "X-Media-Agent-Id": "mac-media-01",
            "X-Lease-Token": job1["lease_token"],
            "X-Cut-Revision": str(job1["cut_revision"]),
        },
        content=b"not-a-valid-mp4",
    ).status_code == 422

    # Valid upload succeeds -> stays 'ready' because publish_requested was cleared by height edit!
    comp1 = api_client.post(
        f"/api/v1/media/clip-cuts/{cand['id']}/complete",
        headers={
            "X-API-Key": WORKER_KEY,
            "X-Media-Agent-Id": "mac-media-01",
            "X-Lease-Token": job1["lease_token"],
            "X-Cut-Revision": str(job1["cut_revision"]),
        },
        content=mp4_2s,
    )
    assert comp1.status_code == 200
    assert comp1.json()["extraction_status"] == "ready"
    assert comp1.json()["dive_id"] is None

    # Autosaving height=5m WITHOUT confirm_publish MUST NOT publish!
    autosaved = admin_client.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"height": "5m"},
    )
    assert autosaved.status_code == 200
    assert autosaved.json()["dive_id"] is None
    assert autosaved.json()["publish_requested"] is False

    # Verify old staging folder exists, then trim to trigger re-cut -> replaces cache & removes old dir!
    db.expire_all()
    old_entry = db.query(MediaCacheEntry).filter_by(rendition="original").one()
    old_dir = Path(old_entry.storage_path).parent
    assert old_dir.is_dir()
    assert not (old_dir / "metadata.json").exists()

    # Trim [500.0, 502.5] -> [500.0, 503.0] -> rotates clip_video_uuid, cleans old folder, re-queues extraction
    trimmed = admin_client.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"trimmed_start_s": 500.0, "trimmed_end_s": 503.0},
    )
    assert trimmed.status_code == 200
    assert trimmed.json()["cut_revision"] == 2
    assert trimmed.json()["extraction_status"] == "queued"
    assert not old_dir.exists()

    # Lease revision 2 and complete with matching 3.0s cut
    job2 = api_client.post(
        "/api/v1/media/clip-cuts/lease",
        headers={"X-API-Key": WORKER_KEY},
        json={"agent_id": "mac-media-01", "limit": 1},
    ).json()["jobs"][0]
    assert job2["cut_revision"] == 2
    clip_uuid = job2["clip_video_uuid"]

    # Confirm publish, then test confirm_publish=False revokes it cleanly!
    assert admin_client.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"confirm_publish": True},
    ).json()["publish_requested"] is True
    assert admin_client.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"confirm_publish": False},
    ).json()["publish_requested"] is False

    # Re-cut completes under rotated clip_video_uuid
    comp2 = api_client.post(
        f"/api/v1/media/clip-cuts/{cand['id']}/complete",
        headers={
            "X-API-Key": WORKER_KEY,
            "X-Media-Agent-Id": "mac-media-01",
            "X-Lease-Token": job2["lease_token"],
            "X-Cut-Revision": str(job2["cut_revision"]),
        },
        content=mp4_3s,
    )
    assert comp2.status_code == 200
    assert comp2.json()["extraction_status"] == "ready"

    # Verify MediaRevision + verified MediaBlobLocation
    db.expire_all()
    assert db.query(MediaRevision).filter_by(video_uuid=clip_uuid).count() >= 1
    assert db.query(MediaBlobLocation).filter_by(
        blob_sha256=clip_env["persisted_uploads"][-1]["blob_sha256"],
        verified=True,
    ).count() == 1
    # The probed length is recorded: the media migration sizes Light/HQ from it.
    from app.models.media_backbone import MediaBlob
    blob = db.get(MediaBlob, clip_env["persisted_uploads"][-1]["blob_sha256"])
    assert blob.duration_seconds is not None and float(blob.duration_seconds) > 0

    # Simulate prior sent batch -> publish allocates fresh batch suffix, then second clip reuses that held batch!
    db.add(
        BatchEmailOutbox(
            batch_id=f"clip-sv-{video_id}",
            diver_id=clip_env["bob_diver_id"],
            user_id=clip_env["bob_user_id"],
            scheduled_for=datetime.utcnow(),
            status=BatchEmailOutbox.STATUS_SENT,
        )
    )
    db.commit()

    pub = admin_client.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"confirm_publish": True},
    )
    assert pub.status_code == 200
    pdata = pub.json()
    assert pdata["extraction_status"] == "published"
    db.expire_all()
    dive = db.get(Dive, pdata["dive_id"])
    assert dive.batch_id != f"clip-sv-{video_id}"
    assert dive.batch_id.startswith(f"clip-sv-{video_id}-")
    # Pending acceptance, yet visible to the club like the triage chose.
    assert dive.visibility == "public"
    assert dive.accepted_at is None
    assert db.query(EvaluatorNote).filter_by(dive_id=dive.id).one().comment == "Super appel"
    assert db.query(BatchEmailOutbox).filter_by(batch_id=dive.batch_id, diver_id=dive.diver_id).one().status == BatchEmailOutbox.STATUS_HELD


def test_duration_mismatch_422_and_trim_mid_upload_409(clip_env, monkeypatch):
    video_id = clip_env["video_id"]
    api_client = TestClient(app)
    as_user = clip_env["as_user"]
    mp4_1s = _make_real_mp4_bytes(clip_env["tmp_path"], duration_s=1.0, name="short_1s.mp4")

    # 12-second candidate
    api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core",
            "detector_version": "v1",
            "candidates": [{"start_s": 20.0, "end_s": 32.0}],
        },
    )
    admin = as_user("alice")
    cand = admin.get("/api/v1/clip-triage/candidates").json()["items"][0]
    admin.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"diver_id": clip_env["alice_diver_id"], "triage_status": "kept"},
    )
    job = api_client.post(
        "/api/v1/media/clip-cuts/lease",
        headers={"X-API-Key": WORKER_KEY},
        json={"agent_id": "mac-media-01", "limit": 1},
    ).json()["jobs"][0]

    # Uploading a 1.0s clip for a 12.0s leased window MUST be rejected with 422!
    mismatch = api_client.post(
        f"/api/v1/media/clip-cuts/{cand['id']}/complete",
        headers={
            "X-API-Key": WORKER_KEY,
            "X-Media-Agent-Id": "mac-media-01",
            "X-Lease-Token": job["lease_token"],
            "X-Cut-Revision": str(job["cut_revision"]),
        },
        content=mp4_1s,
    )
    assert mismatch.status_code == 422

    # Trim during upload (simulated inside persist_original) -> final commit MUST return 409 & clean staging!
    mp4_12s = _make_real_mp4_bytes(clip_env["tmp_path"], duration_s=11.5, name="full_11_5s.mp4")
    orig_persist = browser_upload.persist_original

    def _persist_with_mid_trim(_db, video_uuid, folder, *, register=True, source_name="original.mp4"):
        manifest = orig_persist(_db, video_uuid, folder, register=register, source_name=source_name)
        # Simulate user trimming the clip while B2 upload was in flight!
        res = admin.patch(
            f"/api/v1/clip-triage/candidates/{cand['id']}",
            headers=ORIGIN,
            json={"trimmed_start_s": 21.0, "trimmed_end_s": 31.0},
        )
        assert res.status_code == 200
        return manifest

    monkeypatch.setattr(browser_upload, "persist_original", _persist_with_mid_trim)
    raced = api_client.post(
        f"/api/v1/media/clip-cuts/{cand['id']}/complete",
        headers={
            "X-API-Key": WORKER_KEY,
            "X-Media-Agent-Id": "mac-media-01",
            "X-Lease-Token": job["lease_token"],
            "X-Cut-Revision": str(job["cut_revision"]),
        },
        content=mp4_12s,
    )
    assert raced.status_code == 409
    staging_root = clip_env["tmp_path"] / "session-clips"
    assert list(staging_root.glob("cand-*")) == []


def test_exhausted_expired_lease_transitions_to_failed(clip_env):
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    api_client = TestClient(app)
    as_user = clip_env["as_user"]

    api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core_detection",
            "detector_version": "v1.5",
            "candidates": [{"start_s": 10.0, "end_s": 22.0}],
        },
    )
    admin_client = as_user("alice")
    cand = admin_client.get("/api/v1/clip-triage/candidates").json()["items"][0]
    admin_client.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"diver_id": clip_env["alice_diver_id"], "triage_status": "kept"},
    )

    row = db.get(SessionClipCandidate, cand["id"])
    row.extraction_status = "extracting"
    row.extraction_attempts = 5
    row.claimed_until = datetime.utcnow() - timedelta(minutes=10)
    db.commit()

    lease = api_client.post(
        "/api/v1/media/clip-cuts/lease",
        headers={"X-API-Key": WORKER_KEY},
        json={"agent_id": "mac-media-01", "limit": 1},
    )
    assert lease.status_code == 200
    assert lease.json()["jobs"] == []

    db.expire_all()
    refreshed = db.get(SessionClipCandidate, cand["id"])
    assert refreshed.extraction_status == "failed"
    assert refreshed.lease_token is None


def test_trim_a_b_a_rotates_revision_and_inactive_confirmer_blocks_deferred_publish(clip_env):
    from app.services.media_backbone import resolve_media_revision_location

    db = clip_env["db"]
    video_id = clip_env["video_id"]
    api_client = TestClient(app)
    as_user = clip_env["as_user"]
    mp4_a = _make_real_mp4_bytes(clip_env["tmp_path"], duration_s=2.0, name="aba_a.mp4")
    mp4_b = _make_real_mp4_bytes(clip_env["tmp_path"], duration_s=3.0, name="aba_b.mp4")
    sha_a = hashlib.sha256(mp4_a).hexdigest()

    # 1. Start at trim A [10, 12], cut A
    api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={"detector_name": "core", "detector_version": "v1", "candidates": [{"start_s": 10.0, "end_s": 12.0}]},
    )
    admin = as_user("alice")
    cand = admin.get("/api/v1/clip-triage/candidates").json()["items"][0]
    admin.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"diver_id": clip_env["bob_diver_id"], "dive_code": "103B", "height": "3m", "performance": "G", "triage_status": "kept"},
    )
    j1 = api_client.post("/api/v1/media/clip-cuts/lease", headers={"X-API-Key": WORKER_KEY}, json={"agent_id": "mac-media-01"}).json()["jobs"][0]
    assert api_client.post(
        f"/api/v1/media/clip-cuts/{cand['id']}/complete",
        headers={"X-API-Key": WORKER_KEY, "X-Media-Agent-Id": "mac-media-01", "X-Lease-Token": j1["lease_token"], "X-Cut-Revision": str(j1["cut_revision"])},
        content=mp4_a,
    ).status_code == 200

    # 2. Trim to B [10, 13], cut B
    admin.patch(f"/api/v1/clip-triage/candidates/{cand['id']}", headers=ORIGIN, json={"trimmed_start_s": 10.0, "trimmed_end_s": 13.0})
    j2 = api_client.post("/api/v1/media/clip-cuts/lease", headers={"X-API-Key": WORKER_KEY}, json={"agent_id": "mac-media-01"}).json()["jobs"][0]
    assert api_client.post(
        f"/api/v1/media/clip-cuts/{cand['id']}/complete",
        headers={"X-API-Key": WORKER_KEY, "X-Media-Agent-Id": "mac-media-01", "X-Lease-Token": j2["lease_token"], "X-Cut-Revision": str(j2["cut_revision"])},
        content=mp4_b,
    ).status_code == 200

    # 3. Return to trim A [10, 12], confirm publish as Alice, then deactivate Alice before cut A completes!
    admin.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"trimmed_start_s": 10.0, "trimmed_end_s": 12.0, "confirm_publish": True},
    )
    j3 = api_client.post("/api/v1/media/clip-cuts/lease", headers={"X-API-Key": WORKER_KEY}, json={"agent_id": "mac-media-01"}).json()["jobs"][0]
    assert j3["clip_video_uuid"] != j1["clip_video_uuid"]
    assert j3["clip_video_uuid"] != j2["clip_video_uuid"]

    # Deactivate Alice before cut completes -> deferred publication MUST refuse (stays 'ready', no Dive!)
    alice = db.get(AppUser, clip_env["admin_id"])
    alice.is_active = False
    db.commit()

    c3 = api_client.post(
        f"/api/v1/media/clip-cuts/{cand['id']}/complete",
        headers={"X-API-Key": WORKER_KEY, "X-Media-Agent-Id": "mac-media-01", "X-Lease-Token": j3["lease_token"], "X-Cut-Revision": str(j3["cut_revision"])},
        content=mp4_a,
    )
    assert c3.status_code == 200
    assert c3.json()["extraction_status"] == "ready"
    assert c3.json()["dive_id"] is None

    # Latest revision for j3's clip_video_uuid resolves strictly to byte-identical A (never B!)
    db.expire_all()
    loc = resolve_media_revision_location(db, j3["clip_video_uuid"], "dev")
    assert loc is not None
    assert loc.blob_sha256 == sha_a

    # Invalidated confirmation MUST clear publish_requested & claimed_by so clip re-enters 'incomplete'!
    refreshed = db.get(SessionClipCandidate, cand["id"])
    assert refreshed.publish_requested_at is None
    assert refreshed.publish_requested_by_user_id is None
    assert refreshed.claimed_by is None

    # Reactivate Alice -> clip is visible in To Complete with publish_requested=False and can be reconfirmed!
    alice = db.get(AppUser, clip_env["admin_id"])
    alice.is_active = True
    db.commit()
    admin = as_user("alice")
    inc_items = admin.get("/api/v1/clip-triage/candidates", params={"tab": "incomplete"}).json()["items"]
    matching = [it for it in inc_items if it["id"] == cand["id"]]
    assert len(matching) == 1
    assert matching[0]["publish_requested"] is False
    assert matching[0]["extraction_status"] == "ready"
    repub = admin.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"confirm_publish": True},
    )
    assert repub.status_code == 200
    assert repub.json()["extraction_status"] == "published"
    assert repub.json()["dive_id"] is not None


def test_short_lease_rejects_4s_upload_with_422(clip_env):
    video_id = clip_env["video_id"]
    api_client = TestClient(app)
    as_user = clip_env["as_user"]
    mp4_4s = _make_real_mp4_bytes(clip_env["tmp_path"], duration_s=4.0, name="too_long_4s.mp4")

    api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={"detector_name": "core", "detector_version": "v1", "candidates": [{"start_s": 40.0, "end_s": 41.0}]},
    )
    admin = as_user("alice")
    cand = admin.get("/api/v1/clip-triage/candidates").json()["items"][0]
    admin.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"diver_id": clip_env["alice_diver_id"], "triage_status": "kept"},
    )
    job = api_client.post("/api/v1/media/clip-cuts/lease", headers={"X-API-Key": WORKER_KEY}, json={"agent_id": "mac-media-01"}).json()["jobs"][0]
    res = api_client.post(
        f"/api/v1/media/clip-cuts/{cand['id']}/complete",
        headers={"X-API-Key": WORKER_KEY, "X-Media-Agent-Id": "mac-media-01", "X-Lease-Token": job["lease_token"], "X-Cut-Revision": str(job["cut_revision"])},
        content=mp4_4s,
    )
    assert res.status_code == 422


def test_dedup_beyond_2000_historical_rows_preserves_rejected_clip(clip_env):
    """Detector reruns on a video with >2,000 historical candidates never recreate rejected clips."""
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    video = db.get(SessionVideo, video_id)
    video.duration_seconds = 100_000.0
    db.flush()

    now = datetime.utcnow()
    # Seed 2,001 non-overlapping historical candidates spanning [0, 80040s], with #2001 rejected!
    rows = [
        SessionClipCandidate(
            session_video_id=video_id,
            start_s=float(i * 40),
            end_s=float(i * 40 + 10),
            triage_status="rejected" if i == 2000 else "pending",
            reject_reason="false_positive" if i == 2000 else None,
            extraction_status="none",
            visibility="private",
            created_at=now,
            updated_at=now,
        )
        for i in range(2001)
    ]
    db.bulk_save_objects(rows)
    db.commit()

    api_client = TestClient(app)
    rerun = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core_detection",
            "detector_version": "v2",
            "candidates": [
                {"start_s": 0.0, "end_s": 10.0},
                {"start_s": 80000.0, "end_s": 80010.0},
            ],
        },
    )
    assert rerun.status_code == 201
    body = rerun.json()
    assert body["created_count"] == 0
    assert body["deduped_count"] == 2
    assert body["preserved_triaged_count"] == 1
    assert db.query(SessionClipCandidate).filter_by(session_video_id=video_id).count() == 2001


def test_keyset_cursor_pagination_reaches_all_151_incomplete_and_shrinking_pending(clip_env):
    """Keyset cursor pagination traverses >150 incomplete clips and shrinking pending queues with zero skips."""
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    video = db.get(SessionVideo, video_id)
    video.duration_seconds = 20_000.0
    db.flush()

    base = datetime(2026, 11, 25, 12, 0, 0)
    # 151 kept incomplete clips (same & distinct timestamps)
    inc_rows = [
        SessionClipCandidate(
            session_video_id=video_id,
            start_s=float(i * 20),
            end_s=float(i * 20 + 8),
            diver_id=clip_env["alice_diver_id"],
            triage_status="kept",
            extraction_status="queued",
            visibility="private",
            created_at=base,
            updated_at=base + timedelta(seconds=i // 3),
        )
        for i in range(151)
    ]
    db.bulk_save_objects(inc_rows)
    db.commit()

    admin = clip_env["as_user"]("alice")
    seen_ids: list[int] = []
    cursor = None
    pages = 0
    while True:
        params = {"tab": "incomplete", "limit": 50}
        if cursor:
            params["cursor"] = cursor
        resp = admin.get("/api/v1/clip-triage/candidates", params=params)
        assert resp.status_code == 200
        data = resp.json()
        pages += 1
        seen_ids.extend(it["id"] for it in data["items"])
        if not data["has_more"]:
            assert data["next_cursor"] is None
            break
        assert data["next_cursor"]
        cursor = data["next_cursor"]
        assert pages <= 5

    assert pages == 4
    assert len(seen_ids) == 151
    assert len(set(seen_ids)) == 151

    # Shrinking pending queue: 65 pending clips -> reject first 45 -> cursor from page 1 yields remaining 15!
    pend_rows = [
        SessionClipCandidate(
            session_video_id=video_id,
            start_s=float(5000 + i * 20),
            end_s=float(5000 + i * 20 + 8),
            triage_status="pending",
            extraction_status="none",
            visibility="private",
            created_at=base,
            updated_at=base,
        )
        for i in range(65)
    ]
    db.bulk_save_objects(pend_rows)
    db.commit()

    p1 = admin.get("/api/v1/clip-triage/candidates", params={"tab": "pending", "limit": 50}).json()
    assert len(p1["items"]) == 50
    assert p1["has_more"] is True
    cur1 = p1["next_cursor"]
    assert cur1

    # Reject 45 of the first 50 clips while holding cur1
    for it in p1["items"][:45]:
        r = admin.patch(
            f"/api/v1/clip-triage/candidates/{it['id']}",
            headers=ORIGIN,
            json={"triage_status": "rejected", "reject_reason": "false_positive"},
        )
        assert r.status_code == 200

    p2 = admin.get("/api/v1/clip-triage/candidates", params={"tab": "pending", "limit": 50, "cursor": cur1}).json()
    assert len(p2["items"]) == 15
    assert p2["has_more"] is False
    p1_ids = {it["id"] for it in p1["items"]}
    assert all(it["id"] not in p1_ids for it in p2["items"])


def test_non_finite_json_run_params_return_422_never_500(clip_env):
    """Raw JSON overflow literals like 1e400 return clean HTTP 422 instead of 500."""
    video_id = clip_env["video_id"]
    api_client = TestClient(app)
    headers = {"X-API-Key": API_KEY, "Content-Type": "application/json"}

    r1 = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers=headers,
        content='{"detector_name":"core","detector_version":"v1","params_json":{"x":1e400},"candidates":[]}',
    )
    assert r1.status_code == 422

    r2 = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers=headers,
        content='{"detector_name":"core","detector_version":"v1","candidates":[{"start_s":1e400,"end_s":12.0}]}',
    )
    assert r2.status_code == 422

    r3 = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers=headers,
        content='{"detector_name":"core","detector_version":"v1","candidates":[{"start_s":1.0,"end_s":12.0,"meta":{"bad":1e400}}]}',
    )
    assert r3.status_code == 422

    # Malformed cursors with non-finite integers/floats or booleans MUST return 422, never 500!
    import base64

    admin = clip_env["as_user"]("alice")
    for raw_cursor_json in (
        '{"t":"incomplete","u":"2026-11-25T12:00:00","id":1e400}',
        '{"t":"incomplete","u":"2026-11-25T12:00:00","id":true}',
        '{"t":"pending","sk":0,"rn":0,"ra":"2026-11-25T12:00:00","vid":1,"s":1e400,"id":1}',
    ):
        tok = base64.urlsafe_b64encode(raw_cursor_json.encode()).decode().rstrip("=")
        tab = "pending" if '"pending"' in raw_cursor_json else "incomplete"
        resp = admin.get("/api/v1/clip-triage/candidates", params={"tab": tab, "cursor": tok})
        assert resp.status_code == 422


def test_revoked_source_access_and_deleted_confirmer_block_publish_and_clear_confirmation(clip_env):
    """Deferred publish revalidates BOTH source-video permission and confirmer existence, clearing stale confirmation."""
    db = clip_env["db"]
    api_client = TestClient(app)
    as_user = clip_env["as_user"]
    mp4_2s = _make_real_mp4_bytes(clip_env["tmp_path"], duration_s=2.0, name="revoked_2s.mp4")

    # Bob owns this recording; admin Alice confirms a clip for Alice's OWN diver, then loses admin role!
    bob_video = SessionVideo(
        session_id=clip_env["session_id"],
        owner_user_id=clip_env["bob_user_id"],
        bucket="diveanalyzer-sessions",
        object_key="inbox/BOB_ONLY.MOV",
        etag="etag-bob-v1",
        status="ready",
        recorded_at=datetime(2026, 11, 25, 18, 0, 0),
        recorded_date=datetime(2026, 11, 25).date(),
        duration_seconds=300.0,
    )
    db.add(bob_video)
    db.commit()
    bob_video_id = bob_video.id

    api_client.post(
        f"/api/v1/session-videos/{bob_video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core",
            "detector_version": "v1",
            "candidates": [
                {"start_s": 10.0, "end_s": 12.0},
                {"start_s": 30.0, "end_s": 32.0},
            ],
        },
    )
    admin = as_user("alice")
    items = admin.get(
        "/api/v1/clip-triage/candidates", params={"session_video_id": bob_video_id}
    ).json()["items"]
    cand1_id, cand2_id = items[0]["id"], items[1]["id"]

    # Case 1: Admin Alice confirms publish for her OWN diver on Bob's video, then loses admin rights!
    r_confirm = admin.patch(
        f"/api/v1/clip-triage/candidates/{cand1_id}",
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
    assert r_confirm.status_code == 200

    # Case 2: Confirm cand2, then simulate confirmer deleted (ON DELETE SET NULL -> user_id=None, at!=None)
    assert admin.patch(
        f"/api/v1/clip-triage/candidates/{cand2_id}",
        headers=ORIGIN,
        json={
            "diver_id": clip_env["bob_diver_id"],
            "dive_code": "105B",
            "height": "3m",
            "performance": "G",
            "triage_status": "kept",
            "confirm_publish": True,
        },
    ).status_code == 200

    jobs = api_client.post(
        "/api/v1/media/clip-cuts/lease",
        headers={"X-API-Key": WORKER_KEY},
        json={"agent_id": "mac-media-01", "limit": 2},
    ).json()["jobs"]
    jobs_by_id = {j["candidate_id"]: j for j in jobs}

    # Demote Alice (loses access to Bob's recording even though she still owns alice_diver_id!)
    alice = db.get(AppUser, clip_env["admin_id"])
    alice.is_admin = False
    # Simulate deleted confirmer on cand2 (ON DELETE SET NULL)
    c2_row = db.get(SessionClipCandidate, cand2_id)
    c2_row.publish_requested_by_user_id = None
    db.commit()

    # Before complete, API already reports cand2 as publish_requested=False (not falsely confirmed!)
    bob_client = as_user("bob")
    c2_before = bob_client.get(f"/api/v1/clip-triage/candidates/{cand2_id}").json()
    assert c2_before["publish_requested"] is False

    # Complete both cuts: NEITHER may publish, and BOTH must clear publish_requested_at & claimed_at!
    for cid in (cand1_id, cand2_id):
        job = jobs_by_id[cid]
        res = api_client.post(
            f"/api/v1/media/clip-cuts/{cid}/complete",
            headers={
                "X-API-Key": WORKER_KEY,
                "X-Media-Agent-Id": "mac-media-01",
                "X-Lease-Token": job["lease_token"],
                "X-Cut-Revision": str(job["cut_revision"]),
            },
            content=mp4_2s,
        )
        assert res.status_code == 200
        assert res.json()["extraction_status"] == "ready"
        assert res.json()["dive_id"] is None

    db.expire_all()
    for cid in (cand1_id, cand2_id):
        row = db.get(SessionClipCandidate, cid)
        assert row.dive_id is None
        assert row.publish_requested_at is None
        assert row.publish_requested_by_user_id is None
        assert row.claimed_at is None
        assert row.claimed_by is None

    # Restore Alice admin status for fixture hygiene
    alice = db.get(AppUser, clip_env["admin_id"])
    alice.is_admin = True
    db.commit()


def test_dedup_keyset_pagination_loops_past_500_overlapping_rows_in_one_window(clip_env):
    """More than 500 historical rows inside a single merged time window still deduplicate cleanly."""
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    now = datetime.utcnow()
    # Seed 520 rows inside [10.0, 22.0] with the 520th row rejected at exact [15.0, 20.0]
    rows = [
        SessionClipCandidate(
            session_video_id=video_id,
            start_s=10.0 if i < 519 else 15.0,
            end_s=11.0 if i < 519 else 20.0,
            triage_status="rejected" if i == 519 else "pending",
            reject_reason="false_positive" if i == 519 else None,
            extraction_status="none",
            visibility="private",
            created_at=now,
            updated_at=now,
        )
        for i in range(520)
    ]
    db.bulk_save_objects(rows)
    db.commit()

    api_client = TestClient(app)
    rerun = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core",
            "detector_version": "v2",
            "candidates": [{"start_s": 15.0, "end_s": 20.0}],
        },
    )
    assert rerun.status_code == 201
    assert rerun.json()["created_count"] == 0
    assert rerun.json()["deduped_count"] == 1
    assert rerun.json()["preserved_triaged_count"] == 1


def test_diver_scoping_blocks_non_admin_edits_and_masks_other_diver_metadata_and_gt(clip_env):
    """A non-admin video owner cannot read or edit another diver's candidate metadata or GT fields."""
    db = clip_env["db"]
    api_client = TestClient(app)
    as_user = clip_env["as_user"]

    bob_video = SessionVideo(
        session_id=clip_env["session_id"],
        owner_user_id=clip_env["bob_user_id"],
        bucket="diveanalyzer-sessions",
        object_key="inbox/BOB_SCOPED.MOV",
        etag="etag-bob-scoped",
        status="ready",
        recorded_at=datetime(2026, 11, 25, 19, 0, 0),
        recorded_date=datetime(2026, 11, 25).date(),
        duration_seconds=300.0,
    )
    db.add(bob_video)
    db.commit()
    bob_video_id = bob_video.id

    api_client.post(
        f"/api/v1/session-videos/{bob_video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={"detector_name": "core", "detector_version": "v1", "candidates": [{"start_s": 10.0, "end_s": 15.0}]},
    )

    admin = as_user("alice")
    cand = admin.get(
        "/api/v1/clip-triage/candidates", params={"session_video_id": bob_video_id}
    ).json()["items"][0]
    # Admin assigns clip to Alice's diver with private metadata.
    kept = admin.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={
            "diver_id": clip_env["alice_diver_id"],
            "dive_code": "103B",
            "height": "3m",
            "performance": "G",
            "notes": "Private Alice note",
            "triage_status": "kept",
        },
    )
    assert kept.status_code == 200

    # Non-admin Bob owns the recording -> reads MUST mask Alice's diver metadata & GT fields!
    bob = as_user("bob")
    read_one = bob.get(f"/api/v1/clip-triage/candidates/{cand['id']}").json()
    assert read_one["diver_id"] is None
    assert read_one["diver_name"] is None
    assert read_one["dive_code"] is None
    assert read_one["height"] is None
    assert read_one["performance"] is None
    assert read_one["notes"] is None
    assert read_one["dive_id"] is None

    gt = bob.get(f"/api/v1/session-videos/{bob_video_id}/clip-gt").json()
    assert len(gt["positives"]) == 1
    pos = gt["positives"][0]
    assert pos["diver_id"] is None
    assert pos["dive_code"] is None
    assert pos["height"] is None
    assert pos["performance"] is None
    assert pos["dive_id"] is None

    # Bob MUST NOT edit Alice's diver metadata, steal/reassign diver_id in one PATCH, or retry extraction (403)!
    for bad_patch in (
        {"dive_code": "201C"},
        {"height": "5m"},
        {"performance": "B"},
        {"notes": "tampered"},
        {"visibility": "public"},
        {"diver_id": clip_env["bob_diver_id"]},
        {
            "diver_id": clip_env["bob_diver_id"],
            "dive_code": "201C",
            "height": "3m",
            "performance": "G",
            "triage_status": "kept",
            "confirm_publish": True,
        },
        {"diver_id": None, "triage_status": "pending"},
    ):
        r = bob.patch(f"/api/v1/clip-triage/candidates/{cand['id']}", headers=ORIGIN, json=bad_patch)
        assert r.status_code == 403

    r_retry = bob.post(
        f"/api/v1/clip-triage/candidates/{cand['id']}/retry-extraction", headers=ORIGIN
    )
    assert r_retry.status_code == 403

    # Bob CAN still perform source-video triage (trim bounds) without altering Alice's metadata!
    r_trim = bob.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"trimmed_start_s": 10.5, "trimmed_end_s": 14.5},
    )
    assert r_trim.status_code == 200


def test_missing_etag_not_leased_and_does_not_starve_valid_video(clip_env):
    """A ready video missing its source ETag is never leased and cannot starve valid queued cuts."""
    db = clip_env["db"]
    api_client = TestClient(app)
    as_user = clip_env["as_user"]

    no_etag_video = SessionVideo(
        session_id=clip_env["session_id"],
        owner_user_id=clip_env["admin_id"],
        bucket="diveanalyzer-sessions",
        object_key="inbox/NO_ETAG.MOV",
        etag=None,
        status="ready",
        recorded_at=datetime(2026, 11, 25, 16, 0, 0),
        recorded_date=datetime(2026, 11, 25).date(),
        duration_seconds=300.0,
    )
    db.add(no_etag_video)
    db.commit()
    no_etag_video_id = no_etag_video.id

    # Queue older clip on missing-ETag video AND newer clip on valid-ETag video.
    api_client.post(
        f"/api/v1/session-videos/{no_etag_video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={"detector_name": "core", "detector_version": "v1", "candidates": [{"start_s": 5.0, "end_s": 10.0}]},
    )
    api_client.post(
        f"/api/v1/session-videos/{clip_env['video_id']}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={"detector_name": "core", "detector_version": "v1", "candidates": [{"start_s": 15.0, "end_s": 20.0}]},
    )
    admin = as_user("alice")
    c_no_etag = admin.get(
        "/api/v1/clip-triage/candidates", params={"session_video_id": no_etag_video_id}
    ).json()["items"][0]
    c_valid = admin.get(
        "/api/v1/clip-triage/candidates", params={"session_video_id": clip_env["video_id"]}
    ).json()["items"][0]
    for cid in (c_no_etag["id"], c_valid["id"]):
        assert admin.patch(
            f"/api/v1/clip-triage/candidates/{cid}",
            headers=ORIGIN,
            json={"diver_id": clip_env["alice_diver_id"], "triage_status": "kept"},
        ).status_code == 200

    # Leasing limit=1 MUST skip the missing-ETag video and lease the valid-ETag video!
    leased = api_client.post(
        "/api/v1/media/clip-cuts/lease",
        headers={"X-API-Key": WORKER_KEY},
        json={"agent_id": "mac-media-01", "limit": 1},
    ).json()["jobs"]
    assert len(leased) == 1
    assert leased[0]["candidate_id"] == c_valid["id"]
    assert leased[0]["source_etag"] == "etag-v1"

    # Next lease returns empty (missing-ETag clip stays queued, never leased without ETag).
    leased2 = api_client.post(
        "/api/v1/media/clip-cuts/lease",
        headers={"X-API-Key": WORKER_KEY},
        json={"agent_id": "mac-media-01", "limit": 2},
    ).json()["jobs"]
    assert leased2 == []

    # If source video loses its ETag mid-lease, heartbeat fails with 409!
    v_valid = db.get(SessionVideo, clip_env["video_id"])
    v_valid.etag = None
    db.commit()
    hb = api_client.post(
        f"/api/v1/media/clip-cuts/{c_valid['id']}/heartbeat",
        headers={"X-API-Key": WORKER_KEY},
        json={
            "agent_id": "mac-media-01",
            "lease_token": leased[0]["lease_token"],
            "cut_revision": leased[0]["cut_revision"],
        },
    )
    assert hb.status_code == 409


def test_clip_runs_and_triage_divers_explicit_pagination_and_search(clip_env):
    """Both clip-runs and clip-triage/divers expose explicit counts, continuation, and search."""
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    api_client = TestClient(app)

    for i in range(3):
        r = api_client.post(
            f"/api/v1/session-videos/{video_id}/clip-runs",
            headers={"X-API-Key": API_KEY},
            json={
                "detector_name": "core",
                "detector_version": f"v{i + 1}",
                "candidates": [{"start_s": float(10 + i * 20), "end_s": float(15 + i * 20)}],
            },
        )
        assert r.status_code == 201

    p1 = api_client.get(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        params={"limit": 2, "offset": 0},
    ).json()
    assert p1["total_runs"] == 3
    assert len(p1["runs"]) == 2
    assert p1["has_more"] is True
    assert p1["next_offset"] == 2

    p2 = api_client.get(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        params={"limit": 2, "offset": p1["next_offset"]},
    ).json()
    assert p2["total_runs"] == 3
    assert len(p2["runs"]) == 1
    assert p2["has_more"] is False
    assert p2["next_offset"] is None

    gt = api_client.get(
        f"/api/v1/session-videos/{video_id}/clip-gt",
        headers={"X-API-Key": API_KEY},
    ).json()
    assert gt["runs_total"] == 3
    assert gt["runs_has_more"] is False

    # Seed extra divers and test searchable paginated /clip-triage/divers
    for idx in range(5):
        db.add(Diver(display_name=f"Zed Diver {idx}", canonical_name=f"zed diver {idx}"))
    db.commit()

    admin = clip_env["as_user"]("alice")
    d1 = admin.get("/api/v1/clip-triage/divers", params={"limit": 3, "offset": 0}).json()
    assert d1["total"] >= 7
    assert len(d1["items"]) == 3
    assert d1["has_more"] is True
    assert d1["next_offset"] == 3

    d_search = admin.get("/api/v1/clip-triage/divers", params={"q": "Zed Diver 4"}).json()
    assert d_search["total"] == 1
    assert d_search["items"][0]["display_name"] == "Zed Diver 4"
    assert d_search["has_more"] is False

    # Paginated & searchable /clip-triage/sessions (and explicit summary continuation)
    s1 = TrainingSession(date=date(2026, 11, 20))
    s2 = TrainingSession(date=date(2026, 11, 21))
    db.add_all([s1, s2])
    db.flush()
    v1 = SessionVideo(
        session_id=s1.id,
        owner_user_id=clip_env["admin_id"],
        bucket="diveanalyzer-sessions",
        object_key="inbox/S1.MOV",
        etag="etag-s1",
        status="ready",
        recorded_date=s1.date,
        duration_seconds=300.0,
    )
    v2 = SessionVideo(
        session_id=s2.id,
        owner_user_id=clip_env["admin_id"],
        bucket="diveanalyzer-sessions",
        object_key="inbox/S2.MOV",
        etag="etag-s2",
        status="ready",
        recorded_date=s2.date,
        duration_seconds=300.0,
    )
    db.add_all([v1, v2])
    db.flush()
    now = datetime.utcnow()
    db.add_all(
        [
            SessionClipCandidate(
                session_video_id=v1.id, start_s=5.0, end_s=10.0, triage_status="pending",
                extraction_status="none", visibility="private", created_at=now, updated_at=now,
            ),
            SessionClipCandidate(
                session_video_id=v2.id, start_s=5.0, end_s=10.0, triage_status="pending",
                extraction_status="none", visibility="private", created_at=now, updated_at=now,
            ),
        ]
    )
    db.commit()

    sess_p1 = admin.get("/api/v1/clip-triage/sessions", params={"limit": 2, "offset": 0}).json()
    assert sess_p1["total"] == 3
    assert len(sess_p1["items"]) == 2
    assert sess_p1["has_more"] is True
    assert sess_p1["next_offset"] == 2

    sess_p2 = admin.get("/api/v1/clip-triage/sessions", params={"limit": 2, "offset": 2}).json()
    assert len(sess_p2["items"]) == 1
    assert sess_p2["has_more"] is False

    sess_q = admin.get("/api/v1/clip-triage/sessions", params={"q": "2026-11-20"}).json()
    assert sess_q["total"] == 1
    assert sess_q["items"][0]["date"] == "2026-11-20"


def test_gt_streaming_export_chunks_masking_and_runs(clip_env, monkeypatch):
    """Streaming GT export emits complete session_clip_gt_v1 JSON across multiple keyset chunks and respects diver masking."""
    from app.services import session_clip_triage as triage

    monkeypatch.setattr(triage, "GT_STREAM_CHUNK_SIZE", 2)
    monkeypatch.setattr(triage, "GT_STREAM_RUN_CHUNK_SIZE", 1)

    video_id = clip_env["video_id"]
    admin = clip_env["as_user"]("alice")
    api_client = TestClient(app)

    # Bob owns the recording; Alice (admin) assigns 3 kept clips (1 Bob, 2 Alice) and 3 rejected clips across 2 runs.
    db = clip_env["db"]
    vid = db.get(SessionVideo, video_id)
    vid.owner_user_id = clip_env["bob_user_id"]
    db.commit()

    r1 = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core",
            "detector_version": "v1",
            "candidates": [
                {"start_s": 10.0, "end_s": 16.0, "confidence": 0.9},
                {"start_s": 40.0, "end_s": 46.0, "confidence": 0.8},
                {"start_s": 70.0, "end_s": 76.0, "confidence": 0.7},
            ],
        },
    )
    assert r1.status_code == 201
    r2 = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core",
            "detector_version": "v2",
            "candidates": [
                {"start_s": 100.0, "end_s": 106.0, "confidence": 0.6},
                {"start_s": 130.0, "end_s": 136.0, "confidence": 0.5},
                {"start_s": 160.0, "end_s": 166.0, "confidence": 0.4},
            ],
        },
    )
    assert r2.status_code == 201

    cands = sorted(
        admin.get("/api/v1/clip-triage/candidates", params={"tab": "pending", "limit": 20}).json()["items"],
        key=lambda c: c["start_s"],
    )
    assert len(cands) == 6
    # Keep 0 (Bob), 1 (Alice), 2 (Alice + trimmed); reject 3, 4, 5.
    assert admin.patch(
        f"/api/v1/clip-triage/candidates/{cands[0]['id']}",
        json={"triage_status": "kept", "diver_id": clip_env["bob_diver_id"], "dive_code": "101C", "height": "3m", "performance": "G"},
    ).status_code == 200
    assert admin.patch(
        f"/api/v1/clip-triage/candidates/{cands[1]['id']}",
        json={"triage_status": "kept", "diver_id": clip_env["alice_diver_id"], "dive_code": "201B", "height": "3m", "performance": "M"},
    ).status_code == 200
    assert admin.patch(
        f"/api/v1/clip-triage/candidates/{cands[2]['id']}",
        json={
            "triage_status": "kept",
            "diver_id": clip_env["alice_diver_id"],
            "dive_code": "301C",
            "height": "5m",
            "performance": "P",
            "trimmed_start_s": 71.0,
            "trimmed_end_s": 75.5,
        },
    ).status_code == 200
    for rej_cand in cands[3:]:
        assert admin.patch(
            f"/api/v1/clip-triage/candidates/{rej_cand['id']}",
            json={"triage_status": "rejected", "reject_reason": "false_positive"},
        ).status_code == 200

    # Admin / API key gets complete unmasked streamed JSON with all 3 positives, 3 negatives, and 2 runs.
    resp_api = api_client.get(
        f"/api/v1/session-videos/{video_id}/clip-gt/export",
        headers={"X-API-Key": API_KEY},
    )
    assert resp_api.status_code == 200
    assert "attachment;" in resp_api.headers["content-disposition"]
    assert "no-store" in resp_api.headers["cache-control"]
    gt_full = resp_api.json()
    assert gt_full["schema_version"] == "session_clip_gt_v1"
    assert gt_full["counts"] == {"positives": 3, "negatives": 3, "trimmed": 1}
    assert gt_full["has_more"] is False
    assert gt_full["runs_has_more"] is False
    assert gt_full["runs_total"] == 2
    assert len(gt_full["positives"]) == 3
    assert len(gt_full["negatives"]) == 3
    assert len(gt_full["runs"]) == 2
    assert [p["dive_code"] for p in gt_full["positives"]] == ["101C", "201B", "301C"]

    # Non-admin owner (Bob) gets all rows streamed, with Alice's diver fields masked!
    bob = clip_env["as_user"]("bob")
    resp_bob = bob.get(f"/api/v1/session-videos/{video_id}/clip-gt/export")
    assert resp_bob.status_code == 200
    gt_bob = resp_bob.json()
    assert len(gt_bob["positives"]) == 3
    assert gt_bob["positives"][0]["diver_id"] == clip_env["bob_diver_id"]
    assert gt_bob["positives"][0]["dive_code"] == "101C"
    for masked in gt_bob["positives"][1:]:
        assert masked["diver_id"] is None
        assert masked["diver_name"] is None
        assert masked["dive_code"] is None
        assert masked["height"] is None
        assert masked["performance"] is None


def test_lease_defers_without_burning_attempt_when_b2_unavailable(clip_env, monkeypatch):
    """If B2 presigning is temporarily unavailable, lease_clip_cuts defers the job without burning an attempt."""
    from app.services import session_videos as sv_service

    video_id = clip_env["video_id"]
    admin = clip_env["as_user"]("alice")
    api_client = TestClient(app)

    api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core",
            "detector_version": "v1",
            "candidates": [{"start_s": 20.0, "end_s": 28.0}],
        },
    )
    cand = admin.get("/api/v1/clip-triage/candidates", params={"tab": "pending"}).json()["items"][0]
    assert admin.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        json={"triage_status": "kept", "diver_id": clip_env["alice_diver_id"]},
    ).status_code == 200

    orig_presign = sv_service.presign_get

    def _boom(*args, **kwargs):
        raise sv_service.SessionsStorageUnavailable("B2 temporarily unreachable")

    monkeypatch.setattr(sv_service, "presign_get", _boom)
    res = api_client.post(
        "/api/v1/media/clip-cuts/lease",
        headers={"X-API-Key": WORKER_KEY},
        json={"agent_id": "mac-media-01", "limit": 2},
    )
    assert res.status_code == 200
    assert res.json()["jobs"] == []

    db = clip_env["db"]
    db.expire_all()
    row = db.get(SessionClipCandidate, cand["id"])
    assert row.extraction_status == "queued"
    assert row.extraction_attempts == 0
    assert row.lease_token is None
    assert row.claimed_by is None

    # Once B2 recovers, the next lease succeeds cleanly on attempt 1 with a valid source_url.
    monkeypatch.setattr(sv_service, "presign_get", orig_presign)
    res2 = api_client.post(
        "/api/v1/media/clip-cuts/lease",
        headers={"X-API-Key": WORKER_KEY},
        json={"agent_id": "mac-media-01", "limit": 2},
    )
    assert res2.status_code == 200
    jobs = res2.json()["jobs"]
    assert len(jobs) == 1
    assert jobs[0]["candidate_id"] == cand["id"]
    assert jobs[0]["source_url"] is not None
    db.expire_all()
    row2 = db.get(SessionClipCandidate, cand["id"])
    assert row2.extraction_status == "claimed"
    assert row2.extraction_attempts == 1


def test_dedup_indexed_bounds_matches_both_original_and_trimmed_intervals(clip_env):
    """Two-sided indexed dedup joins match against both original and shifted trimmed intervals."""
    video_id = clip_env["video_id"]
    admin = clip_env["as_user"]("alice")
    api_client = TestClient(app)

    r1 = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core",
            "detector_version": "v1",
            "candidates": [{"start_s": 100.0, "end_s": 110.0}],
        },
    )
    assert r1.status_code == 201
    cand = admin.get("/api/v1/clip-triage/candidates", params={"tab": "pending"}).json()["items"][0]
    # Shift trimmed window significantly later (125..135), disjoint from original 100..110.
    assert admin.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        json={"trimmed_start_s": 125.0, "trimmed_end_s": 135.0},
    ).status_code == 200

    # A new run matching the trimmed interval (126..134) MUST dedup against the existing candidate.
    r2 = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core",
            "detector_version": "v2",
            "candidates": [{"start_s": 126.0, "end_s": 134.0}],
        },
    )
    assert r2.status_code == 201
    assert r2.json()["created_count"] == 0
    assert r2.json()["deduped_count"] == 1

    # Another run matching the original interval (101..109) MUST also dedup, while a distant one (300..310) creates new.
    r3 = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core",
            "detector_version": "v3",
            "candidates": [
                {"start_s": 101.0, "end_s": 109.0},
                {"start_s": 300.0, "end_s": 310.0},
            ],
        },
    )
    assert r3.status_code == 201
    assert r3.json()["created_count"] == 1
    assert r3.json()["deduped_count"] == 1


def test_session_triage_counts_selects_latest_run_across_videos_without_window_ranking(clip_env):
    """_triage_counts_for_sessions uses indexed per-video latest-run lookup and picks the newest run across all videos of a session."""
    from datetime import timedelta
    from app.models.session_clip_triage import SessionClipRun
    from app.services import session_clip_triage as triage

    db = clip_env["db"]
    session_id = clip_env["session_id"]
    video1_id = clip_env["video_id"]
    admin = db.get(AppUser, clip_env["admin_id"])

    video2 = SessionVideo(
        session_id=session_id,
        owner_user_id=admin.id,
        bucket="diveanalyzer-sessions",
        object_key="inbox/IMG_2652.MOV",
        etag="etag-v2",
        status="ready",
        recorded_date=date(2026, 11, 25),
        duration_seconds=600.0,
    )
    db.add(video2)
    db.flush()

    base = datetime(2026, 11, 25, 12, 0, 0)
    db.add_all(
        [
            SessionClipRun(
                session_video_id=video1_id,
                detector_name="core",
                detector_version="v1",
                submitted_count=1,
                created_count=1,
                deduped_count=0,
                created_at=base,
            ),
            SessionClipRun(
                session_video_id=video1_id,
                detector_name="core",
                detector_version="v2",
                submitted_count=1,
                created_count=0,
                deduped_count=1,
                created_at=base + timedelta(minutes=5),
            ),
            SessionClipRun(
                session_video_id=video2.id,
                detector_name="core_next",
                detector_version="v9",
                submitted_count=1,
                created_count=1,
                deduped_count=0,
                created_at=base + timedelta(minutes=10),
            ),
            SessionClipCandidate(
                session_video_id=video1_id,
                start_s=10.0,
                end_s=16.0,
                triage_status="pending",
                extraction_status="none",
                visibility="private",
                created_at=base,
                updated_at=base,
            ),
        ]
    )
    db.commit()

    counts = triage._triage_counts_for_sessions(db, [session_id], admin)
    assert counts[session_id]["pending"] == 1
    assert counts[session_id]["latest_detector"] == "core_next"
    assert counts[session_id]["latest_version"] == "v9"


def test_gt_streaming_export_bounds_response_bytes_with_cursor_continuation(clip_env, monkeypatch):
    """Streaming GT export enforces a per-page byte budget and continues cleanly via next_cursor."""
    from app.services import session_clip_triage as triage

    monkeypatch.setattr(triage, "GT_EXPORT_MIN_BYTES", 600)
    monkeypatch.setattr(triage, "GT_EXPORT_MAX_BYTES", 700)
    video_id = clip_env["video_id"]
    admin = clip_env["as_user"]("alice")
    api_client = TestClient(app)

    api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core",
            "detector_version": "v1",
            "candidates": [
                {"start_s": float(10 + i * 20), "end_s": float(16 + i * 20), "confidence": 0.85}
                for i in range(6)
            ],
        },
    )
    cands = sorted(
        admin.get("/api/v1/clip-triage/candidates", params={"tab": "pending", "limit": 20}).json()["items"],
        key=lambda c: c["start_s"],
    )
    for c in cands[:3]:
        assert admin.patch(
            f"/api/v1/clip-triage/candidates/{c['id']}",
            json={"triage_status": "kept", "diver_id": clip_env["alice_diver_id"], "dive_code": "101C", "height": "3m", "performance": "G"},
        ).status_code == 200
    for c in cands[3:]:
        assert admin.patch(
            f"/api/v1/clip-triage/candidates/{c['id']}",
            json={"triage_status": "rejected", "reject_reason": "false_positive"},
        ).status_code == 200

    # Invalid cursor rejected with 422 before streaming.
    bad = api_client.get(
        f"/api/v1/session-videos/{video_id}/clip-gt/export",
        headers={"X-API-Key": API_KEY},
        params={"cursor": "not-valid-base64!!!"},
    )
    assert bad.status_code == 422

    # Page across small 700-byte responses and confirm union matches full dataset with zero duplicates.
    all_pos, all_neg, all_runs = [], [], []
    cursor = None
    pages = 0
    while True:
        params = {}
        if cursor:
            params["cursor"] = cursor
        resp = api_client.get(
            f"/api/v1/session-videos/{video_id}/clip-gt/export",
            headers={"X-API-Key": API_KEY},
            params=params,
        )
        assert resp.status_code == 200
        body = resp.json()
        all_pos.extend(body["positives"])
        all_neg.extend(body["negatives"])
        all_runs.extend(body["runs"])
        pages += 1
        if not body["has_more"]:
            assert body["next_cursor"] is None
            break
        assert body["next_cursor"] is not None
        cursor = body["next_cursor"]
        assert pages < 20

    assert pages >= 3
    assert [p["candidate_id"] for p in all_pos] == [c["id"] for c in cands[:3]]
    assert [n["candidate_id"] for n in all_neg] == [c["id"] for c in cands[3:]]
    assert len(all_runs) == 1


def test_orphan_b2_clip_object_tracked_on_superseded_lease_and_reclaimed_after_grace(clip_env, monkeypatch):
    """Failed finalization leaves a durable orphan B2 ledger row; reclamation checks references & grace period."""
    from datetime import timedelta
    from app.models.session_clip_triage import SessionClipOrphanObject
    from app.services import session_clip_triage as triage

    video_id = clip_env["video_id"]
    admin = clip_env["as_user"]("alice")
    api_client = TestClient(app)
    db = clip_env["db"]

    api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "core",
            "detector_version": "v1",
            "candidates": [{"start_s": 25.0, "end_s": 31.0}],
        },
    )
    cand = admin.get("/api/v1/clip-triage/candidates", params={"tab": "pending"}).json()["items"][0]
    assert admin.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        json={"triage_status": "kept", "diver_id": clip_env["alice_diver_id"]},
    ).status_code == 200

    job = api_client.post(
        "/api/v1/media/clip-cuts/lease",
        headers={"X-API-Key": WORKER_KEY},
        json={"agent_id": "mac-media-01", "limit": 1},
    ).json()["jobs"][0]

    # Revoke the lease RIGHT AFTER persist_original uploads the B2 object, simulating a mid-upload supersede!
    from app.services import browser_upload

    orig_persist = browser_upload.persist_original

    def _persist_then_supersede(db_arg, video_uuid, folder, **kwargs):
        manifest = orig_persist(db_arg, video_uuid, folder, **kwargs)
        # Invalidate lease in DB before complete_clip_cut runs!
        row = db.get(SessionClipCandidate, cand["id"])
        row.cut_revision += 1
        row.lease_token = None
        db.commit()
        return manifest

    monkeypatch.setattr(browser_upload, "persist_original", _persist_then_supersede)
    mp4_bytes = _make_real_mp4_bytes(clip_env["tmp_path"], duration_s=6.0, name="orphan_test.mp4")
    resp = api_client.post(
        f"/api/v1/media/clip-cuts/{cand['id']}/complete",
        headers={
            "X-API-Key": WORKER_KEY,
            "X-Media-Agent-Id": "mac-media-01",
            "X-Lease-Token": job["lease_token"],
            "X-Cut-Revision": str(job["cut_revision"]),
        },
        content=mp4_bytes,
    )
    assert resp.status_code == 409

    # Durable pending orphan row MUST exist with future eligible_after grace period.
    db.expire_all()
    orphan = db.query(SessionClipOrphanObject).one()
    assert orphan.status == "pending"
    assert orphan.candidate_id == cand["id"]
    assert orphan.eligible_after > datetime.utcnow()

    # Before grace period expires, reclaim does NOT delete anything!
    deleted: list[tuple[str, str]] = []
    res_early = triage.reclaim_orphan_clip_objects(
        db, delete_fn=lambda b, k: deleted.append((b, k))
    )
    assert res_early == {"reclaimed": 0, "retained": 0, "failed": 0}
    assert deleted == []

    # Advance past grace period -> unreferenced orphan IS deleted and marked reclaimed!
    orphan.eligible_after = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    res_due = triage.reclaim_orphan_clip_objects(
        db, delete_fn=lambda b, k: deleted.append((b, k))
    )
    assert res_due == {"reclaimed": 1, "retained": 0, "failed": 0}
    assert deleted == [(orphan.bucket, orphan.object_key)]
    db.expire_all()
    assert db.get(SessionClipOrphanObject, orphan.id).status == "reclaimed"

    # Referenced objects are NEVER deleted even past grace period (marked retained instead).
    from app.models.media_backbone import MediaBlobLocation

    db.add(
        MediaBlobLocation(
            blob_sha256="b" * 64,
            environment="prod",
            storage_backend="b2",
            bucket="diveanalyzer-media",
            object_key="media/bb/" + "b" * 64,
            verified=True,
        )
    )
    triage.record_staging_b2_object(
        db,
        bucket="diveanalyzer-media",
        object_key="media/bb/" + "b" * 64,
        blob_sha256="b" * 64,
        byte_size=4096,
    )
    ref_row = (
        db.query(SessionClipOrphanObject)
        .filter_by(object_key="media/bb/" + "b" * 64)
        .one()
    )
    ref_row.eligible_after = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    deleted.clear()
    res_ref = triage.reclaim_orphan_clip_objects(
        db, delete_fn=lambda b, k: deleted.append((b, k))
    )
    assert res_ref == {"reclaimed": 0, "retained": 1, "failed": 0}
    assert deleted == []
    db.expire_all()
    assert db.get(SessionClipOrphanObject, ref_row.id).status == "retained"


def test_durable_deleting_claim_blocks_concurrent_publication_and_survives_delete_error(clip_env):
    """While reclaimer holds a durable 'deleting' claim, publishers cannot commit references to that object."""
    from datetime import timedelta
    from fastapi import HTTPException
    from app.models.media_backbone import MediaRevision
    from app.models.session_clip_triage import SessionClipOrphanObject
    from app.services import session_clip_triage as triage

    db = clip_env["db"]
    sha = "c" * 64
    bucket = "diveanalyzer-media"
    key = f"media/cc/{sha}"

    triage.record_staging_b2_object(
        db, bucket=bucket, object_key=key, blob_sha256=sha, byte_size=2048
    )
    row = db.query(SessionClipOrphanObject).filter_by(bucket=bucket, object_key=key).one()
    row.eligible_after = datetime.utcnow() - timedelta(minutes=1)
    db.commit()

    # Simulate publisher racing INSIDE the B2 delete window after reclaimer commits 'deleting' claim!
    observed_statuses: list[str] = []

    def _delete_with_racing_publisher(b, k):
        db.expire_all()
        live = db.query(SessionClipOrphanObject).filter_by(bucket=b, object_key=k).one()
        observed_statuses.append(live.status)
        # Both staging and publication MUST be blocked with retryable 503 while 'deleting'!
        with pytest.raises(HTTPException) as exc1:
            triage.record_staging_b2_object(
                db, bucket=b, object_key=k, blob_sha256=sha, byte_size=2048
            )
        assert exc1.value.status_code == 503
        with pytest.raises(HTTPException) as exc2:
            triage.claim_b2_object_retained(db, bucket=b, object_key=k)
        assert exc2.value.status_code == 503
        # Simulate transient network error on B2 delete -> row MUST stay 'deleting' (never 'pending')!
        raise RuntimeError("transient B2 timeout")

    res_fail = triage.reclaim_orphan_clip_objects(db, delete_fn=_delete_with_racing_publisher)
    assert res_fail == {"reclaimed": 0, "retained": 0, "failed": 1}
    assert observed_statuses == ["deleting"]
    db.expire_all()
    row_after_fail = db.query(SessionClipOrphanObject).filter_by(bucket=bucket, object_key=key).one()
    assert row_after_fail.status == "deleting"
    assert db.query(MediaRevision).filter_by(blob_sha256=sha).first() is None

    # After retry backoff expires, second reclaim finishes the delete and marks 'reclaimed'.
    row_after_fail.eligible_after = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    deleted_keys: list[str] = []
    res_ok = triage.reclaim_orphan_clip_objects(
        db, delete_fn=lambda b, k: deleted_keys.append(k)
    )
    assert res_ok == {"reclaimed": 1, "retained": 0, "failed": 0}
    assert deleted_keys == [key]
    db.expire_all()
    assert db.query(SessionClipOrphanObject).filter_by(bucket=bucket, object_key=key).one().status == "reclaimed"

    # A stale publisher attempting to commit an already-'reclaimed' object without fresh staging is also blocked (503).
    with pytest.raises(HTTPException) as exc3:
        triage.claim_b2_object_retained(db, bucket=bucket, object_key=key)
    assert exc3.value.status_code == 503


def test_clip_json_endpoints_enforce_pre_parse_byte_limit(clip_env):
    """Oversized JSON bodies are rejected with 413 before JSON/Pydantic parsing."""
    from app.api.v1 import session_clips as clips_api

    video_id = clip_env["video_id"]
    admin = clip_env["as_user"]("alice")
    api_client = TestClient(app)

    # 1. Oversized POST /clip-runs (> 2 MiB) returns 413 without materializing a huge body.
    huge_run = b'{"detector_name":"x","detector_version":"1","candidates":[],"pad":"' + (
        b"a" * (clips_api.MAX_CLIP_RUN_JSON_BYTES + 1024)
    ) + b'"}'
    res_run = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY, "Content-Type": "application/json"},
        content=huge_run,
    )
    assert res_run.status_code == 413

    # 2. Oversized PATCH /clip-triage/candidates/{id} (> 32 KiB) returns 413.
    huge_patch = b'{"notes":"' + (b"b" * (clips_api.MAX_CLIP_CONTROL_JSON_BYTES + 256)) + b'"}'
    res_patch = admin.patch(
        "/api/v1/clip-triage/candidates/1",
        headers={"Content-Type": "application/json"},
        content=huge_patch,
    )
    assert res_patch.status_code == 413


def test_gt_export_follows_cursors_with_page_count_and_rejects_stuck_cursor(monkeypatch, tmp_path):
    import pytest
    from tools import push_clip_candidates as cli

    pages = {None: "c2", "c2": "c3", "c3": None}
    seen = []

    def fake_page(base_url, api_key, video_id, target, *, cursor=None):
        seen.append((cursor, target.name))
        return 10, ({"positives": 1, "negatives": 0, "trimmed": 0} if cursor is None else None), pages[cursor]

    monkeypatch.setattr(cli, "_stream_export_gt_page", fake_page)
    total, counts, page_count = cli._stream_export_gt("http://x", "k", 1, tmp_path / "gt.json")
    assert (total, page_count) == (30, 3)
    assert counts == {"positives": 1, "negatives": 0, "trimmed": 0}
    assert [name for _, name in seen] == ["gt.json", "gt.part2.json", "gt.part3.json"]

    monkeypatch.setattr(cli, "_stream_export_gt_page", lambda *a, cursor=None, **kw: (1, None, "same"))
    with pytest.raises(SystemExit, match="did not advance"):
        cli._stream_export_gt("http://x", "k", 1, tmp_path / "gt.json")


def test_dedup_scan_pages_bound_ranked_rows_and_keep_best_across_pages(clip_env, monkeypatch):
    """Trimmed bounds stacked on one range are scanned in small keyset pages; the best match on a later page wins."""
    from sqlalchemy import event
    from app.services import session_clip_triage as triage

    db = clip_env["db"]
    video_id = clip_env["video_id"]
    now = datetime.utcnow()
    monkeypatch.setattr(triage, "DEDUP_SCAN_PAGE_ROWS", 3)
    # Seven weak trimmed matches on [14, 21] sort first, then the exact rejected match [15, 20].
    rows = [
        SessionClipCandidate(
            session_video_id=video_id,
            start_s=200.0 + i * 20,
            end_s=205.0 + i * 20,
            trimmed_start_s=14.0 if i < 7 else 15.0,
            trimmed_end_s=21.0 if i < 7 else 20.0,
            triage_status="rejected" if i == 7 else "pending",
            reject_reason="false_positive" if i == 7 else None,
            extraction_status="none",
            visibility="private",
            created_at=now,
            updated_at=now,
        )
        for i in range(8)
    ]
    db.bulk_save_objects(rows)
    db.commit()
    rejected_id = db.query(SessionClipCandidate.id).filter_by(session_video_id=video_id, triage_status="rejected").scalar()

    page_limits: list[str] = []

    def _capture(conn, cursor, statement, params, context, executemany):
        if "LIMIT" in statement and "trimmed_start_s" in statement and "ORDER BY" in statement:
            page_limits.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", _capture)
    try:
        best, matched = triage._find_best_db_matches(db, video_id, [(15.0, 20.0, None, None, None)])
    finally:
        event.remove(engine, "before_cursor_execute", _capture)

    assert best[0] == (1.0, rejected_id)
    assert matched[rejected_id].triage_status == "rejected"
    assert len(page_limits) >= 3  # 8 trimmed rows / page of 3 -> resumed across pages


def test_deferred_clip_cut_requeues_without_charging_attempt(clip_env):
    """Storage contention (defer=True) never exhausts extraction attempts; a real failure still does."""
    api_client = TestClient(app)
    video_id = clip_env["video_id"]
    api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={"detector_name": "core", "detector_version": "v1", "candidates": [{"start_s": 40.0, "end_s": 46.0}]},
    )
    admin = clip_env["as_user"]("alice")
    cand = admin.get("/api/v1/clip-triage/candidates").json()["items"][0]
    admin.patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"diver_id": clip_env["alice_diver_id"], "triage_status": "kept"},
    )
    db = clip_env["db"]

    def _lease_and_fail(defer: bool) -> dict:
        job = api_client.post(
            "/api/v1/media/clip-cuts/lease", headers={"X-API-Key": WORKER_KEY}, json={"agent_id": "mac-media-01"}
        ).json()["jobs"][0]
        res = api_client.post(
            f"/api/v1/media/clip-cuts/{cand['id']}/fail",
            headers={"X-API-Key": WORKER_KEY},
            json={
                "agent_id": "mac-media-01",
                "lease_token": job["lease_token"],
                "cut_revision": job["cut_revision"],
                "error": "503 Storage object reclamation in progress",
                "defer": defer,
            },
        )
        assert res.status_code == 200, res.text
        return res.json()

    for _ in range(triage_service.MAX_EXTRACTION_ATTEMPTS + 2):
        body = _lease_and_fail(defer=True)
        assert body == {"candidate_id": cand["id"], "status": "queued", "attempts": 0}

    for attempt in range(1, triage_service.MAX_EXTRACTION_ATTEMPTS + 1):
        body = _lease_and_fail(defer=False)
        assert body["attempts"] == attempt
    assert body["status"] == "failed"
    db.expire_all()


def test_reclaimed_object_accepts_publisher_upload_started_after_delete(clip_env):
    """A finished reclaim blocks stale publishers but not a fresh upload begun after the delete."""
    from datetime import timedelta
    from fastapi import HTTPException
    from app.models.session_clip_triage import SessionClipOrphanObject

    db = clip_env["db"]
    sha = "d" * 64
    bucket, key = "diveanalyzer-media", f"media/dd/{sha}"
    now = datetime.utcnow()
    db.add(
        SessionClipOrphanObject(
            bucket=bucket,
            object_key=key,
            blob_sha256=sha,
            byte_size=10,
            status="reclaimed",
            eligible_after=now,
            reclaimed_at=now,
            created_at=now,
        )
    )
    db.commit()

    with pytest.raises(HTTPException) as stale:
        triage_service.claim_b2_object_retained(db, bucket=bucket, object_key=key, uploaded_after=now - timedelta(seconds=1))
    assert stale.value.status_code == 503
    db.rollback()

    triage_service.claim_b2_object_retained(db, bucket=bucket, object_key=key, uploaded_after=now + timedelta(seconds=1))
    db.commit()
    db.expire_all()
    assert db.query(SessionClipOrphanObject).filter_by(bucket=bucket, object_key=key).one().status == "retained"


def test_dedup_groups_only_overlapping_windows_and_caps_video_history(clip_env, monkeypatch):
    """Distant detections scan separate narrow windows; the per-video cap bounds history."""
    items = [(100.0, 106.0), (110.0, 116.0), (8000.0, 8006.0)]
    groups = triage_service._group_dedup_windows(items, [0, 1, 2])
    assert groups == [[0, 1], [2]]

    db = clip_env["db"]
    video_id = clip_env["video_id"]
    db.get(SessionVideo, video_id).duration_seconds = 10_000.0
    db.commit()
    monkeypatch.setattr(triage_service, "MAX_CANDIDATES_PER_VIDEO", 1)
    api_client = TestClient(app)
    first = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={"detector_name": "core", "detector_version": "v1", "candidates": [{"start_s": 500.0, "end_s": 506.0}]},
    )
    assert first.status_code == 201
    over = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={"detector_name": "core", "detector_version": "v1", "candidates": [{"start_s": 700.0, "end_s": 706.0}]},
    )
    assert over.status_code == 422
    # A rerun that only dedups still succeeds at the cap.
    rerun = api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={"detector_name": "core", "detector_version": "v2", "candidates": [{"start_s": 500.0, "end_s": 506.0}]},
    )
    assert rerun.status_code == 201
    assert rerun.json()["deduped_count"] == 1


def test_push_clip_candidates_accepts_divesensei_springboard_json(monkeypatch, tmp_path, capsys):
    """CLI parses divesensei springboard dives.json (shown/t/support/binding.mode) and supports --dry-run."""
    import json
    from tools import push_clip_candidates as cli

    dives_doc = {
        "binding": {"mode": "v2.3"},
        "shown": [
            {"t": 2.0, "support": "one_m", "status": "detected", "hidden_reason": None, "drop": 0.12},
            {"t": 40.5, "support": "three_m_C", "status": "detected", "hidden_reason": None, "drop": 0.25},
            {"t": 55.0, "support": "p10", "status": "rejected_step_back", "hidden_reason": "step_back", "drop": 0.08},
        ],
    }

    assert cli._infer_detector_metadata(dives_doc, None, None) == ("springboard", "v2.3")
    assert cli._infer_detector_metadata(dives_doc, "custom", "v9") == ("custom", "v9")
    assert cli._infer_detector_metadata({"events": []}, None, None) == ("core_detection", "dev")

    normalized = cli._normalize_candidates(dives_doc, pre_roll=5.0, post_roll=4.0)
    assert len(normalized) == 2
    assert normalized[0]["start_s"] == 0.0
    assert normalized[0]["end_s"] == 6.0
    assert normalized[0]["label"] == "one_m"
    assert normalized[1]["start_s"] == 35.5
    assert normalized[1]["end_s"] == 44.5
    assert normalized[1]["label"] == "three_m_C"
    assert normalized[1]["meta"]["drop"] == 0.25

    dives_path = tmp_path / "dives.json"
    dives_path.write_text(json.dumps(dives_doc), encoding="utf-8")
    monkeypatch.setattr("sys.argv", ["push_clip_candidates.py", "--dry-run", str(dives_path)])
    monkeypatch.delenv("DIVE_ANALYSER_URL", raising=False)
    monkeypatch.delenv("DIVE_ANALYSER_API_KEY", raising=False)
    cli.main()
    out = capsys.readouterr().out
    assert "Dry run (springboard v2.3): 2 candidate(s) ready to push" in out
    assert "[three_m_C]" in out


def test_list_triage_candidates_suggests_calendar_training_group_divers(clip_env):
    """Sessions linked to a calendar occurrence resolve group divers via Calendar.training_group_id and effective_to."""
    from datetime import date, timedelta
    from app.models.calendar import (
        Calendar,
        CalendarEvent,
        Club,
        ClubMembership,
        EventOccurrence,
        TrainingGroup,
        TrainingGroupMembership,
    )
    from app.models.session import Session as TrainingSession

    db = clip_env["db"]
    engine = db.get_bind()
    for tbl in (
        Club.__table__,
        ClubMembership.__table__,
        TrainingGroup.__table__,
        TrainingGroupMembership.__table__,
        Calendar.__table__,
        CalendarEvent.__table__,
        EventOccurrence.__table__,
    ):
        tbl.create(bind=engine, checkfirst=True)

    alice_id = clip_env["admin_id"]
    bob_id = clip_env["bob_user_id"]
    club = Club(slug="triage-club", name="Triage Club")
    db.add(club)
    db.flush()
    group = TrainingGroup(club_id=club.id, slug="elite", name="Elite")
    db.add(group)
    db.flush()

    m_alice = ClubMembership(club_id=club.id, user_id=alice_id, role="member", status="active", source="manager")
    m_bob = ClubMembership(club_id=club.id, user_id=bob_id, role="member", status="active", source="manager")
    db.add_all([m_alice, m_bob])
    db.flush()

    # Alice is currently in the group (effective_to=None); Bob left the group (effective_to set).
    db.add_all([
        TrainingGroupMembership(
            club_id=club.id,
            group_id=group.id,
            club_membership_id=m_alice.id,
            user_id=alice_id,
            effective_from=date(2026, 9, 1),
            effective_to=None,
        ),
        TrainingGroupMembership(
            club_id=club.id,
            group_id=group.id,
            club_membership_id=m_bob.id,
            user_id=bob_id,
            effective_from=date(2026, 9, 1),
            effective_to=date(2026, 10, 1),
        ),
    ])
    cal = Calendar(kind="group", club_id=club.id, training_group_id=group.id, name="Elite Training")
    db.add(cal)
    db.flush()
    ev = CalendarEvent(
        calendar_id=cal.id,
        event_type="training",
        audience="group",
        status="published",
        title="Tuesday Session",
        timezone="Europe/Paris",
    )
    db.add(ev)
    db.flush()
    now = datetime.utcnow()
    occ = EventOccurrence(
        event_id=ev.id,
        occurrence_key="triage-occ-1",
        is_all_day=False,
        starts_at=now,
        ends_at=now + timedelta(hours=2),
        window_start=now,
        window_end=now + timedelta(hours=2),
        status="scheduled",
    )
    db.add(occ)
    db.flush()

    db.get(TrainingSession, clip_env["session_id"]).calendar_occurrence_id = occ.id
    db.commit()

    api_client = TestClient(app)
    res_push = api_client.post(
        f"/api/v1/session-videos/{clip_env['video_id']}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={"detector_name": "springboard", "detector_version": "v2.3", "candidates": [{"start_s": 10.0, "end_s": 20.0}]},
    )
    assert res_push.status_code == 201

    admin = clip_env["as_user"]("alice")
    res = admin.get("/api/v1/clip-triage/candidates?tab=pending&limit=50")
    assert res.status_code == 200, res.text
    body = res.json()
    assert len(body["items"]) == 1
    suggested_ids = [d["id"] for d in body["divers"] if d["suggested"]]
    assert clip_env["alice_diver_id"] in suggested_ids
    assert clip_env["bob_diver_id"] not in suggested_ids


@pytest.mark.parametrize(
    ("meta", "expected"),
    [
        ({"t": 22.1, "support": "three_m_C"}, 22.1),
        ({"t_s": 15.0}, 15.0),
        ({"t": 99.0}, None),  # outside the raw window
        ({"t": True}, None),
        ({"support": "p7_5"}, None),
        (None, None),
    ],
)
def test_detection_time_reads_detector_meta(meta, expected):
    cand = SessionClipCandidate(start_s=14.1, end_s=28.1, detector_meta=meta)
    assert triage_service._detection_time_s(cand) == expected


def test_review_preview_jobs_upload_serve_and_cleanup(clip_env):
    from app.services import clip_previews

    db = clip_env["db"]
    video_id = clip_env["video_id"]
    api_client = TestClient(app)
    alice = clip_env["as_user"]("alice")
    worker = {"X-API-Key": WORKER_KEY}
    api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "springboard",
            "detector_version": "v1",
            "candidates": [{"start_s": 500.0, "end_s": 514.0, "meta": {"t": 508.0}}],
        },
    )
    cand = alice.get("/api/v1/clip-triage/candidates").json()["items"][0]
    ready_url = "/api/v1/clip-triage/previews"
    params = {"ids": [cand["id"], cand["id"], 999999]}
    assert alice.get(ready_url, params=params).json() == []
    assert alice.get(ready_url, params={"ids": list(range(1, 15))}).status_code == 422
    assert cand["preview_url"] is None
    assert cand["detection_s"] == 508.0

    # Leasing-disabled agents get nothing; a valid poll hands the job out once.
    assert api_client.post(
        "/api/v1/media/clip-previews/jobs",
        headers={"X-API-Key": OTHER_WORKER_KEY},
        json={"agent_id": "mac-media-paused"},
    ).status_code in (401, 403)
    jobs = api_client.post(
        "/api/v1/media/clip-previews/jobs", headers=worker, json={"agent_id": "mac-media-01", "limit": 2}
    ).json()["jobs"]
    assert [(j["candidate_id"], j["start_s"], j["end_s"]) for j in jobs] == [(cand["id"], 500.0, 514.0)]
    assert clip_env["presign_calls"][-1]["if_match"] == "etag-v1"
    assert api_client.post(
        "/api/v1/media/clip-previews/jobs", headers=worker, json={"agent_id": "mac-media-01"}
    ).json()["jobs"] == []

    upload_headers = {**worker, "X-Media-Agent-Id": "mac-media-01", "Content-Type": "video/mp4"}
    mp4 = _make_real_mp4_bytes(clip_env["tmp_path"], duration_s=2.0, name="preview.mp4")
    url = f"/api/v1/media/clip-previews/{cand['id']}"
    # Stale window, garbage bytes, missing agent header: nothing published.
    assert api_client.put(url, params={"start_s": 499, "end_s": 514}, headers=upload_headers, content=mp4).status_code == 409
    assert api_client.put(url, params={"start_s": 500, "end_s": 514}, headers=upload_headers, content=b"nope").status_code == 422
    assert api_client.put(url, params={"start_s": 500, "end_s": 514}, headers=worker, content=mp4).status_code == 422
    assert alice.get("/api/v1/clip-triage/candidates").json()["items"][0]["preview_url"] is None

    lease_file = clip_previews._claims_dir() / str(cand["id"])
    assert lease_file.read_text() == jobs[0]["lease"]
    leased = {**upload_headers, "X-Preview-Lease": jobs[0]["lease"]}
    assert api_client.put(url, params={"start_s": 500, "end_s": 514}, headers=leased, content=mp4).status_code == 204
    assert not lease_file.exists()  # the render's own upload releases its lease
    item = alice.get("/api/v1/clip-triage/candidates").json()["items"][0]
    assert item["preview_url"].startswith(f"/api/v1/clip-triage/candidates/{cand['id']}/preview?w=500000-514000-v")
    assert (item["preview_start_s"], item["preview_end_s"]) == (500.0, 514.0)
    assert not list((Path(clip_env["tmp_path"]) / "session-clip-previews" / ".staging").iterdir())

    assert alice.get(ready_url, params=params).json() == [
        {key: item[key] for key in ("id", "preview_url", "preview_start_s", "preview_end_s")}
    ]
    assert clip_env["as_user"]("bob").get(ready_url, params=params).json() == []
    alice = clip_env["as_user"]("alice")
    served = alice.get(item["preview_url"], headers={"Range": "bytes=0-99"})
    assert served.status_code in (200, 206)
    assert clip_env["as_user"]("bob").get(item["preview_url"]).status_code == 404
    assert api_client.post(
        "/api/v1/media/clip-previews/jobs", headers=worker, json={"agent_id": "mac-media-01"}
    ).json()["jobs"] == []

    # Rejected clips lose their preview on the next cleanup pass.
    assert clip_env["as_user"]("alice").patch(
        f"/api/v1/clip-triage/candidates/{cand['id']}",
        headers=ORIGIN,
        json={"triage_status": "rejected", "reject_reason": "false_positive"},
    ).status_code == 200
    assert clip_previews.cleanup_previews(db) == 1
    row = db.get(SessionClipCandidate, cand["id"])
    db.refresh(row)
    assert clip_previews.existing_preview(row) is None


@pytest.mark.parametrize(
    ("window", "trim", "expected"),
    [
        ((500.0, 514.0), None, (500.0, 514.0)),
        ((500.0, 514.0), (502.0, 510.0), (500.0, 514.0)),  # inside: same file, no re-render
        ((500.0, 514.0), (499.97, 514.03), (500.0, 514.0)),  # within the player's tolerance
        ((500.0, 514.0), (493.0, 505.0), (492.0, 514.0)),  # earlier start widens with padding
        ((500.0, 514.0), (508.0, 520.0), (500.0, 521.0)),
        ((2.0, 9.0), (0.4, 10.0), (0.0, 11.0)),  # never before the recording
        ((500.0, 514.0), (540.0, 560.0), (539.0, 561.0)),  # union over 60 s: the trim alone
    ],
)
def test_preview_window_covers_trims_beyond_the_detected_window(window, trim, expected):
    from app.services import clip_previews

    assert clip_previews.preview_window(*window, *(trim or (None, None))) == pytest.approx(expected)


def test_trimmed_clip_gets_a_preview_covering_its_new_bounds(clip_env):
    from app.services import clip_previews

    video_id = clip_env["video_id"]
    api_client = TestClient(app)
    alice = clip_env["as_user"]("alice")
    worker = {"X-API-Key": WORKER_KEY}
    api_client.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "springboard",
            "detector_version": "v1",
            "candidates": [{"start_s": 500.0, "end_s": 514.0, "meta": {"t": 508.0}}],
        },
    )
    cand_id = alice.get("/api/v1/clip-triage/candidates").json()["items"][0]["id"]
    upload_headers = {**worker, "X-Media-Agent-Id": "mac-media-01", "Content-Type": "video/mp4"}
    mp4 = _make_real_mp4_bytes(clip_env["tmp_path"], duration_s=2.0, name="preview.mp4")
    url = f"/api/v1/media/clip-previews/{cand_id}"

    def poll():
        shutil.rmtree(clip_previews._claims_dir(), ignore_errors=True)
        return [
            (j["candidate_id"], j["start_s"], j["end_s"])
            for j in api_client.post(
                "/api/v1/media/clip-previews/jobs", headers=worker, json={"agent_id": "mac-media-01"}
            ).json()["jobs"]
        ]

    assert poll() == [(cand_id, 500.0, 514.0)]
    assert api_client.put(url, params={"start_s": 500, "end_s": 514}, headers=upload_headers, content=mp4).status_code == 204

    def trim(start, end):
        res = alice.patch(
            f"/api/v1/clip-triage/candidates/{cand_id}",
            headers=ORIGIN,
            json={"trimmed_start_s": start, "trimmed_end_s": end},
        )
        assert res.status_code == 200, res.text
        return res.json()

    # A trim inside the detected window keeps the rendered preview.
    item = trim(502.0, 510.0)
    assert (item["preview_start_s"], item["preview_end_s"]) == (500.0, 514.0)
    assert poll() == []

    # Moving the start earlier than the preview asks for a wider render
    # instead of sending the player to the session original.
    item = trim(493.0, 505.0)
    assert item["preview_url"] is None
    assert poll() == [(cand_id, 492.0, 514.0)]
    # The old window's upload is stale now.
    assert api_client.put(url, params={"start_s": 500, "end_s": 514}, headers=upload_headers, content=mp4).status_code == 409
    assert api_client.put(url, params={"start_s": 492, "end_s": 514}, headers=upload_headers, content=mp4).status_code == 204
    item = alice.get("/api/v1/clip-triage/candidates").json()["items"][0]
    assert item["preview_url"].startswith(f"/api/v1/clip-triage/candidates/{cand_id}/preview?w=492000-514000-v")
    assert (item["preview_start_s"], item["preview_end_s"]) == (492.0, 514.0)
    assert alice.get(item["preview_url"], headers={"Range": "bytes=0-99"}).status_code in (200, 206)
    assert poll() == []


def test_preview_url_keeps_serving_the_window_its_seconds_belong_to(clip_env):
    """A preview URL from before a retrim never plays the new window's bytes.

    The player seeks ``detection_s - preview_start_s`` into the file; serving
    the re-rendered 492-514 file under the 500-514 URL would put the diver's
    take-off 8 s away from where the reviewer's queue page thinks it is.
    """
    from app.services import clip_previews

    tmp_path = Path(clip_env["tmp_path"])
    api_client = TestClient(app)
    alice = clip_env["as_user"]("alice")
    api_client.post(
        f"/api/v1/session-videos/{clip_env['video_id']}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "springboard",
            "detector_version": "v1",
            "candidates": [{"start_s": 500.0, "end_s": 514.0, "meta": {"t": 508.0}}],
        },
    )
    cand_id = alice.get("/api/v1/clip-triage/candidates").json()["items"][0]["id"]
    upload = f"/api/v1/media/clip-previews/{cand_id}"
    headers = {"X-API-Key": WORKER_KEY, "X-Media-Agent-Id": "mac-media-01", "Content-Type": "video/mp4"}
    detected = _make_real_mp4_bytes(tmp_path, duration_s=2.0, name="detected.mp4")
    widened = _make_real_mp4_bytes(tmp_path, duration_s=3.0, name="widened.mp4")
    assert detected != widened

    def served(url):
        res = alice.get(url)
        assert res.status_code == 200, res.status_code
        accel = res.headers.get("X-Accel-Redirect")
        if not accel:
            return res.content
        # nginx sends the file: read the one the route named.
        cid, start_ms, end_ms, version = clip_previews._NAME_RE.match(accel.rsplit("/", 1)[-1]).groups()
        return clip_previews.preview_path(int(cid), int(start_ms) / 1000, int(end_ms) / 1000, int(version)).read_bytes()

    assert api_client.put(upload, params={"start_s": 500, "end_s": 514}, headers=headers, content=detected).status_code == 204
    before = alice.get("/api/v1/clip-triage/candidates").json()["items"][0]
    assert (before["detection_s"], before["preview_start_s"]) == (508.0, 500.0)
    assert served(before["preview_url"]) == detected

    # Another device widens the trim and the Mac renders the new window.
    assert alice.patch(
        f"/api/v1/clip-triage/candidates/{cand_id}",
        headers=ORIGIN,
        json={"trimmed_start_s": 493.0, "trimmed_end_s": 505.0},
    ).status_code == 200
    assert api_client.put(upload, params={"start_s": 492, "end_s": 514}, headers=headers, content=widened).status_code == 204
    after = alice.get(f"/api/v1/clip-triage/candidates/{cand_id}").json()
    assert (after["detection_s"], after["preview_start_s"], after["preview_end_s"]) == (508.0, 492.0, 514.0)
    assert after["preview_url"] != before["preview_url"]
    assert served(after["preview_url"]) == widened

    # The stale link is gone rather than silently re-timed.
    assert alice.get(before["preview_url"]).status_code == 404
    path, _, query = after["preview_url"].partition("?")
    other_version = query.replace(f"-v{clip_previews.PREVIEW_VERSION}", f"-v{clip_previews.LEGACY_PREVIEW_VERSIONS[0]}")
    assert alice.get(f"{path}?{other_version}").status_code == 404
    assert alice.get(f"{path}?w=garbage").status_code == 404
    # Links without a window (older pages) still play the current preview,
    # and authorization comes first.
    assert served(path) == widened
    assert clip_env["as_user"]("bob").get(after["preview_url"]).status_code == 404


def test_preview_jobs_cover_assigned_clips_and_skip_ignored_clips(clip_env, monkeypatch):
    from app.services import clip_previews

    db = clip_env["db"]
    monkeypatch.setattr(clip_previews, "_scan_offset", 0)
    video_id = clip_env["video_id"]
    diver_id = clip_env["alice_diver_id"]
    assigned = SessionClipCandidate(
        session_video_id=video_id, start_s=10, end_s=24,
        triage_status="kept", extraction_status="ready", diver_id=diver_id,
    )
    ignored = SessionClipCandidate(
        session_video_id=video_id, start_s=30, end_s=44, skipped_at=datetime.utcnow(),
    )
    expired_ignored = SessionClipCandidate(
        session_video_id=video_id, start_s=45, end_s=50,
        skipped_at=datetime.utcnow() - clip_previews.SKIPPED_PREVIEW_MAX_AGE - timedelta(seconds=1),
    )
    root = SessionClipCandidate(
        session_video_id=video_id, start_s=50, end_s=64, triage_status="rejected",
    )
    db.add_all([assigned, ignored, expired_ignored, root])
    db.flush()
    db.add(SessionClipCandidate(
        session_video_id=video_id, start_s=50, end_s=64,
        triage_status="kept", diver_id=diver_id, assignment_parent_id=root.id,
    ))
    db.commit()
    # Active/kept clips are queued before skipped clips, recent skipped clips on
    # visible videos still get previews for self-triage on mobile, and skipped
    # clips older than SKIPPED_PREVIEW_MAX_AGE are excluded.
    assert [job["candidate_id"] for job in clip_previews.next_preview_jobs(db, limit=4)] == [assigned.id, root.id, ignored.id]

    # Cleanup also removes an already-rendered preview once the skipped clip expires.
    expired_path = clip_previews.preview_path(expired_ignored.id, expired_ignored.start_s, expired_ignored.end_s)
    expired_path.parent.mkdir(parents=True, exist_ok=True)
    expired_path.write_bytes(b"mp4")
    fresh_path = clip_previews.preview_path(ignored.id, ignored.start_s, ignored.end_s)
    fresh_path.parent.mkdir(parents=True, exist_ok=True)
    fresh_path.write_bytes(b"mp4")
    assert clip_previews.cleanup_previews(db) >= 1
    assert not expired_path.exists()
    assert fresh_path.exists()
    fresh_path.unlink()

    # Hidden recordings do not render previews for skipped clips.
    monkeypatch.setattr(clip_previews, "_scan_offset", 0)
    for claim in clip_previews._claims_dir().glob("*"):
        claim.unlink(missing_ok=True)
    video = db.get(SessionVideo, video_id)
    video.hidden = True
    db.commit()
    assert [job["candidate_id"] for job in clip_previews.next_preview_jobs(db, limit=3)] == [assigned.id, root.id]


def test_preview_job_scan_advances_past_rendered_pages(clip_env, monkeypatch):
    from app.services import clip_previews

    monkeypatch.setattr(clip_previews, "_scan_offset", 0)
    monkeypatch.setattr(clip_previews, "JOB_SCAN_ROWS", 1)
    monkeypatch.setattr(clip_previews, "JOB_SCAN_PAGES", 2)
    api_client = TestClient(app)
    api_client.post(
        f"/api/v1/session-videos/{clip_env['video_id']}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "springboard",
            "detector_version": "v1",
            "candidates": [{"start_s": s, "end_s": s + 14.0} for s in (100.0, 200.0, 300.0)],
        },
    )
    db = clip_env["db"]
    cands = db.query(SessionClipCandidate).order_by(SessionClipCandidate.start_s).all()
    # The first two (in triage order) already have previews.
    for cand in cands[:2]:
        path = clip_previews.preview_path(cand.id, cand.start_s, cand.end_s)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"mp4")

    # Poll 1 scans two rendered single-row pages; poll 2 continues and finds the third.
    assert clip_previews.next_preview_jobs(db) == []
    jobs = clip_previews.next_preview_jobs(db)
    assert [j["candidate_id"] for j in jobs] == [cands[2].id]
    # At the end the cursor wraps instead of stalling.
    shutil.rmtree(clip_previews._claims_dir(), ignore_errors=True)
    path = clip_previews.preview_path(cands[2].id, cands[2].start_s, cands[2].end_s)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"mp4")
    clip_previews.preview_path(cands[0].id, cands[0].start_s, cands[0].end_s).unlink()
    found = clip_previews.next_preview_jobs(db) or clip_previews.next_preview_jobs(db)
    assert [j["candidate_id"] for j in found] == [cands[0].id]


def test_whole_session_detection_keeps_nearby_dives_and_retries_idempotently(clip_env, monkeypatch):
    from app.models.session_clip_triage import SessionClipRun, SessionDetectionJob

    monkeypatch.setattr(get_settings(), "session_detection_enabled", True)
    worker = TestClient(app)
    headers = {"X-API-Key": WORKER_KEY}
    video_id = clip_env["video_id"]
    detection_url = f"/api/v1/session-videos/{video_id}/detection"
    worker_url = "/api/v1/media/session-detection"
    db = clip_env["db"]

    # A previous assignment covered the first detected entry. Its trim and
    # rejection must survive, even when the new playback windows overlap it.
    previous = SessionClipCandidate(
        session_video_id=video_id, start_s=0, end_s=14,
        trimmed_start_s=0, trimmed_end_s=1, detector_meta={"t_s": 1.1},
        triage_status="rejected", reject_reason="false_positive",
    )
    db.add(previous)
    db.commit()

    previous_id = previous.id
    assert clip_env["as_user"]("bob").post(detection_url, headers=ORIGIN).status_code == 404
    alice = clip_env["as_user"]("alice")
    assert alice.post(detection_url, headers=ORIGIN).json()["status"] == "queued"
    assert alice.post(detection_url, headers=ORIGIN).json()["status"] == "queued"
    assert worker.post(f"{worker_url}/lease", headers={"X-API-Key": OTHER_WORKER_KEY},
                       json={"agent_id": "mac-media-paused"}).status_code == 403
    job = worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"]
    assert job["video_id"] == video_id
    assert clip_env["presign_calls"][-1]["if_match"] == "etag-v1"
    assert alice.get(detection_url).json()["status"] == "running"
    assert worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"] is None

    # Reclaim an expired lease. In-flight output from the previous worker is fenced.
    expired = db.get(SessionDetectionJob, video_id)
    expired.claim_until = datetime.utcnow() - timedelta(seconds=1)
    db.commit()
    newest = worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"]
    heartbeat_url = f"{worker_url}/{video_id}/heartbeat"
    stale = {"agent_id": "mac-media-01", "lease_token": job["lease_token"]}
    claims = {"agent_id": "mac-media-01", "lease_token": newest["lease_token"]}
    assert worker.post(heartbeat_url, headers=headers, json=stale).status_code == 409
    assert worker.post(heartbeat_url, headers=headers, json=claims).status_code == 200
    complete_url = f"{worker_url}/{video_id}/complete"
    events = [[1 + 1.4 * index, 10.1] for index in range(569)]
    request = {**claims, "camera": "known-view", "events": events}
    assert worker.post(complete_url, headers=headers, json={**request, **stale}).status_code == 409
    bad = {**request, "events": [[3.0, 10], [3.0, 11]]}
    assert worker.post(complete_url, headers=headers, json=bad).status_code == 422
    for _ in range(2):
        response = worker.post(complete_url, headers=headers, json=request)
        assert response.status_code == 200, response.text
        assert response.json() == {"status": "complete", "count": 569, "progress": None, "eta_seconds": None}

    db.expire_all()
    assert db.query(SessionClipRun).count() == 1
    assert db.query(SessionClipCandidate).count() == 569
    previous = db.get(SessionClipCandidate, previous_id)
    assert (previous.triage_status, previous.trimmed_end_s) == ("rejected", 1.0)
    assert db.query(SessionClipRun).one().deduped_count == 1
    rows = alice.get("/api/v1/clip-triage/candidates", params={"session_video_id": video_id, "limit": 10}).json()["items"]
    assert rows
    assert rows[0]["detection_s"] == 2.4
    session = alice.get(f"/api/v1/shared-sessions/{clip_env['session_id']}").json()
    assert session["videos"][0]["detection"] == {"status": "complete", "count": 569, "progress": None, "eta_seconds": None}
    assert session["clip_triage"]["pending"] == 568


def test_pending_queue_carries_the_session_rotation_across_videos(clip_env):
    db = clip_env["db"]
    alice, bob = clip_env["alice_diver_id"], clip_env["bob_diver_id"]
    client = clip_env["as_user"]("alice")
    first = db.get(SessionVideo, clip_env["video_id"])
    second = SessionVideo(
        session_id=first.session_id, owner_user_id=first.owner_user_id, bucket=first.bucket,
        object_key="inbox/IMG_2652.MOV", etag="etag-v2", status="ready",
        recorded_at=first.recorded_at + timedelta(seconds=600), recorded_date=first.recorded_date,
        duration_seconds=600.0, size_bytes=1, video_codec="hevc", width=1920, height=1080, fps=60.0,
    )
    db.add(second)
    db.flush()

    def clip(video, start, **fields):
        row = SessionClipCandidate(session_video_id=video.id, start_s=start, end_s=start + 6, **fields)
        db.add(row)
        return row

    turn_a = clip(first, 480, triage_status="kept", diver_id=alice)
    turn_b = clip(first, 540, triage_status="kept", diver_id=bob)
    clip(first, 560, triage_status="rejected", diver_id=bob)
    clip(first, 1600, triage_status="kept", diver_id=bob)  # 16 min after the queued clip: outside the window
    pending = clip(second, 30)
    db.commit()
    ids = (turn_a.id, turn_b.id, pending.id)
    clock = (first.recorded_at - datetime(1970, 1, 1)).total_seconds()
    session_key = f"s{first.session_id}"

    page = client.get("/api/v1/clip-triage/candidates").json()
    item = next(it for it in page["items"] if it["id"] == ids[2])
    assert item["rotation_key"] == session_key
    assert item["rotation_t"] == clock + 630
    assert sorted((e["id"], e["t"] - clock, e["diver_ids"][0]) for e in page["rotation"]) == [
        (ids[0], 480, alice), (ids[1], 540, bob),
    ]
    assert client.get("/api/v1/clip-triage/candidates", params={"tab": "incomplete"}).json()["rotation"] == []


def test_rotation_limits_distinct_clips_before_collecting_assignments(clip_env, monkeypatch):
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    alice, bob = clip_env["alice_diver_id"], clip_env["bob_diver_id"]
    monkeypatch.setattr(triage_service, "ROTATION_MAX_CLIPS", 2)

    def clip(start, **fields):
        row = SessionClipCandidate(session_video_id=video_id, start_s=start, end_s=start + 6, **fields)
        db.add(row)
        db.flush()
        return row.id

    older_id = clip(10, triage_status="kept", diver_id=alice)
    solo_id = clip(20, triage_status="kept", diver_id=bob)
    root_id = clip(30, triage_status="kept", diver_id=alice)
    clip(30, triage_status="kept", diver_id=bob, sync_partner_id=alice, assignment_parent_id=root_id)
    clip(40, triage_status="rejected", diver_id=alice)
    clip(50)
    db.commit()

    client = clip_env["as_user"]("alice")
    page = client.get("/api/v1/clip-triage/candidates").json()
    assert [(entry["id"], entry["diver_ids"]) for entry in page["rotation"]] == [
        (root_id, [alice, bob]),
        (solo_id, [bob]),
    ]

    # Invisible assignments do not use up the cap or leak into a visible clip.
    db.get(AppUser, clip_env["admin_id"]).is_admin = False
    db.commit()
    page = client.get("/api/v1/clip-triage/candidates").json()
    assert [(entry["id"], entry["diver_ids"]) for entry in page["rotation"]] == [
        (root_id, [alice]),
        (older_id, [alice]),
    ]


def test_patch_and_direct_responses_carry_the_rotation_clock(clip_env):
    """Autosave and Undo replace queue items with PATCH responses, and a ?clip= beyond page 1
    is fetched directly: both responses must keep the rotation coordinates a reassignment
    feeds into the live suggestion ranking."""
    db = clip_env["db"]
    client = clip_env["as_user"]("alice")
    pending = SessionClipCandidate(session_video_id=clip_env["video_id"], start_s=30, end_s=36)
    db.add(pending)
    db.commit()
    pending_id = pending.id
    clock = (
        db.get(SessionVideo, clip_env["video_id"]).recorded_at.replace(tzinfo=None) - datetime(1970, 1, 1)
    ).total_seconds()
    key = f"s{clip_env['session_id']}"

    saved = client.patch(
        f"/api/v1/clip-triage/candidates/{pending_id}", headers=ORIGIN, json={"notes": "autosave"}
    )
    assert saved.status_code == 200
    assert saved.json()["rotation_key"] == key
    assert saved.json()["rotation_t"] == clock + 30

    direct = client.get(f"/api/v1/clip-triage/candidates/{pending_id}")
    assert direct.status_code == 200
    assert direct.json()["rotation_key"] == key
    assert direct.json()["rotation_t"] == clock + 30


def test_triage_events_are_idempotent_bounded_and_manager_only(clip_env):
    from app.models.session_clip_triage import ClipTriageEvent

    db = clip_env["db"]
    url = "/api/v1/clip-triage/events"
    now_ms = datetime.utcnow().timestamp() * 1000
    batch = {"client_session": "c0ffee00-1234", "events": [
        {"seq": 0, "at": now_ms, "event": "clip_shown", "candidate_id": 5, "session_id": clip_env["session_id"],
         "data": {"tab": "pending", "suggested": [3, 1]}},
        {"seq": 1, "at": 1.0, "event": "decision", "data": {"action": "skip", "note": "x" * 5000}},
    ]}
    alice = clip_env["as_user"]("alice")
    for _ in range(2):  # a retried flush must not duplicate
        assert alice.post(url, headers=ORIGIN, json=batch).status_code == 204
    rows = db.query(ClipTriageEvent).order_by(ClipTriageEvent.seq).all()
    assert [(row.seq, row.event) for row in rows] == [(0, "clip_shown"), (1, "decision")]
    assert rows[0].data == {"tab": "pending", "suggested": [3, 1]}
    assert rows[1].data == {"truncated": True}
    assert abs((rows[1].occurred_at - rows[1].received_at).total_seconds()) < 5  # 1970 clock clamped

    assert clip_env["as_user"]("bob").post(url, headers=ORIGIN, json=batch).status_code == 403
    assert alice.post(url, json=batch).status_code == 403  # cross-origin guard
    bad = {**batch, "events": [{**batch["events"][0], "event": "Drop Table"}]}
    assert alice.post(url, headers=ORIGIN, json=bad).status_code == 422


def test_review_pace_uses_only_the_current_reviewers_valid_decisions(clip_env):
    alice = clip_env["as_user"]("alice")
    pace_url = "/api/v1/clip-triage/review-pace"
    events = [
        {"seq": seq, "at": datetime.utcnow().timestamp() * 1000, "event": "decision",
         "data": {"tab": "pending", "mobile": True, "action": "assign", "ms": ms}}
        for seq, ms in enumerate([2_000] * 4 + [4_000] * 4 + [2, 300_000, {"malformed": True}])
    ]
    reply = alice.post("/api/v1/clip-triage/events", headers=ORIGIN, json={
        "client_session": "review-pace-test", "events": events,
    })
    assert reply.status_code == 204
    assert alice.get(pace_url).json() == {"pending": {"mobile": 3.0}}
    assert clip_env["as_user"]("bob").get(pace_url).status_code == 403
    db = clip_env["db"]
    db.get(AppUser, clip_env["bob_user_id"]).is_admin = True
    db.commit()
    assert clip_env["as_user"]("bob").get(pace_url).json() == {}


def test_detection_notifies_owner_once_when_whole_session_settles_with_triage_push_url(clip_env, monkeypatch):
    import json
    from app.models.notification import Notification
    from app.services import notification_service, push_service

    monkeypatch.setattr(get_settings(), "session_detection_enabled", True)
    db = clip_env["db"]
    worker = TestClient(app)
    headers = {"X-API-Key": WORKER_KEY}
    worker_url = "/api/v1/media/session-detection"
    alice = clip_env["as_user"]("alice")
    video1_id = clip_env["video_id"]
    first = db.get(SessionVideo, video1_id)

    # Add a second video in the same session to verify session-level batching
    second = SessionVideo(
        session_id=first.session_id,
        owner_user_id=first.owner_user_id,
        bucket=first.bucket,
        object_key="inbox/2026-10-10/part2.mov",
        status="ready",
        duration_seconds=900.0,
        size_bytes=50_000_000,
        etag="etag-v2",
        recorded_at=first.recorded_at,
        recorded_date=first.recorded_date,
    )
    db.add(second)
    db.commit()
    video2_id = second.id

    scheduled_ids: list[int] = []
    monkeypatch.setattr(
        notification_service,
        "fanout_in_background",
        lambda ids: scheduled_ids.extend(ids),
    )

    assert alice.post(f"/api/v1/session-videos/{video1_id}/detection", headers=ORIGIN).status_code == 202
    assert alice.post(f"/api/v1/session-videos/{video2_id}/detection", headers=ORIGIN).status_code == 202

    assert db.query(Notification).filter_by(type="session_detection").count() == 0
    progress_url = f"/api/v1/shared-sessions/{first.session_id}/detection-progress"
    assert alice.get(progress_url).json()["etaSeconds"] is None

    # A scan that starts alerts nobody: the session page shows its progress.
    job1 = worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"]
    assert job1["video_id"] == video1_id
    assert db.query(Notification).filter_by(type="session_detection").count() == 0
    running = alice.get(progress_url).json()
    assert (running["running"], running["queued"]) == (1, 1)
    assert running["etaSeconds"] > 0
    res1 = worker.post(
        f"{worker_url}/{video1_id}/complete",
        headers=headers,
        json={"agent_id": "mac-media-01", "lease_token": job1["lease_token"], "camera": "known-view", "events": [[10.0, 9.5], [30.0, 9.2]]},
    )
    assert res1.status_code == 200
    assert db.query(Notification).filter_by(type="session_detection").count() == 0

    # Lease & complete video 2 -> whole session settled -> ONE owner-only notification with combined count (3)
    job2 = worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"]
    assert job2["video_id"] == video2_id
    complete_payload = {
        "agent_id": "mac-media-01",
        "lease_token": job2["lease_token"],
        "camera": "known-view",
        "events": [[20.0, 8.8]],
    }
    res2 = worker.post(f"{worker_url}/{video2_id}/complete", headers=headers, json=complete_payload)
    assert res2.status_code == 200
    # Idempotent retry of /complete must not emit a second notification
    res2_retry = worker.post(f"{worker_url}/{video2_id}/complete", headers=headers, json=complete_payload)
    assert res2_retry.status_code == 200

    notifs = db.query(Notification).filter_by(type="session_detection").order_by(Notification.id).all()
    assert len(notifs) == 1
    notif = notifs[0]
    notif_id = notif.id
    recorded = first.recorded_date.isoformat()
    session_id = first.session_id
    assert notif.user_id == first.owner_user_id
    assert notif.session_id == first.session_id
    # Stored as semantic state; every channel renders it. The payload channels
    # read is what parse_detection_payload returns (asserted below).
    assert notification_service.parse_detection_payload(notif) == {
        "outcome": "ready", "count": 3, "date": first.recorded_date.isoformat(),
    }
    assert scheduled_ids == [notif.id]

    inbox = alice.get("/api/v1/notifications").json()
    row = next(item for item in inbox["items"] if item["type"] == "session_detection")
    assert row["detection"] == {"outcome": "ready", "count": 3, "date": recorded}

    # Background push payload resolves deep link from persisted DB columns (no transient attr)
    fresh = db.get(Notification, notif_id)
    payload = json.loads(push_service._payload_for(fresh))
    assert payload["url"] == f"/triage?session={session_id}"
    assert payload["title"] == "Détection terminée — tri prêt"
    assert payload["body"].endswith("3 plongeons à trier")


def test_detection_fail_still_notifies_owner_if_sibling_completed_with_pending_clips(clip_env, monkeypatch):
    from app.models.notification import Notification

    monkeypatch.setattr(get_settings(), "session_detection_enabled", True)
    db = clip_env["db"]
    worker = TestClient(app)
    headers = {"X-API-Key": WORKER_KEY}
    worker_url = "/api/v1/media/session-detection"
    alice = clip_env["as_user"]("alice")
    video1_id = clip_env["video_id"]
    first = db.get(SessionVideo, video1_id)

    second = SessionVideo(
        session_id=first.session_id,
        owner_user_id=first.owner_user_id,
        bucket=first.bucket,
        object_key="inbox/2026-10-10/part2-fail.mov",
        status="ready",
        duration_seconds=900.0,
        size_bytes=50_000_000,
        etag="etag-v2-fail",
        recorded_at=first.recorded_at,
        recorded_date=first.recorded_date,
    )
    db.add(second)
    db.commit()
    video2_id = second.id

    assert alice.post(f"/api/v1/session-videos/{video1_id}/detection", headers=ORIGIN).status_code == 202
    assert alice.post(f"/api/v1/session-videos/{video2_id}/detection", headers=ORIGIN).status_code == 202

    job1 = worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"]
    worker.post(
        f"{worker_url}/{video1_id}/complete",
        headers=headers,
        json={"agent_id": "mac-media-01", "lease_token": job1["lease_token"], "camera": "known-view", "events": [[12.0, 9.1]]},
    )
    assert db.query(Notification).filter_by(type="session_detection").count() == 0

    job2 = worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"]
    res_fail = worker.post(
        f"{worker_url}/{video2_id}/fail",
        headers=headers,
        json={"agent_id": "mac-media-01", "lease_token": job2["lease_token"], "unsupported": True},
    )
    assert res_fail.status_code == 200
    notifs = db.query(Notification).filter_by(type="session_detection").order_by(Notification.id).all()
    assert len(notifs) == 1
    assert notifs[0].user_id == first.owner_user_id
    from app.services import notification_service
    meta = notification_service.parse_detection_payload(notifs[0])
    assert (meta["outcome"], meta["count"]) == ("ready", 1)


def test_unrecognized_camera_view_can_be_retried_after_a_detector_update(clip_env, monkeypatch):
    monkeypatch.setattr(get_settings(), "session_detection_enabled", True)
    worker = TestClient(app)
    headers = {"X-API-Key": WORKER_KEY}
    worker_url = "/api/v1/media/session-detection"
    alice = clip_env["as_user"]("alice")
    video_id = clip_env["video_id"]

    assert alice.post(f"/api/v1/session-videos/{video_id}/detection", headers=ORIGIN).status_code == 202
    job = worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"]
    worker.post(
        f"{worker_url}/{video_id}/fail",
        headers=headers,
        json={"agent_id": "mac-media-01", "lease_token": job["lease_token"], "unsupported": True},
    )
    assert alice.get(f"/api/v1/session-videos/{video_id}/detection").json()["status"] == "unsupported"

    retried = alice.post(f"/api/v1/session-videos/{video_id}/detection", headers=ORIGIN)
    assert retried.status_code == 202
    assert retried.json()["status"] == "queued"
    again = worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"]
    assert again is not None and again["video_id"] == video_id


def test_triage_modifiers_persist_publish_and_edit_published_dive(clip_env):
    from app.models.dive_modifier import DiveModifier

    db = clip_env["db"]
    client = clip_env["as_user"]("alice")
    cand = SessionClipCandidate(
        session_video_id=clip_env["video_id"],
        start_s=10.0,
        end_s=18.0,
        extraction_status="ready",
        source_etag="etag-v1",
        clip_video_uuid="mod-clip-uuid-1",
    )
    db.add(cand)
    db.commit()
    url = f"/api/v1/clip-triage/candidates/{cand.id}"

    # Reject unknown modifier codes
    bad = client.patch(url, headers=ORIGIN, json={"modifiers": ["NOPE"]})
    assert bad.status_code == 422

    # Keep, set DB + HU (unsorted/lowercase) and publish -> creates DiveModifier rows
    published = client.patch(
        url,
        headers=ORIGIN,
        json={
            "triage_status": "kept",
            "diver_id": clip_env["alice_diver_id"],
            "dive_code": "103B",
            "height": "3m",
            "platform_type": "springboard",
            "performance": "G",
            "modifiers": ["hu", "db"],
            "confirm_publish": True,
        },
    )
    assert published.status_code == 200, published.text
    body = published.json()
    assert body["modifiers"] == ["DB", "HU"]
    dive_id = body["dive_id"]
    assert dive_id is not None
    stored = sorted(
        row.modifier_code for row in db.query(DiveModifier).filter_by(dive_id=dive_id).all()
    )
    assert stored == ["DB", "HU"]

    # Post-publish edit replaces drill modifiers cleanly on the published dive
    edited = client.patch(
        url,
        headers=ORIGIN,
        json={"published_dive_id": dive_id, "modifiers": ["SD"]},
    )
    assert edited.status_code == 200, edited.text
    assert edited.json()["modifiers"] == ["SD"]
    stored_after = sorted(
        row.modifier_code for row in db.query(DiveModifier).filter_by(dive_id=dive_id).all()
    )
    assert stored_after == ["SD"]


def _second_session_video(db, first, *, key, etag, status="ready"):
    video = SessionVideo(
        session_id=first.session_id, owner_user_id=first.owner_user_id, bucket=first.bucket,
        object_key=key, status=status, duration_seconds=900.0, size_bytes=50_000_000, etag=etag,
        recorded_at=first.recorded_at, recorded_date=first.recorded_date,
    )
    db.add(video)
    db.commit()
    return video


def test_detection_waits_for_a_session_video_still_uploading(clip_env, monkeypatch):
    from app.models.notification import Notification

    monkeypatch.setattr(get_settings(), "session_detection_enabled", True)
    db = clip_env["db"]
    worker = TestClient(app)
    headers = {"X-API-Key": WORKER_KEY}
    worker_url = "/api/v1/media/session-detection"
    alice = clip_env["as_user"]("alice")
    first = db.get(SessionVideo, clip_env["video_id"])
    late_id = _second_session_video(db, first, key="inbox/2026-10-10/late.mov", etag="etag-late", status="ingesting").id
    first_id = first.id

    assert alice.post(f"/api/v1/session-videos/{first_id}/detection", headers=ORIGIN).status_code == 202
    job = worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"]
    worker.post(f"{worker_url}/{first_id}/complete", headers=headers, json={
        "agent_id": "mac-media-01", "lease_token": job["lease_token"], "camera": "known-view", "events": [[10.0, 9.5]],
    })
    # Part 2 of the phone upload has not landed: the batch is not settled yet.
    assert db.query(Notification).filter_by(type="session_detection").count() == 0

    db.get(SessionVideo, late_id).status = "ready"
    db.commit()
    assert alice.post(f"/api/v1/session-videos/{late_id}/detection", headers=ORIGIN).status_code == 202
    job2 = worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"]
    worker.post(f"{worker_url}/{late_id}/complete", headers=headers, json={
        "agent_id": "mac-media-01", "lease_token": job2["lease_token"], "camera": "known-view", "events": [[40.0, 9.0]],
    })
    assert db.query(Notification).filter_by(type="session_detection").count() == 1


def test_detection_job_that_exhausts_its_lease_still_settles_the_session(clip_env, monkeypatch):
    from app.models.notification import Notification
    from app.services import notification_service

    monkeypatch.setattr(get_settings(), "session_detection_enabled", True)
    db = clip_env["db"]
    worker = TestClient(app)
    headers = {"X-API-Key": WORKER_KEY}
    worker_url = "/api/v1/media/session-detection"
    alice = clip_env["as_user"]("alice")
    first = db.get(SessionVideo, clip_env["video_id"])
    scheduled: list[int] = []
    monkeypatch.setattr(notification_service, "fanout_in_background", lambda ids: scheduled.extend(ids))

    assert alice.post(f"/api/v1/session-videos/{first.id}/detection", headers=ORIGIN).status_code == 202
    worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"})
    job = db.get(SessionDetectionJob, first.id)
    job.attempts = session_detection.MAX_ATTEMPTS
    job.claim_until = datetime.utcnow() - timedelta(minutes=1)
    db.commit()

    # The next lease poll finalizes the crashed worker's job and alerts the owner.
    assert worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).status_code == 200
    db.expire_all()
    assert db.get(SessionDetectionJob, first.id).status == "failed"
    rows = db.query(Notification).filter_by(type="session_detection").order_by(Notification.id).all()
    assert [notification_service.parse_detection_payload(r)["outcome"] for r in rows] == ["failed"]
    assert scheduled == [row.id for row in rows]


def test_synchro_partner_rating_follows_the_partner_and_legacy_pairs_stay_editable(clip_env):
    db = clip_env["db"]
    client = clip_env["as_user"]("alice")
    first = clip_env["alice_diver_id"]
    partner = Diver(display_name="Partner One", canonical_name="partner one", active=True)
    other = Diver(display_name="Partner Two", canonical_name="partner two", active=True)
    db.add_all([partner, other])
    db.commit()
    partner_id, other_id = partner.id, other.id
    candidate = SessionClipCandidate(
        session_video_id=clip_env["video_id"], start_s=40, end_s=47,
        extraction_status="ready", source_etag="etag-v1",
    )
    db.add(candidate)
    db.commit()
    candidate_id = candidate.id
    url = f"/api/v1/clip-triage/candidates/{candidate_id}"
    base = {"dive_code": "101B", "height": "3m", "platform_type": "springboard"}

    kept = client.patch(url, headers=ORIGIN, json={
        "triage_status": "kept", "diver_id": first, "sync_partner_id": partner_id,
        **base, "performance": "G", "partner_performance": "M",
    })
    assert kept.status_code == 200, kept.text
    assert (kept.json()["performance"], kept.json()["partner_performance"]) == ("G", "M")
    assert kept.json()["metadata_complete"] is True

    # A different partner did not earn the previous partner's letter.
    swapped = client.patch(url, headers=ORIGIN, json={"sync_partner_id": other_id})
    assert swapped.status_code == 200, swapped.text
    assert (swapped.json()["performance"], swapped.json()["partner_performance"]) == ("G", None)
    assert swapped.json()["metadata_complete"] is False
    incomplete = client.get("/api/v1/clip-triage/candidates", params={"tab": "incomplete"}).json()
    assert candidate_id in [item["id"] for item in incomplete["items"]]
    assert client.patch(url, headers=ORIGIN, json={"partner_performance": "X"}).status_code == 422

    published = client.patch(url, headers=ORIGIN, json={"partner_performance": "P", "confirm_publish": True})
    assert published.status_code == 200, published.text
    dive_id = published.json()["dive_id"]
    pair = db.get(DiveSyncPair, dive_id)

    # A pair published before per-diver ratings: notes still save, a new rating needs both letters.
    pair.evidence = {"candidate_id": candidate_id}
    db.commit()
    edit = {"published_dive_id": dive_id}
    assert client.patch(url, headers=ORIGIN, json={**edit, "notes": "late entry"}).status_code == 200
    assert client.patch(url, headers=ORIGIN, json={**edit, "performance": "M"}).status_code == 422
    rated = client.patch(url, headers=ORIGIN, json={**edit, "performance": "M", "partner_performance": "G"})
    assert rated.status_code == 200, rated.text
    db.expire_all()
    dive = db.get(Dive, dive_id)
    assert (dive.performance, dive.phase1_performance, dive.phase2_performance) == ("M", None, None)
    assert db.get(DiveSyncPair, dive_id).evidence["second_diver_performance"] == "G"
    assert client.get(url).json()["partner_performance"] == "G"


def test_detection_reports_progress_and_time_remaining(clip_env, monkeypatch):
    monkeypatch.setattr(get_settings(), "session_detection_enabled", True)
    db = clip_env["db"]
    worker = TestClient(app)
    headers = {"X-API-Key": WORKER_KEY}
    worker_url = "/api/v1/media/session-detection"
    alice = clip_env["as_user"]("alice")
    video_id = clip_env["video_id"]
    status_url = f"/api/v1/session-videos/{video_id}/detection"
    duration = db.get(SessionVideo, video_id).duration_seconds

    queued = alice.post(status_url, headers=ORIGIN).json()
    assert queued["status"] == "queued" and queued["progress"] is None
    assert queued["eta_seconds"] is None

    job = worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"]
    beat = {"agent_id": "mac-media-01", "lease_token": job["lease_token"]}
    assert worker.post(f"{worker_url}/{video_id}/heartbeat", headers=headers, json=beat).status_code == 200
    # An agent that does not report progress gets an indeterminate bar, not 0 %.
    before_progress = alice.get(status_url).json()
    assert before_progress["progress"] is None
    assert before_progress["eta_seconds"] == round(duration * session_detection.DEFAULT_SECONDS_PER_FOOTAGE_S)

    # Once the heartbeat stops, the last forecast expires while the lease is still valid.
    row = db.get(SessionDetectionJob, video_id)
    row.claim_until -= session_detection.ETA_FRESHNESS + timedelta(seconds=1)
    db.commit()
    assert alice.get(status_url).json()["eta_seconds"] is None
    assert worker.post(f"{worker_url}/{video_id}/heartbeat", headers=headers, json=beat).status_code == 200

    # A scan that overruns its forecast has no reliable estimate.
    row = db.get(SessionDetectionJob, video_id)
    row.started_at = datetime.utcnow() - timedelta(seconds=duration * 10)
    db.commit()
    assert alice.get(status_url).json()["eta_seconds"] is None

    row = db.get(SessionDetectionJob, video_id)
    row.started_at = datetime.utcnow() - timedelta(seconds=100)
    db.commit()
    assert worker.post(f"{worker_url}/{video_id}/heartbeat", headers=headers, json={**beat, "progress": 0.5}).status_code == 200
    # A late, out-of-order heartbeat never moves the bar back.
    assert worker.post(f"{worker_url}/{video_id}/heartbeat", headers=headers, json={**beat, "progress": 0.2}).status_code == 200
    assert worker.post(f"{worker_url}/{video_id}/heartbeat", headers=headers, json={**beat, "progress": 2}).status_code == 422
    running = alice.get(status_url).json()
    assert running["status"] == "running" and running["progress"] == 0.5
    assert 95 <= running["eta_seconds"] <= 105  # 100 s elapsed for half the work

    worker.post(f"{worker_url}/{video_id}/complete", headers=headers, json={
        **beat, "camera": "known-view", "events": [[10.0, 9.5]],
    })
    done = alice.get(status_url).json()
    assert (done["status"], done["progress"], done["eta_seconds"]) == ("complete", None, None)
    # The finished scan now sets the speed used for the next estimates.
    learned = session_detection.seconds_per_footage_second(db)
    assert learned != session_detection.DEFAULT_SECONDS_PER_FOOTAGE_S and learned > 0


def test_queue_total_is_counted_once_for_assign_and_details_only(clip_env):
    db = clip_env["db"]
    client = clip_env["as_user"]("alice")
    for start in (100, 110, 120):
        db.add(SessionClipCandidate(session_video_id=clip_env["video_id"], start_s=start, end_s=start + 5,
                                    extraction_status="ready", source_etag="etag-v1"))
    db.commit()
    url = "/api/v1/clip-triage/candidates"
    first = client.get(url, params={"tab": "pending", "limit": 1}).json()
    assert first["total"] >= 3 and first["has_more"] is True
    later = client.get(url, params={"tab": "pending", "limit": 1, "cursor": first["next_cursor"]}).json() \
        if first.get("next_cursor") else client.get(url, params={"tab": "pending", "limit": 1, "offset": 1}).json()
    assert later["total"] is None
    assert client.get(url, params={"tab": "recent"}).json()["total"] is None


def test_a_late_video_without_a_scan_releases_the_session_alert(clip_env, monkeypatch):
    from app.models.notification import Notification

    monkeypatch.setattr(get_settings(), "session_detection_enabled", True)
    db = clip_env["db"]
    worker = TestClient(app)
    headers = {"X-API-Key": WORKER_KEY}
    worker_url = "/api/v1/media/session-detection"
    alice = clip_env["as_user"]("alice")
    first = db.get(SessionVideo, clip_env["video_id"])
    first_id = first.id
    late_id = _second_session_video(db, first, key="inbox/2026-10-10/late2.mov", etag="etag-late2", status="ingesting").id

    assert alice.post(f"/api/v1/session-videos/{first_id}/detection", headers=ORIGIN).status_code == 202
    job = worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"]
    worker.post(f"{worker_url}/{first_id}/complete", headers=headers, json={
        "agent_id": "mac-media-01", "lease_token": job["lease_token"], "camera": "known-view", "events": [[10.0, 9.5]],
    })
    assert db.query(Notification).filter_by(type="session_detection").count() == 0

    # Its probe fails: no scan will ever run for it, so the session settles now.
    db.get(SessionVideo, late_id).status = "failed"
    db.commit()
    sv_service._recheck_detection_settlement(db, late_id)
    assert db.query(Notification).filter_by(type="session_detection").count() == 1
    sv_service._recheck_detection_settlement(db, late_id)  # idempotent
    assert db.query(Notification).filter_by(type="session_detection").count() == 1


def test_partner_only_edit_keeps_the_primary_divers_phases(clip_env):
    db = clip_env["db"]
    client = clip_env["as_user"]("alice")
    partner = Diver(display_name="Partner Three", canonical_name="partner three", active=True)
    db.add(partner)
    db.commit()
    candidate = SessionClipCandidate(
        session_video_id=clip_env["video_id"], start_s=60, end_s=66, extraction_status="ready", source_etag="etag-v1",
        triage_status="kept", diver_id=clip_env["alice_diver_id"], sync_partner_id=partner.id,
        dive_code="101B", height="3m", platform_type="springboard",
        phase1_performance="G", phase2_performance="P", performance="P",
    )
    db.add(candidate)
    db.commit()
    url = f"/api/v1/clip-triage/candidates/{candidate.id}"
    res = client.patch(url, headers=ORIGIN, json={"performance": "P", "partner_performance": "M"})
    assert res.status_code == 200, res.text
    body = res.json()
    assert (body["performance"], body["phase1_performance"], body["phase2_performance"], body["partner_performance"]) == (
        "P", "G", "P", "M",
    )


def test_detection_waits_for_an_upload_still_being_probed(clip_env, monkeypatch):
    from app.models.notification import Notification

    monkeypatch.setattr(get_settings(), "session_detection_enabled", True)
    db = clip_env["db"]
    worker = TestClient(app)
    headers = {"X-API-Key": WORKER_KEY}
    worker_url = "/api/v1/media/session-detection"
    alice = clip_env["as_user"]("alice")
    first = db.get(SessionVideo, clip_env["video_id"])
    first_id = first.id
    # A phone upload being probed has no training session yet.
    probing = _second_session_video(db, first, key="inbox/2026-10-10/probing.mov", etag="etag-probe", status="claimed")
    probing.session_id = None
    db.commit()
    probing_id = probing.id

    assert alice.post(f"/api/v1/session-videos/{first_id}/detection", headers=ORIGIN).status_code == 202
    job = worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"]
    worker.post(f"{worker_url}/{first_id}/complete", headers=headers, json={
        "agent_id": "mac-media-01", "lease_token": job["lease_token"], "camera": "known-view", "events": [[10.0, 9.5]],
    })
    assert db.query(Notification).filter_by(type="session_detection").count() == 0

    db.get(SessionVideo, probing_id).status = "failed"
    db.commit()
    sv_service._recheck_detection_settlement(db, probing_id)  # no session: nothing to re-check here
    # The settlement sweep delivers the alert that was held back.
    retry_at = datetime.utcnow() + session_detection.SETTLEMENT_RETRY
    assert session_detection.sweep_settlements(db, now=retry_at) == 1
    assert db.query(Notification).filter_by(type="session_detection").count() == 1
    assert session_detection.sweep_settlements(db, now=retry_at) == 0


def test_detection_settlement_survives_an_inbox_write_failure(clip_env, monkeypatch):
    from sqlalchemy.exc import OperationalError
    from app.models.notification import Notification
    from app.services import notification_service

    monkeypatch.setattr(get_settings(), "session_detection_enabled", True)
    db = clip_env["db"]
    video_id = clip_env["video_id"]
    alice = clip_env["as_user"]("alice")
    worker = TestClient(app)
    worker_url = "/api/v1/media/session-detection"
    headers = {"X-API-Key": WORKER_KEY}
    assert alice.post(f"/api/v1/session-videos/{video_id}/detection", headers=ORIGIN).status_code == 202
    job = worker.post(f"{worker_url}/lease", headers=headers, json={"agent_id": "mac-media-01"}).json()["job"]

    def unavailable(*args, **kwargs):
        raise OperationalError(None, None, Exception("inbox database unavailable"))

    with monkeypatch.context() as patch:
        patch.setattr(notification_service, "create", unavailable)
        response = worker.post(f"{worker_url}/{video_id}/complete", headers=headers, json={
            "agent_id": "mac-media-01", "lease_token": job["lease_token"], "camera": "known-view",
            "events": [[10.0, 9.5]],
        })
    assert response.status_code == 200 and response.json()["status"] == "complete"
    db.expire_all()
    assert db.get(SessionDetectionJob, video_id).next_settlement_at is not None
    assert db.query(Notification).filter_by(type="session_detection").count() == 0
    assert session_detection.sweep_settlements(db) == 1
    assert db.query(Notification).filter_by(type="session_detection").count() == 1
    assert session_detection.sweep_settlements(db) == 0


def test_preview_poll_waits_for_staging_space(clip_env, monkeypatch):
    from app.services import clip_previews

    db = clip_env["db"]
    monkeypatch.setattr(clip_previews, "_scan_offset", 0)
    db.add(SessionClipCandidate(session_video_id=clip_env["video_id"], start_s=5, end_s=11))
    db.commit()
    with monkeypatch.context() as low_disk:
        low_disk.setattr(shutil, "disk_usage", lambda _: shutil._ntuple_diskusage(1000, 999, 1))
        assert clip_previews.next_preview_jobs(db) == []
        assert list(clip_previews._claims_dir().glob("*")) == []
    assert len(clip_previews.next_preview_jobs(db)) == 1


def test_detector_records_match_log_in_one_batch(clip_env):
    from sqlalchemy import event
    from app.models.session_clip_triage import SessionClipRunMatch

    db = clip_env["db"]
    inserts = []

    def count_inserts(conn, cursor, statement, params, context, executemany):
        if statement.startswith("INSERT INTO session_clip_run_matches"):
            inserts.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", count_inserts)
    try:
        result = triage_service.submit_clip_run(
            db, video_id=clip_env["video_id"], detector_name="test", detector_version="v1",
            candidates=[{"start_s": i, "end_s": i + 6} for i in range(10, 210, 10)],
        )
    finally:
        event.remove(engine, "before_cursor_execute", count_inserts)
    assert len(inserts) == 1
    assert db.query(SessionClipRunMatch).filter_by(run_id=result["run_id"], was_new=True).count() == 20


def test_skipped_clips_self_triage_from_session_card(clip_env):
    """Non-manager divers can claim skipped clips from the session card without seeing or altering admin/other clips."""
    from uuid import uuid4

    db = clip_env["db"]
    api_client = TestClient(app)
    video_id = clip_env["video_id"]
    session_id = clip_env["session_id"]
    bob_diver_id = clip_env["bob_diver_id"]
    alice_diver_id = clip_env["alice_diver_id"]

    # Third diver Charlie with own profile, and a member Dave with no owned diver profile.
    charlie_user = AppUser(email=f"charlie-{uuid4().hex[:6]}@example.test", display_name="Charlie", role="diver")
    dave_user = AppUser(email=f"dave-{uuid4().hex[:6]}@example.test", display_name="Dave", role="diver")
    charlie_diver = Diver(display_name="Charlie", canonical_name=f"charlie-{uuid4().hex[:6]}")
    db.add_all([charlie_user, dave_user, charlie_diver])
    db.flush()
    db.add(UserDiverAccess(user_id=charlie_user.id, diver_id=charlie_diver.id, access_kind="OWNER"))
    charlie_diver_id = charlie_diver.id

    now = datetime.utcnow()
    pending_clip = SessionClipCandidate(session_video_id=video_id, start_s=10, end_s=16)
    rejected_clip = SessionClipCandidate(
        session_video_id=video_id, start_s=20, end_s=26,
        triage_status="rejected", reject_reason="false_positive",
    )
    skipped_1 = SessionClipCandidate(session_video_id=video_id, start_s=30, end_s=36, skipped_at=now)
    skipped_2 = SessionClipCandidate(session_video_id=video_id, start_s=40, end_s=46, skipped_at=now)
    db.add_all([pending_clip, rejected_clip, skipped_1, skipped_2])
    db.commit()
    pending_id, rejected_id, s1_id, s2_id = pending_clip.id, rejected_clip.id, skipped_1.id, skipped_2.id

    def _member_client(user_obj: AppUser) -> TestClient:
        from app.services import sessions as auth_sessions
        c = TestClient(app)
        token, _ = auth_sessions.create_session(db, user_id=user_obj.id, ttl_seconds=3600)
        c.cookies.set(get_settings().auth_cookie_name, token)
        return c

    bob = _member_client(db.get(AppUser, clip_env["bob_user_id"]))
    alice = _member_client(db.get(AppUser, clip_env["admin_id"]))
    charlie = _member_client(charlie_user)
    dave = _member_client(dave_user)

    # Admin sees skipped count on both the session card and global summary.
    alice_sess = alice.get(f"/api/v1/shared-sessions/{session_id}").json()
    assert alice_sess["clip_triage"]["skipped"] == 2
    assert alice_sess["clip_triage"]["pending"] == 1
    assert alice.get("/api/v1/clip-triage/summary").json()["skipped_count"] == 2

    # Global summary (no session_id) stays locked down for Bob (hides global /triage entry).
    bob_global = bob.get("/api/v1/clip-triage/summary").json()
    assert bob_global["can_manage"] is False
    assert not bob_global.get("self_triage")
    assert bob_global["sessions"] == []
    assert bob.get("/api/v1/clip-triage/candidates").json()["items"] == []

    # Dave (no owned diver profile) gets no self-triage access anywhere.
    dave_sess = dave.get(f"/api/v1/shared-sessions/{session_id}").json()
    assert dave_sess["clip_triage"] is None
    assert dave.get("/api/v1/clip-triage/summary", params={"session_id": session_id}).json().get("self_triage") is None
    assert dave.get(f"/api/v1/clip-triage/candidates/{s1_id}").status_code == 404

    # Bob sees self-triage counts on the session card with zero leakage of pending/rejected.
    bob_sess = bob.get(f"/api/v1/shared-sessions/{session_id}").json()
    assert bob_sess["clip_triage"]["self_triage"] is True
    assert bob_sess["clip_triage"]["pending"] == 0
    assert bob_sess["clip_triage"]["skipped"] == 2
    assert bob_sess["clip_triage"]["rejected"] == 0
    assert bob_sess["clip_triage"]["total"] == 2

    bob_sum = bob.get("/api/v1/clip-triage/summary", params={"session_id": session_id}).json()
    assert bob_sum["can_manage"] is False
    assert bob_sum["self_triage"] is True
    assert bob_sum["pending_count"] == 2
    assert bob_sum["skipped_count"] == 2
    assert bob_sum["sessions"][0]["session_id"] == session_id

    # Queue returns ONLY skipped clips, no rotation leakage, only Bob's own diver.
    bob_q = bob.get("/api/v1/clip-triage/candidates", params={"session_id": session_id}).json()
    assert {item["id"] for item in bob_q["items"]} == {s1_id, s2_id}
    assert bob_q["rotation"] == []
    assert [d["id"] for d in bob_q["divers"]] == [bob_diver_id]
    assert [d["id"] for d in bob.get("/api/v1/clip-triage/divers", params={"session_id": session_id}).json()["items"]] == [bob_diver_id]

    # Uniform 404 on admin's pending and rejected clips.
    assert bob.get(f"/api/v1/clip-triage/candidates/{pending_id}").status_code == 404
    assert bob.get(f"/api/v1/clip-triage/candidates/{rejected_id}").status_code == 404
    assert bob.patch(f"/api/v1/clip-triage/candidates/{pending_id}", headers=ORIGIN, json={"diver_id": bob_diver_id, "triage_status": "kept"}).status_code == 404

    # Forbidden actions on skipped clips: server skip, reject, auto_assigned, other diver, edit without claiming.
    assert bob.patch(f"/api/v1/clip-triage/candidates/{s1_id}", headers=ORIGIN, json={"skip": True}).status_code == 403
    assert bob.patch(f"/api/v1/clip-triage/candidates/{s1_id}", headers=ORIGIN, json={"triage_status": "rejected"}).status_code == 403
    assert bob.patch(f"/api/v1/clip-triage/candidates/{s1_id}", headers=ORIGIN, json={"diver_id": alice_diver_id, "triage_status": "kept"}).status_code == 403
    assert bob.patch(f"/api/v1/clip-triage/candidates/{s1_id}", headers=ORIGIN, json={"dive_code": "103B"}).status_code == 403
    assert bob.patch(f"/api/v1/clip-triage/candidates/{s1_id}", headers=ORIGIN, json={"auto_assigned": True, "diver_id": bob_diver_id}).status_code == 403
    assert bob.post("/api/v1/clip-triage/events", headers=ORIGIN, json={"client_session": "self-triage-1", "events": [{"seq": 1, "at": 1000.0, "event": "decision"}]}).status_code == 403

    # Bob claims skipped clip #1; Charlie immediately loses access to it (404) while still seeing #2.
    claimed = bob.patch(
        f"/api/v1/clip-triage/candidates/{s1_id}",
        headers=ORIGIN,
        json={"diver_id": bob_diver_id, "triage_status": "kept", "confirm_publish": False},
    )
    assert claimed.status_code == 200, claimed.text
    assert claimed.json()["triage_status"] == "kept"
    assert claimed.json()["diver_id"] == bob_diver_id
    assert [i["id"] for i in bob.get("/api/v1/clip-triage/candidates", params={"session_id": session_id, "tab": "incomplete"}).json()["items"]] == [s1_id]
    assert charlie.get(f"/api/v1/clip-triage/candidates/{s1_id}").status_code == 404
    assert charlie.patch(f"/api/v1/clip-triage/candidates/{s1_id}", headers=ORIGIN, json={"diver_id": charlie_diver_id, "triage_status": "kept"}).status_code == 404
    assert [i["id"] for i in charlie.get("/api/v1/clip-triage/candidates", params={"session_id": session_id}).json()["items"]] == [s2_id]

    # Bob adds a draft detail then returns the clip -> lands back in skipped pool, draft cleared, not in admin's pending queue.
    assert bob.patch(f"/api/v1/clip-triage/candidates/{s1_id}", headers=ORIGIN, json={"dive_code": "103B", "notes": "my note"}).status_code == 200
    returned = bob.patch(f"/api/v1/clip-triage/candidates/{s1_id}", headers=ORIGIN, json={"triage_status": "pending"})
    assert returned.status_code == 200, returned.text
    db.expire_all()
    row = db.get(SessionClipCandidate, s1_id)
    assert row.triage_status == "pending"
    assert row.skipped_at is not None
    assert row.diver_id is None
    assert row.dive_code is None
    assert row.notes is None
    assert not triage_service._candidate_self_claimed(row)
    assert [i["id"] for i in alice.get("/api/v1/clip-triage/candidates").json()["items"]] == [pending_id]
    assert {i["id"] for i in charlie.get("/api/v1/clip-triage/candidates", params={"session_id": session_id}).json()["items"]} == {s1_id, s2_id}

    # Bob claims #1, fills details, confirms publish -> Mac cut completes and publishes a real Dive!
    assert bob.patch(
        f"/api/v1/clip-triage/candidates/{s1_id}",
        headers=ORIGIN,
        json={
            "diver_id": bob_diver_id,
            "dive_code": "103B",
            "height": "3m",
            "performance": "G",
            "triage_status": "kept",
            "confirm_publish": True,
        },
    ).status_code == 200
    jobs = api_client.post(
        "/api/v1/media/clip-cuts/lease",
        headers={"X-API-Key": WORKER_KEY},
        json={"agent_id": "mac-media-01", "limit": 2},
    ).json()["jobs"]
    job = next(j for j in jobs if j["candidate_id"] == s1_id)
    mp4 = _make_real_mp4_bytes(clip_env["tmp_path"], duration_s=6.0, name="self_claim_6s.mp4")
    complete = api_client.post(
        f"/api/v1/media/clip-cuts/{s1_id}/complete",
        headers={
            "X-API-Key": WORKER_KEY,
            "X-Media-Agent-Id": "mac-media-01",
            "X-Lease-Token": job["lease_token"],
            "X-Cut-Revision": str(job["cut_revision"]),
        },
        content=mp4,
    )
    assert complete.status_code == 200, complete.text
    assert complete.json()["extraction_status"] == "published"
    assert complete.json()["dive_id"] is not None

    # Hiding the session video hides self-triage access completely.
    video = db.get(SessionVideo, video_id)
    video.hidden = True
    db.commit()
    assert bob.get("/api/v1/clip-triage/summary", params={"session_id": session_id}).json().get("self_triage") is None
    assert bob.get(f"/api/v1/clip-triage/candidates/{s2_id}").status_code == 404
