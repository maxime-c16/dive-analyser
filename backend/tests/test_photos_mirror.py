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
from tests.test_member_dive_visibility import workspace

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
    solo, partner = body["items"]
    assert solo["title"] == "101B · Plongeon avant carpé · 3 m"
    assert solo["caption"] == "101B G/M 3m\nEnvol G · Entrée M"
    assert solo["keywords"] == ["DiveAnalyser", "Avant", "Carpé", "3 m", "Note G"]
    assert solo["duration_s"] == 6.0
    # Synchro where the primary diver is the partner: names the other diver, no auto-favorite.
    assert partner["caption"] == "101B G/M 3m SYNC\nEnvol G · Entrée M · Synchro avec bob"
    assert "Synchro" in partner["keywords"] and partner["favorite"] is False


def test_lease_complete_and_sync_ignores_the_photos_copy(mirror_env):
    db, client, ids, _video, presigned = mirror_env
    job = client.post("/api/v1/media/photos-mirror/lease", json=AGENT).json()["job"]
    assert job["dive_id"] == ids["solo"]
    assert (job["start_s"], job["end_s"]) == (60.0, 66.0)
    assert job["creation_date"] == "2026-11-25T17:01:00+00:00"
    assert job["filename_stem"] == f"diveanalyser-mirror-{ids['solo']}"
    assert job["kind"] == "import" and job["metadata"]["title"].startswith("101B")
    assert presigned[-1]["if_match"] == "etag-v1"

    receipt = {**AGENT, "lease_token": job["lease_token"], "local_uuid": LOCAL_UUID,
               "sha256": "b" * 64, "size_bytes": 1234,
               "metadata_sha256": job["metadata"]["sha256"]}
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


def test_lease_can_be_restricted_to_given_dives(mirror_env):
    _db, client, ids, _video, _ = mirror_env
    job = client.post("/api/v1/media/photos-mirror/lease",
                      json={**AGENT, "dive_ids": [ids["partner"]]}).json()["job"]
    assert job["dive_id"] == ids["partner"]
    assert client.post("/api/v1/media/photos-mirror/lease",
                       json={**AGENT, "dive_ids": [ids["bob"]]}).json()["job"] is None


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


@pytest.mark.parametrize("code,name", [
    ("101B", "Plongeon avant carpé"),
    ("100A", "Saut avant droit"),
    ("201C", "Plongeon arrière groupé"),
    ("103C", "Avant 1½ salto groupé"),
    ("105B", "Avant 2½ saltos carpé"),
    ("112B", "Avant 1 salto volant carpé"),
    ("403C", "Retourné 1½ salto groupé"),
    ("301A", "Plongeon renversé droit"),
    ("5231D", "Arrière 1½ salto ½ vrille libre"),
    ("5132D", "Avant 1½ salto 1 vrille libre"),
    ("612B", "Équilibre avant 1 salto carpé"),
    ("6243D", "Équilibre arrière 2 saltos 1½ vrille libre"),
    ("L", None), ("901Z", None),
])
def test_french_names(code, name):
    from app.services.photos_mirror_metadata import french_name
    assert french_name(code) == name


def test_favorite_is_perfect_or_first_success_of_code_and_height(mirror_env):
    db, _client, ids, _video, _ = mirror_env
    from app.services import photos_mirror_metadata as meta
    alice = db.query(Diver).filter_by(canonical_name="alice").one()
    solo = db.get(Dive, ids["solo"])
    # The workspace's other alice 101B G 3m dives are dated today, after this clip.
    assert meta.is_first_success(db, solo, alice.id) is True
    assert meta.first_successes(db, [solo], alice.id) == {solo.id}
    db.query(Dive).filter(Dive.diver_id == alice.id, Dive.id != solo.id, Dive.dive_code == "101B").update(
        {Dive.dive_datetime: datetime(2026, 1, 1)}, synchronize_session=False)
    db.commit()
    assert meta.is_first_success(db, solo, alice.id) is False
    assert meta.first_successes(db, [solo], alice.id) == set()
    others = db.query(Dive).filter(Dive.diver_id == alice.id, Dive.id != solo.id).all()
    assert meta.first_successes(db, others + [solo], alice.id) == {
        d.id for d in others + [solo] if meta.is_first_success(db, d, alice.id)}
    solo.performance = "M"
    solo.phase1_performance = solo.phase2_performance = None
    db.commit()
    built = meta.build(db, solo, keeper=alice.id, sync_partner_id=None)
    assert built["favorite"] is False and built["caption"] == "101B M 3m"
    solo.performance = "P"
    solo.official_dd = 1.6
    solo.notes = "  bien   gainé\n"
    db.commit()
    built = meta.build(db, solo, keeper=alice.id, sync_partner_id=None)
    assert built["favorite"] is True
    assert built["caption"] == "101B P 3m\nDD 1,6 · bien gainé"


