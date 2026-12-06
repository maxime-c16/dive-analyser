from datetime import datetime
from uuid import uuid4

from pydantic import SecretStr

from app.config import get_settings
from app.models.browser_upload import BrowserUploadJob
from app.models.dive import Dive
from app.models.diver import DiverAlias
from app.models.matchmaking import ReviewExclusion
from app.models.media import MediaCacheEntry, MediaJob
from app.models.security_audit_log import SecurityAuditEvent
from app.models.session_clip_triage import SessionClipCandidate, SessionDetectionJob
from app.models.session_video import SessionVideo
from app.models.user_auth import AppUser
from app.services.media_keys import build_media_key
from tests.test_member_dive_visibility import workspace  # noqa: F401


ROOT = "/api/v1/admin/support"


def test_support_lookup_diagnoses_privacy_and_applies_exact_share(workspace):
    db, login, dives, users, _ = workspace
    alice, bob, operator = (users[name].id for name in ("alice", "bob", "viewer"))
    dive = db.get(Dive, dives["alice-private"])
    dive_id, diver_id = dive.id, dive.diver_id
    db.get(AppUser, operator).is_admin = True
    db.add_all([DiverAlias(diver_id=diver_id, alias=alias, canonical_alias=alias.lower())
                for alias in ("Coach Ali", "Coaches Ali")])
    db.commit()

    check = f"{ROOT}/accounts/{bob}/dives/{dive_id}"
    assert login("bob").get(check).status_code == 403
    client = login("viewer")
    matches = client.get(f"{ROOT}/accounts", params={"q": "coa", "limit": 1}).json()
    assert [row["user_id"] for row in matches["items"]] == [alice]
    assert matches["next_before"] is None
    profiles = client.get(f"{ROOT}/accounts/{alice}/profiles").json()
    assert [row["diver_id"] for row in profiles["items"]] == [diver_id]
    assert client.get(f"{ROOT}/dives", params={"diver_id": diver_id, "code": "101b"}).json()["items"]

    initial = client.get(check)
    assert initial.headers["Cache-Control"] == "private, no-store"
    assert initial.json()["reason"] == "dive_private"
    assert initial.json()["media"]["playback_ready"] is True
    assert initial.json()["can_play"] is False
    assert "playback_url" not in initial.text

    body = {"action": "share_with_club"}
    planned = client.post(check + "/repair", json=body).json()
    assert planned["outcome"] == "ready"
    assert db.get(Dive, dive_id).visibility == "private"
    db.get(AppUser, alice).library_sharing_enabled = False
    db.commit()
    assert client.post(check + "/repair", json={**body, "revision": planned["revision"]}).status_code == 409
    assert client.post(check + "/repair", json=body).json()["reason"] == "owner_sharing_disabled"

    db.get(AppUser, alice).library_sharing_enabled = True
    dive = db.get(Dive, dive_id)
    dive.batch_id = str(uuid4())
    dive.deposited_by_user_id = operator
    db.commit()
    assert client.get(check).json()["reason"] == "awaiting_owner_acceptance"
    assert client.post(check + "/repair", json=body).json()["outcome"] == "blocked"
    db.get(Dive, dive_id).accepted_at = datetime.utcnow()
    db.commit()
    planned = client.post(check + "/repair", json=body).json()
    request = {**body, "revision": planned["revision"]}
    result = client.post(check + "/repair", json=request)
    assert result.status_code == 200, result.text
    assert result.json()["verification"]["can_play"] is True
    assert db.get(Dive, dive_id).club_members_only
    assert db.get(ReviewExclusion, dive_id).excluded
    assert client.post(check + "/repair", json=request).json()["outcome"] == "already_applied"
    assert db.query(SecurityAuditEvent).filter_by(event_type="support_repair").count() == 1

    assert login("bob").get(f"/api/v1/dives/{dive_id}").status_code == 200
    db.get(AppUser, alice).library_sharing_enabled = False
    db.commit()
    assert login("viewer").get(check).json()["reason"] == "owner_sharing_disabled"


