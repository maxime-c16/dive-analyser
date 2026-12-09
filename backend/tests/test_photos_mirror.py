from __future__ import annotations

import hashlib
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.models.dive import Dive
from app.models.diver import Diver
from app.models.media import MediaAgent
from app.models.photos_asset import PhotosAsset, PhotosAssetAgentIdentity
from app.models.photos_mirror import PhotosMirrorImport
from app.models.session_clip_triage import SessionClipCandidate
from app.models.session_video import SessionVideo
from app.services import photos_mirror, session_videos as sv_service
from tests.test_member_dive_visibility import workspace  # noqa: F401

WORKER_KEY = "test-mirror-worker-key-abcdef123456"
SYNC_KEY = {"X-API-Key": "test-api-key-1234567890abcdef"}
AGENT = {"agent_id": "mac-media-01"}
LOCAL_UUID = "0F1E2D3C-4B5A-6978-8796-A5B4C3D2E1F0"


@pytest.fixture
def mirror_env(workspace, monkeypatch):
    db, _as_user, _dives, _users, training_id = workspace
    monkeypatch.setattr(get_settings(), "shared_sessions_enabled", True)
    presigned = []
    monkeypatch.setattr(sv_service, "presign_get",
                        lambda bucket, key, ttl, **kw: presigned.append(kw) or f"https://b2.example/{key}")
    db.add(MediaAgent(id="mac-media-01", hostname="mac", active=True, leasing_enabled=True,
                      api_key_sha256=hashlib.sha256(WORKER_KEY.encode()).hexdigest(), capabilities=["original"]))
    alice = db.query(Diver).filter_by(canonical_name="alice").one()
    bob = db.query(Diver).filter_by(canonical_name="bob").one()
    video = SessionVideo(session_id=training_id, owner_user_id=1, bucket="diveanalyzer-sessions",
                         object_key="inbox/IMG_1.MOV", etag="etag-v1", status="ready",
                         recorded_at=datetime(2026, 11, 25, 17, 0, 0), recorded_date=date(2026, 11, 25),
                         color_transfer="arib-std-b67", video_codec="hevc")
    db.add(video)
    db.flush()

    def clip(diver, *, partner=None, start=60.0, in_photos=False, synced=False):
        asset = PhotosAsset(video_uuid=f"clip-{diver.id}-{start}")
        db.add(asset)
        db.flush()
        if in_photos:
            db.add(PhotosAssetAgentIdentity(photos_asset_id=asset.id, agent_id="mac-media-01",
                                            local_uuid=f"local-{start}"))
        dive = Dive(session_id=training_id, diver_id=diver.id, dive_code="101B", performance="G",
                    performance_numeric=3, phase1_performance="G", phase2_performance="M", height="3m",
                    is_sync=partner is not None, video_uuid=asset.video_uuid, photos_asset_id=asset.id,
                    dive_datetime=video.recorded_at + timedelta(seconds=start),
                    synced_at=datetime.utcnow() if synced else None)
        db.add(dive)
        db.flush()
        db.add(SessionClipCandidate(session_video_id=video.id, start_s=start, end_s=start + 6,
                                    triage_status="kept", extraction_status="ready", diver_id=diver.id,
                                    sync_partner_id=partner.id if partner else None, dive_id=dive.id))
        db.flush()
        return dive.id

    ids = {
        "solo": clip(alice, start=60.0),
        "partner": clip(bob, partner=alice, start=120.0),
        "bob": clip(bob, start=180.0),
        "in_photos": clip(alice, start=240.0, in_photos=True),
        "synced": clip(alice, start=300.0, synced=True),
    }
    db.commit()
    client = TestClient(app)
    client.headers["X-API-Key"] = WORKER_KEY
    return db, client, ids, video, presigned


def test_preview_lists_only_app_only_clips_of_primary_diver(mirror_env):
    _db, client, ids, _video, _ = mirror_env
    body = client.post("/api/v1/media/photos-mirror/preview", json=AGENT).json()
    assert [i["dive_id"] for i in body["items"]] == [ids["solo"], ids["partner"]]
    assert body["items"][0]["caption"] == "101B G/M 3m"
    assert body["items"][1]["caption"] == "101B G/M 3m SYNC"
    assert body["items"][0]["duration_s"] == 6.0