def test_correction_in_app_becomes_one_metadata_update(mirror_env):
    db, client, ids, _video, _ = mirror_env
    job = client.post("/api/v1/media/photos-mirror/lease", json=AGENT).json()["job"]
    client.post(f"/api/v1/media/photos-mirror/{job['job_id']}/complete", json={
        **AGENT, "lease_token": job["lease_token"], "local_uuid": LOCAL_UUID, "sha256": "b" * 64,
        "size_bytes": 1, "metadata_sha256": job["metadata"]["sha256"]})
    assert client.post("/api/v1/media/photos-mirror/lease", json={**AGENT, "updates_only": True}).json()["job"] is None

    dive = db.get(Dive, ids["solo"])
    dive.dive_code = "103C"
    dive.updated_at = datetime.utcnow() + timedelta(seconds=5)
    db.commit()
    update = client.post("/api/v1/media/photos-mirror/lease", json={**AGENT, "updates_only": True}).json()["job"]
    assert update["kind"] == "update" and update["local_uuid"] == LOCAL_UUID
    assert update["metadata"]["title"] == "103C · Avant 1½ salto groupé · 3 m"
    assert update["metadata"]["sha256"] != job["metadata"]["sha256"]

    # A failed update waits before retrying and leaves the import alone.
    client.post(f"/api/v1/media/photos-mirror/{update['job_id']}/fail",
                json={**AGENT, "lease_token": update["lease_token"], "error": "applescript_denied", "defer": True})
    row = db.query(PhotosMirrorImport).filter_by(dive_id=ids["solo"]).one()
    db.refresh(row)
    assert row.status == "imported" and row.metadata_retry_at is not None
    assert client.post("/api/v1/media/photos-mirror/lease", json={**AGENT, "updates_only": True}).json()["job"] is None

    db.query(PhotosMirrorImport).filter_by(dive_id=ids["solo"]).update({PhotosMirrorImport.metadata_retry_at: None})
    db.commit()
    update = client.post("/api/v1/media/photos-mirror/lease", json={**AGENT, "updates_only": True}).json()["job"]
    done = client.post(f"/api/v1/media/photos-mirror/{update['job_id']}/metadata", json={
        **AGENT, "lease_token": update["lease_token"], "metadata_sha256": update["metadata"]["sha256"]})
    assert done.status_code == 200, done.text
    assert client.post("/api/v1/media/photos-mirror/lease", json={**AGENT, "updates_only": True}).json()["job"] is None


def test_text_not_applied_at_import_is_retried_as_an_update(mirror_env):
    _db, client, _ids, _video, _ = mirror_env
    job = client.post("/api/v1/media/photos-mirror/lease", json=AGENT).json()["job"]
    client.post(f"/api/v1/media/photos-mirror/{job['job_id']}/complete", json={
        **AGENT, "lease_token": job["lease_token"], "local_uuid": LOCAL_UUID, "sha256": "b" * 64,
        "size_bytes": 1, "metadata_sha256": None})
    update = client.post("/api/v1/media/photos-mirror/lease", json={**AGENT, "updates_only": True}).json()["job"]
    assert update["kind"] == "update" and update["metadata"]["sha256"] == job["metadata"]["sha256"]


def test_edit_during_update_is_not_hidden_by_the_acknowledgement(mirror_env):
    db, client, ids, _video, _ = mirror_env
    job = client.post("/api/v1/media/photos-mirror/lease", json=AGENT).json()["job"]
    # The dive is corrected while the worker imports the older text.
    db.query(Dive).filter_by(id=ids["solo"]).update({Dive.dive_code: "103C"})
    db.commit()
    client.post(f"/api/v1/media/photos-mirror/{job['job_id']}/complete", json={
        **AGENT, "lease_token": job["lease_token"], "local_uuid": LOCAL_UUID, "sha256": "b" * 64,
        "size_bytes": 1, "metadata_sha256": job["metadata"]["sha256"]})
    update = client.post("/api/v1/media/photos-mirror/lease", json={**AGENT, "updates_only": True}).json()["job"]
    assert update["kind"] == "update" and update["metadata"]["title"].startswith("103C")

    # Same race on a metadata update: a stale acknowledgement leaves the row pending.
    db.query(Dive).filter_by(id=ids["solo"]).update({Dive.dive_code: "105B"})
    db.commit()
    ack = client.post(f"/api/v1/media/photos-mirror/{update['job_id']}/metadata", json={
        **AGENT, "lease_token": update["lease_token"], "metadata_sha256": update["metadata"]["sha256"]})
    assert ack.status_code == 200, ack.text
    again = client.post("/api/v1/media/photos-mirror/lease", json={**AGENT, "updates_only": True}).json()["job"]
    assert again["kind"] == "update" and again["metadata"]["title"].startswith("105B")
    client.post(f"/api/v1/media/photos-mirror/{again['job_id']}/metadata", json={
        **AGENT, "lease_token": again["lease_token"], "metadata_sha256": again["metadata"]["sha256"]})
    assert client.post("/api/v1/media/photos-mirror/lease", json={**AGENT, "updates_only": True}).json()["job"] is None