def test_preview_retry_uses_the_real_media_queue_and_sanitizes_errors(workspace, tmp_path):
    db, login, dives, users, _ = workspace
    bob, operator = users["bob"].id, users["viewer"].id
    db.get(AppUser, operator).is_admin = True
    dive = db.get(Dive, dives["alice-public"])
    dive_id, asset = dive.id, dive.photos_asset_id
    key = build_media_key(dive.video_uuid, "proxy_720p")
    db.query(MediaCacheEntry).filter_by(photos_asset_id=asset).delete()
    db.add(MediaJob(photos_asset_id=asset, media_key=key, rendition="proxy_720p",
                    status="failed", last_error="photos_access_denied /private/path"))
    db.commit()

    client = login("viewer")
    path = f"{ROOT}/accounts/{bob}/dives/{dive_id}"
    status = client.get(path).json()
    assert status["in_unfiltered_library"] and not status["can_play"]
    assert status["next_action"] == "review_preview_retry"
    assert status["media"]["job"]["error_code"] == "photos_access_denied"
    assert "/private/path" not in str(status)
    body = {"action": "retry_preview"}
    plan = client.post(path + "/repair", json=body).json()
    assert plan["outcome"] == "ready"
    body["revision"] = plan["revision"]
    response = client.post(path + "/repair", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["verification"]["media"]["status"] == "queued"
    assert response.json()["verification"]["next_action"] == "follow_media_job"
    assert client.post(path + "/repair", json=body).json()["outcome"] == "already_applied"
    assert db.query(MediaJob).filter_by(photos_asset_id=asset, status="queued").count() == 1

    filename = tmp_path / "preview.mp4"
    db.add(MediaCacheEntry(photos_asset_id=asset, media_key=key, rendition="proxy_720p",
                           storage_path=str(filename), size_bytes=100, status="ready"))
    db.query(MediaJob).filter_by(photos_asset_id=asset, status="queued").update({"status": "ready", "progress": 100})
    db.commit()
    assert client.get(path).json()["media"]["status"] == "local_cache_missing"
    assert client.post(path + "/repair", json={"action": "retry_preview"}).json()["reason"] == "cache_entry_needs_recovery"
    filename.write_bytes(b"preview bytes")
    assert client.get(path).json()["can_play"]
    history = client.get(f"{ROOT}/dives/{dive_id}/media-jobs", params={"limit": 1}).json()
    assert history["items"][0]["status"] == "ready"
    assert history["next_before"] is not None


def test_import_history_is_paged_and_bearer_rights_are_separate(workspace, monkeypatch):
    db, login, dives, users, _ = workspace
    alice, bob, operator = (users[name].id for name in ("alice", "bob", "viewer"))
    db.get(AppUser, operator).is_admin = True
    def upload(user, status):
        return BrowserUploadJob(user_id=user, upload_id=str(uuid4()), payload={},
            filename="private.mp4", storage_path="/secret/path", status=status,
            last_error="Upload interrupted; please retry" if status == "failed" else None)
    rows = [upload(alice, "failed"), upload(alice, "ready"), upload(bob, "queued")]
    db.add_all(rows)
    db.commit()
    first_id, second_id, other_id = (row.id for row in rows)
    settings = get_settings()
    read, repair = (uuid4().hex for _ in range(2))
    monkeypatch.setattr(settings, "support_read_api_token", SecretStr(read))
    monkeypatch.setattr(settings, "support_repair_api_token", SecretStr(repair))
    monkeypatch.setattr(settings, "support_api_actor_id", operator)
    headers = {"Authorization": f"Bearer {read}"}
    client = login("viewer")
    client.cookies.clear()
    url = f"{ROOT}/accounts/{alice}/imports"
    assert client.get(url).status_code == 401
    first = client.get(url, params={"limit": 1}, headers=headers).json()
    assert first["items"][0]["id"] == second_id
    second = client.get(url, params={"before": first["next_before"], "limit": 1}, headers=headers).json()
    assert second["next_before"] is None
    assert second["items"][0]["id"] == first_id
    assert second["items"][0]["error_code"] == "upload_interrupted"
    assert second["items"][0]["next_action"] == "upload_again"
    failed_only = client.get(url, params={"status": "failed"}, headers=headers).json()["items"]
    assert [row["id"] for row in failed_only] == [first_id]
    assert "/secret/path" not in str(second)
    assert client.get(f"{url}/{other_id}", headers=headers).status_code == 404
    assert client.get("/api/v1/admin/users", headers=headers).status_code == 401
    operation = f"{ROOT}/accounts/{bob}/dives/{dives['alice-private']}/repair"
    assert client.post(operation, headers=headers, json={"action": "share_with_club"}).status_code == 401
    assert client.post(operation, headers={"Authorization": f"Bearer {repair}"},
                       json={"action": "share_with_club"}).json()["outcome"] == "ready"


def test_recording_ingest_scan_and_cut_follow_their_existing_queues(workspace, monkeypatch):
    db, login, _, users, session_id = workspace
    owner, operator = users["alice"].id, users["viewer"].id
    db.get(AppUser, operator).is_admin = True
    settings = get_settings()
    monkeypatch.setattr(settings, "shared_sessions_enabled", True)
    monkeypatch.setattr(settings, "session_detection_enabled", True)
    recording = SessionVideo(session_id=session_id, owner_user_id=owner, bucket="private-bucket",
                            object_key="private/key", status="failed", attempts=5)
    db.add(recording)
    db.commit()
    video_id = recording.id
    path = f"{ROOT}/recordings/{video_id}"
    client = login("viewer")
    detail = client.get(path).json()
    assert detail["next_action"] == "retry_ingest"
    assert "private/key" not in str(detail)
    plan = client.post(path + "/retry-ingest", json={}).json()
    result = client.post(path + "/retry-ingest", json={"revision": plan["revision"]})
    assert result.json()["verification"]["status"] == "pending"
    assert db.get(SessionVideo, video_id).attempts == 0

    row = db.get(SessionVideo, video_id)
    row.status, row.etag, row.size_bytes, row.duration_seconds = "ready", "ABC", 100, 30
    db.add(SessionDetectionJob(session_video_id=video_id, source_etag="ABC", status="failed", attempts=3))
    candidate = SessionClipCandidate(session_video_id=video_id, start_s=0, end_s=5,
                                     triage_status="kept", extraction_status="failed")
    db.add(candidate)
    db.commit()
    candidate_id = candidate.id
    assert client.get(path).json()["detection"]["status"] == "failed"
    listed = client.get(f"{ROOT}/recordings", params={"session_id": session_id, "status": "ready"}).json()["items"]
    assert [item["detection"]["status"] for item in listed] == ["failed"]
    plan = client.post(path + "/retry-detection", json={}).json()
    assert client.post(path + "/retry-detection", json={"revision": plan["revision"]}).json()["verification"]["status"] == "queued"
    assert client.get(path + "/clips").json()["items"][0]["status"] == "failed"
    retry = path + f"/clips/{candidate_id}/retry-extraction"
    plan = client.post(retry, json={}).json()
    response = client.post(retry, json={"revision": plan["revision"]})
    assert response.status_code == 200, response.text
    assert response.json()["verification"]["status"] == "queued"
    assert client.post(retry, json={"revision": plan["revision"]}).json()["outcome"] == "already_applied"
    assert client.get(path + f"/clips/{candidate_id}").json()["status"] == "queued"