def test_lease_complete_and_sync_ignores_the_photos_copy(mirror_env):
    db, client, ids, _video, presigned = mirror_env
    job = client.post("/api/v1/media/photos-mirror/lease", json=AGENT).json()["job"]
    assert job["dive_id"] == ids["solo"]
    assert (job["start_s"], job["end_s"]) == (60.0, 66.0)
    assert job["creation_date"] == "2026-11-25T17:01:00+00:00"
    assert job["filename_stem"] == f"diveanalyser-mirror-{ids['solo']}"
    assert presigned[-1]["if_match"] == "etag-v1"

    receipt = {**AGENT, "lease_token": job["lease_token"], "local_uuid": LOCAL_UUID,
               "sha256": "b" * 64, "size_bytes": 1234, "caption_applied": True}
    wrong = client.post(f"/api/v1/media/photos-mirror/{job['job_id']}/complete",
                        json={**receipt, "lease_token": "nope"})
    assert wrong.status_code == 409
    done = client.post(f"/api/v1/media/photos-mirror/{job['job_id']}/complete", json=receipt)
    assert done.status_code == 200, done.text

    dives_before = db.query(Dive).count()
    sync = TestClient(app).post("/api/v1/videos/sync", headers=SYNC_KEY, json={
        "dive_code": "101B", "height": "3m", "phase1_performance": "G", "phase2_performance": "M",
        "video_uuid": LOCAL_UUID, "date": "2026-11-25T17:01:00", "is_sync": False, "is_smack": False,
        "person_name": None,
    })
    assert sync.status_code == 201, sync.text
    assert sync.json() == {"dive_id": ids["solo"], "message": "Photos copy of an app clip; ignored",
                           "created": False, "updated": False}
    batch = TestClient(app).post("/api/v1/videos/batch", headers=SYNC_KEY, json={"videos": [{
        "dive_code": "101B", "height": "3m", "performance": "G", "video_uuid": LOCAL_UUID,
        "date": "2026-11-25T17:01:00", "is_sync": False, "is_smack": False, "person_name": None,
    }]})
    assert batch.status_code == 200, batch.text
    assert batch.json()["succeeded"] == 1
    assert db.query(Dive).count() == dives_before

    # Already imported: preview no longer lists it, next lease is the synchro.
    preview = client.post("/api/v1/media/photos-mirror/preview", json=AGENT).json()
    assert [i["dive_id"] for i in preview["items"]] == [ids["partner"]]
    assert client.post("/api/v1/media/photos-mirror/lease", json=AGENT).json()["job"]["dive_id"] == ids["partner"]


def test_fail_requeues_then_gives_up_and_defer_keeps_attempts(mirror_env):
    db, client, ids, _video, _ = mirror_env
    for attempt in range(photos_mirror.MAX_ATTEMPTS):
        job = client.post("/api/v1/media/photos-mirror/lease", json=AGENT).json()["job"]
        assert job["dive_id"] == ids["solo"]
        client.post(f"/api/v1/media/photos-mirror/{job['job_id']}/fail",
                    json={**AGENT, "lease_token": job["lease_token"], "error": "ffmpeg_failed"})
    row = db.query(PhotosMirrorImport).filter_by(dive_id=ids["solo"]).one()
    db.refresh(row)
    assert (row.status, row.attempts) == ("failed", photos_mirror.MAX_ATTEMPTS)

    job = client.post("/api/v1/media/photos-mirror/lease", json=AGENT).json()["job"]
    assert job["dive_id"] == ids["partner"]
    client.post(f"/api/v1/media/photos-mirror/{job['job_id']}/fail",
                json={**AGENT, "lease_token": job["lease_token"], "error": "photos_busy", "defer": True})
    row = db.query(PhotosMirrorImport).filter_by(dive_id=ids["partner"]).one()
    db.refresh(row)
    assert (row.status, row.attempts) == ("queued", 0)


def test_dive_that_became_photos_backed_is_not_leased(mirror_env):
    db, client, ids, _video, _ = mirror_env
    client.post("/api/v1/media/photos-mirror/preview", json=AGENT)
    db.query(Dive).filter(Dive.id.in_([ids["solo"], ids["partner"]])).update(
        {Dive.synced_at: datetime.utcnow()}, synchronize_session=False)
    db.add(PhotosMirrorImport(dive_id=ids["solo"], status="queued"))
    db.commit()
    assert client.post("/api/v1/media/photos-mirror/lease", json=AGENT).json()["job"] is None
    row = db.query(PhotosMirrorImport).filter_by(dive_id=ids["solo"]).one()
    db.refresh(row)
    assert (row.status, row.last_error) == ("failed", "no_longer_eligible")


def test_unknown_worker_key_is_refused(mirror_env):
    _db, client, _ids, _video, _ = mirror_env
    client.headers["X-API-Key"] = "not-a-worker-key-000000000000"
    assert client.post("/api/v1/media/photos-mirror/lease", json=AGENT).status_code in (401, 403)


def test_sync_keeps_working_before_the_migration(workspace):
    db = workspace[0]
    PhotosMirrorImport.__table__.drop(db.get_bind())
    db.commit()
    assert photos_mirror.mirrored_dive_id(db, LOCAL_UUID) is None
    # The session is still usable afterwards (savepoint rolled back).
    assert db.query(Dive).count() > 0