def test_preview_pages_with_a_full_count(mirror_env, monkeypatch):
    _db, client, ids, _video, _ = mirror_env
    monkeypatch.setattr(photos_mirror, "PREVIEW_LIMIT", 1)
    first = client.post("/api/v1/media/photos-mirror/preview", json=AGENT).json()
    assert (first["total"], first["count"], first["truncated"], first["next_offset"]) == (2, 1, True, 1)
    second = client.post("/api/v1/media/photos-mirror/preview", json={**AGENT, "offset": 1}).json()
    assert [i["dive_id"] for i in first["items"] + second["items"]] == [ids["solo"], ids["partner"]]
    assert (second["truncated"], second["next_offset"]) == (False, None)


def _bob(db):
    return db.query(Diver).filter_by(canonical_name="bob").one()


def test_shared_target_gets_that_divers_public_clips_and_no_updates(mirror_env):
    db, client, ids, _video, _ = mirror_env
    bob_id = _bob(db).id
    target = {**AGENT, "target": f"shared:{bob_id}"}
    db.query(Dive).filter_by(id=ids["bob"]).update({Dive.visibility: "private"})
    db.commit()
    preview = client.post("/api/v1/media/photos-mirror/preview", json=target).json()
    # bob's own solo is private: a shared album never shows it.
    assert preview["target"] == f"shared:{bob_id}" and preview["keeper_diver_id"] == bob_id
    assert [i["dive_id"] for i in preview["items"]] == [ids["partner"]]
    # Seen from bob, the synchro names alice and his first success is a favorite.
    assert preview["items"][0]["caption"] == "101B G/M 3m SYNC\nEnvol G · Entrée M · Synchro avec alice"

    job = client.post("/api/v1/media/photos-mirror/lease", json=target).json()["job"]
    assert job["target"] == f"shared:{bob_id}" and job["dive_id"] == ids["partner"]
    receipt = {**AGENT, "lease_token": job["lease_token"], "local_uuid": None, "sha256": "b" * 64,
               "size_bytes": 1234, "metadata_sha256": job["metadata"]["sha256"]}
    done = client.post(f"/api/v1/media/photos-mirror/{job['job_id']}/complete", json=receipt)
    assert done.status_code == 200, done.text
    assert client.post("/api/v1/media/photos-mirror/lease", json=target).json()["job"] is None

    # The same synchro is still copied into the primary diver's library, as its own row.
    library = client.post("/api/v1/media/photos-mirror/lease", json=AGENT).json()["job"]
    assert library["target"] == "library" and library["dive_id"] == ids["solo"]
    rows = db.query(PhotosMirrorImport).filter_by(dive_id=ids["partner"]).all()
    assert sorted(r.target for r in rows) == ["library", f"shared:{bob_id}"]

    # A correction never becomes an update job for a shared album post.
    db.query(Dive).filter_by(id=ids["partner"]).update({Dive.updated_at: datetime.utcnow() + timedelta(hours=1)})
    db.commit()
    assert client.post("/api/v1/media/photos-mirror/lease",
                       json={**target, "updates_only": True}).json()["job"] is None


def test_library_import_still_requires_its_photos_uuid(mirror_env):
    _db, client, _ids, _video, _ = mirror_env
    job = client.post("/api/v1/media/photos-mirror/lease", json=AGENT).json()["job"]
    refused = client.post(f"/api/v1/media/photos-mirror/{job['job_id']}/complete", json={
        **AGENT, "lease_token": job["lease_token"], "sha256": "b" * 64, "size_bytes": 1})
    assert refused.status_code == 422


@pytest.mark.parametrize("target,status", [("shared:999999", 409), ("shared:0", 422), ("album", 422)])
def test_unknown_or_malformed_targets_are_refused(mirror_env, target, status):
    _db, client, _ids, _video, _ = mirror_env
    assert client.post("/api/v1/media/photos-mirror/lease", json={**AGENT, "target": target}).status_code == status
