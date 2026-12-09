"""Kept triage clips sent to their diver before the coach details them."""
from __future__ import annotations

import uuid

from fastapi.testclient import TestClient

from app.main import app
from app.models.dive import Dive
from app.models.session_clip_triage import SessionClipCandidate
from app.models.user_auth import AppUser
from app.services import session_clip_triage as triage_service
from tests.test_member_dive_visibility import workspace  # noqa: F401
from tests.test_session_clip_triage import (  # noqa: F401
    API_KEY,
    ORIGIN,
    WORKER_KEY,
    _make_real_mp4_bytes,
    clip_env,
)


def _two_kept_clips(clip_env):
    video_id = clip_env["video_id"]
    TestClient(app).post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "springboard",
            "detector_version": "v1",
            "candidates": [{"start_s": 100.0, "end_s": 112.0}, {"start_s": 300.0, "end_s": 312.0}],
        },
    )
    alice = clip_env["as_user"]("alice")
    items = alice.get("/api/v1/clip-triage/candidates").json()["items"]
    bob_clip, alice_clip = sorted(item["id"] for item in items)
    for clip_id, diver_id in ((bob_clip, clip_env["bob_diver_id"]), (alice_clip, clip_env["alice_diver_id"])):
        response = clip_env["as_user"]("alice").patch(
            f"/api/v1/clip-triage/candidates/{clip_id}",
            headers=ORIGIN,
            json={"triage_status": "kept", "diver_id": diver_id},
        )
        assert response.status_code == 200, response.text
    return bob_clip, alice_clip


def test_coach_sends_session_clips_and_diver_fills_code_and_height_only(clip_env):
    db = clip_env["db"]
    session_id = clip_env["session_id"]
    bob_clip, alice_clip = _two_kept_clips(clip_env)

    admin = db.get(AppUser, clip_env["admin_id"])
    counts = triage_service._triage_counts_for_sessions(db, [session_id], admin)
    assert counts[session_id]["shareable"] == 2

    # Nothing is visible before the coach sends it; a diver cannot send.
    assert clip_env["as_user"]("bob").get("/api/v1/clip-triage/shared").json()["items"] == []
    assert clip_env["as_user"]("bob").post(
        f"/api/v1/clip-triage/sessions/{session_id}/share-with-divers", headers=ORIGIN
    ).status_code == 404

    sent = clip_env["as_user"]("alice").post(
        f"/api/v1/clip-triage/sessions/{session_id}/share-with-divers", headers=ORIGIN
    )
    assert sent.json() == {"shared": 2}
    assert clip_env["as_user"]("alice").post(
        f"/api/v1/clip-triage/sessions/{session_id}/share-with-divers", headers=ORIGIN
    ).json() == {"shared": 0}
    admin = db.get(AppUser, clip_env["admin_id"])
    assert triage_service._triage_counts_for_sessions(db, [session_id], admin)[session_id]["shareable"] == 0

    shared = clip_env["as_user"]("bob").get("/api/v1/clip-triage/shared").json()["items"]
    assert [item["id"] for item in shared] == [bob_clip]
    assert shared[0]["saved"] is False
    assert shared[0]["diver_name"] == "bob"

    bob = clip_env["as_user"]("bob")
    assert bob.patch(f"/api/v1/clip-triage/shared/{bob_clip}", headers=ORIGIN, json={"performance": "G"}).status_code == 422
    assert bob.patch(f"/api/v1/clip-triage/shared/{alice_clip}", headers=ORIGIN, json={"dive_code": "105B"}).status_code == 404
    assert bob.patch(f"/api/v1/clip-triage/shared/{bob_clip}", headers=ORIGIN, json={"dive_code": "nope"}).status_code == 422
    filled = bob.patch(
        f"/api/v1/clip-triage/shared/{bob_clip}",
        headers=ORIGIN,
        json={"dive_code": "105B", "height": "3m", "platform_type": "springboard"},
    )
    assert filled.status_code == 200, filled.text
    # Not cut yet: it heads to the library and leaves the waiting list now.
    assert filled.json()["in_library"] is False
    assert bob.get("/api/v1/clip-triage/shared").json()["items"] == []

    coach_view = clip_env["as_user"]("alice").get(f"/api/v1/clip-triage/candidates/{bob_clip}").json()
    assert coach_view["dive_code"] == "105B"
    assert coach_view["height"] == "3m"
    assert coach_view["shared_with_diver"] is True
    assert coach_view["details_from_diver"] is True
    assert coach_view["performance"] is None

    # A rejected clip leaves the diver's list.
    clip_env["as_user"]("alice").patch(
        f"/api/v1/clip-triage/candidates/{alice_clip}",
        headers=ORIGIN,
        json={"triage_status": "rejected", "reject_reason": "other"},
    )
    assert clip_env["as_user"]("alice").get("/api/v1/clip-triage/shared").json()["items"] == []


def _mark_cut(db, clip_id):
    row = db.get(SessionClipCandidate, clip_id)
    db.refresh(row)
    row.extraction_status = "ready"
    row.source_etag = "etag-v1"
    row.clip_video_uuid = row.clip_video_uuid or str(uuid.uuid4())
    db.commit()


def test_saved_clip_becomes_the_divers_unrated_dive_and_the_coach_rates_it_later(clip_env):
    db = clip_env["db"]
    bob_clip, _ = _two_kept_clips(clip_env)
    _mark_cut(db, bob_clip)
    clip_env["as_user"]("alice").post(
        f"/api/v1/clip-triage/sessions/{clip_env['session_id']}/share-with-divers", headers=ORIGIN
    )
    bob = clip_env["as_user"]("bob")
    assert bob.patch(
        f"/api/v1/clip-triage/shared/{bob_clip}", headers=ORIGIN, json={"dive_code": "105B"}
    ).status_code == 422
    saved = bob.patch(
        f"/api/v1/clip-triage/shared/{bob_clip}",
        headers=ORIGIN,
        json={"dive_code": "105B", "height": "3m", "platform_type": "springboard"},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["in_library"] is True
    assert bob.get("/api/v1/clip-triage/shared").json()["items"] == []

    db.expire_all()
    row = db.get(SessionClipCandidate, bob_clip)
    dive_id = row.dive_id
    dive = db.get(Dive, dive_id)
    assert dive.diver_id == clip_env["bob_diver_id"]
    assert dive.dive_code == "105B" and dive.height == "3m"
    assert dive.performance is None and dive.performance_numeric is None
    # Saved by its owner: no acceptance step, private like any accepted deposit.
    assert dive.accepted_at is not None
    assert dive.visibility == "private"
    assert dive.deposited_by_user_id == clip_env["admin_id"]

    # The coach finds it in Details and adds the rating; it then leaves the queue.
    alice = clip_env["as_user"]("alice")
    details = alice.get("/api/v1/clip-triage/candidates", params={"tab": "incomplete"}).json()["items"]
    assert bob_clip in [item["id"] for item in details]
    rated = alice.patch(
        f"/api/v1/clip-triage/candidates/{bob_clip}", headers=ORIGIN, json={"published_dive_id": dive_id, "performance": "G"},
    )
    assert rated.status_code == 200, rated.text
    db.expire_all()
    dive = db.get(Dive, dive_id)
    assert dive.performance == "G" and dive.performance_numeric is not None
    details = alice.get("/api/v1/clip-triage/candidates", params={"tab": "incomplete"}).json()["items"]
    assert bob_clip not in [item["id"] for item in details]


def test_one_clip_download_serves_the_preview_as_an_attachment(clip_env):
    from app.services import clip_previews

    clip_previews._claims.clear()
    bob_clip, alice_clip = _two_kept_clips(clip_env)
    api_client = TestClient(app)
    worker = {"X-API-Key": WORKER_KEY}
    jobs = api_client.post(
        "/api/v1/media/clip-previews/jobs", headers=worker, json={"agent_id": "mac-media-01", "limit": 4}
    ).json()["jobs"]
    mp4 = _make_real_mp4_bytes(clip_env["tmp_path"], duration_s=2.0, name="dl.mp4")
    for job in jobs:
        assert api_client.put(
            f"/api/v1/media/clip-previews/{job['candidate_id']}",
            params={"start_s": job["start_s"], "end_s": job["end_s"]},
            headers={**worker, "X-Media-Agent-Id": "mac-media-01", "Content-Type": "video/mp4"},
            content=mp4,
        ).status_code == 204

    coach = clip_env["as_user"]("alice").get(f"/api/v1/clip-triage/candidates/{bob_clip}/download")
    assert coach.status_code == 200
    assert coach.headers["content-disposition"].startswith('attachment; filename="')
    assert "_bob_clip" in coach.headers["content-disposition"]
    # nginx serves the bytes (X-Accel-Redirect); the app only authorizes and names them.
    assert coach.content == mp4 or coach.headers.get("x-accel-redirect")

    # Divers only reach their own clips, and only once the coach sent them.
    assert clip_env["as_user"]("bob").get(f"/api/v1/clip-triage/candidates/{bob_clip}/download").status_code == 404
    clip_env["as_user"]("alice").post(
        f"/api/v1/clip-triage/sessions/{clip_env['session_id']}/share-with-divers", headers=ORIGIN
    )
    assert clip_env["as_user"]("bob").get(f"/api/v1/clip-triage/candidates/{bob_clip}/download").status_code == 200
    assert clip_env["as_user"]("bob").get(f"/api/v1/clip-triage/candidates/{alice_clip}/download").status_code == 404
    shared = clip_env["as_user"]("bob").get("/api/v1/clip-triage/shared").json()["items"][0]
    assert clip_env["as_user"]("bob").get(shared["preview_url"], headers={"Range": "bytes=0-9"}).status_code in (200, 206)
