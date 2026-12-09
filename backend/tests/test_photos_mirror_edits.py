from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.models.dive import Dive
from app.models.photos_mirror import PhotosMirrorImport
from app.services.photos_mirror_edits import parse_caption
from tests.test_member_dive_visibility import workspace  # noqa: F401
from tests.test_photos_mirror import AGENT, LOCAL_UUID, mirror_env  # noqa: F401

EDITS = "/api/v1/media/photos-mirror/caption-edits"
SOLO_CAPTION = "101B G/M 3m\nEnvol G · Entrée M"


def _import(db, client, dive_id, local_uuid=LOCAL_UUID):
    db.query(Dive).filter(Dive.id == dive_id).update({Dive.platform_type: "springboard"})
    db.commit()
    job = client.post("/api/v1/media/photos-mirror/lease", json={**AGENT, "dive_ids": [dive_id]}).json()["job"]
    assert job["dive_id"] == dive_id
    done = client.post(f"/api/v1/media/photos-mirror/{job['job_id']}/complete", json={
        **AGENT, "lease_token": job["lease_token"], "local_uuid": local_uuid, "sha256": "b" * 64,
        "size_bytes": 1, "metadata_sha256": job["metadata"]["sha256"]})
    assert done.status_code == 200, done.text
    return job


def _edit(client, caption, previous=SOLO_CAPTION, edited_at=None, local_uuid=LOCAL_UUID):
    edited_at = edited_at or datetime.now(timezone.utc).isoformat()
    response = client.post(EDITS, json={**AGENT, "edits": [
        {"local_uuid": local_uuid, "caption": caption, "previous": previous, "edited_at": edited_at}]})
    assert response.status_code == 200, response.text
    return response.json()["results"][0]["outcome"]


def _next_update(client):
    return client.post("/api/v1/media/photos-mirror/lease", json={**AGENT, "updates_only": True}).json()["job"]


@pytest.mark.parametrize("caption, expected", [
    ("101B G/M 3m\nEnvol G · Entrée M · DD 1,6 · Synchro avec bob · bonne impulsion",
     {"dive_code": "101B", "height": "3m", "rating": ("G", "M"), "notes": "bonne impulsion"}),
    ("5231D P 10m SYNC", {"dive_code": "5231D", "height": "10m", "rating": ("P",), "notes": None}),
    ("101B G 3m\r\nEnvol G\rpremière ligne\ndeuxième · ligne",
     {"dive_code": "101B", "height": "3m", "rating": ("G",), "notes": "première ligne · deuxième · ligne"}),
])
def test_parse_caption(caption, expected):
    assert parse_caption(caption) == expected


@pytest.mark.parametrize("caption", ["", "super plongeon", "101B G", "101B 3m", "999Z G 3m"])
def test_parse_caption_refuses_what_is_not_a_rated_dive(caption):
    assert parse_caption(caption) is None


def test_iphone_edit_changes_rating_and_notes_then_copy_is_rewritten(mirror_env):
    db, client, ids, _video, _ = mirror_env
    first = _import(db, client, ids["solo"])
    assert _edit(client, "101B P/G 3m\nEnvol G · Entrée M · très propre") == "applied"
    dive = db.get(Dive, ids["solo"])
    db.refresh(dive)
    assert (dive.phase1_performance, dive.phase2_performance, dive.notes) == ("P", "G", "très propre")
    assert dive.dive_code == "101B" and dive.height == "3m"

    update = _next_update(client)
    assert update["metadata"]["caption"] == "101B P/G 3m\nEnvol P · Entrée G · très propre"
    assert update["metadata"]["sha256"] != first["metadata"]["sha256"]


def test_only_fields_changed_on_the_iphone_reach_the_app(mirror_env):
    db, client, ids, _video, _ = mirror_env
    _import(db, client, ids["solo"])
    # An app correction already written to Photos: previous is that newer caption.
    db.query(Dive).filter_by(id=ids["solo"]).update({Dive.notes: "dans l'app"})
    db.commit()
    update = _next_update(client)
    client.post(f"/api/v1/media/photos-mirror/{update['job_id']}/metadata", json={
        **AGENT, "lease_token": update["lease_token"], "metadata_sha256": update["metadata"]["sha256"]})
    previous = update["metadata"]["caption"]
    assert _edit(client, "105B G/M 3m\nEnvol G · Entrée M · dans l'app", previous=previous) == "applied"
    dive = db.get(Dive, ids["solo"])
    db.refresh(dive)
    assert (dive.dive_code, dive.notes, dive.phase1_performance) == ("105B", "dans l'app", "G")


def test_unchanged_generated_only_and_invalid_edits(mirror_env):
    db, client, ids, _video, _ = mirror_env
    _import(db, client, ids["solo"])
    assert _edit(client, SOLO_CAPTION.replace("\n", "\r")) == "unchanged"
    assert _next_update(client) is None

    # Touching only the generated phases line changes nothing in the app; Photos is rewritten.
    assert _edit(client, "101B G/M 3m\nEnvol P · Entrée P · DD 9,9") == "restored"
    update = _next_update(client)
    assert update["metadata"]["caption"] == SOLO_CAPTION
    client.post(f"/api/v1/media/photos-mirror/{update['job_id']}/metadata", json={
        **AGENT, "lease_token": update["lease_token"], "metadata_sha256": update["metadata"]["sha256"]})

    assert _edit(client, "trop bien ce plongeon") == "invalid"
    assert db.get(Dive, ids["solo"]).dive_code == "101B"
    assert _next_update(client)["metadata"]["caption"] == SOLO_CAPTION


def test_app_change_newer_than_the_iphone_edit_wins(mirror_env):
    db, client, ids, _video, _ = mirror_env
    _import(db, client, ids["solo"])
    edited_at = datetime.now(timezone.utc) - timedelta(minutes=5)
    db.query(Dive).filter_by(id=ids["solo"]).update({Dive.dive_code: "103C", Dive.updated_at: datetime.utcnow()})
    db.commit()
    assert _edit(client, "101B P/P 3m\nEnvol G · Entrée M", edited_at=edited_at.isoformat()) == "app_newer"
    dive = db.get(Dive, ids["solo"])
    db.refresh(dive)
    assert (dive.dive_code, dive.phase1_performance) == ("103C", "G")
    assert _next_update(client)["metadata"]["title"].startswith("103C")


def test_iphone_edit_newer_than_an_app_change_wins(mirror_env):
    db, client, ids, _video, _ = mirror_env
    _import(db, client, ids["solo"])
    db.query(Dive).filter_by(id=ids["solo"]).update({Dive.notes: "app", Dive.updated_at: datetime.utcnow()
                                                     - timedelta(minutes=10)})
    db.commit()
    assert _edit(client, "101B G/G 3m\nEnvol G · Entrée M") == "applied"
    dive = db.get(Dive, ids["solo"])
    db.refresh(dive)
    # Only the rating was edited on the iPhone; the app's note stays.
    assert (dive.phase2_performance, dive.notes) == ("G", "app")


def test_synchro_copy_edits_the_partners_dive_when_the_app_allows_it(mirror_env, monkeypatch):
    from app.services import session_clip_triage

    db, client, ids, _video, _ = mirror_env
    _import(db, client, ids["partner"])
    previous = "101B G/M 3m SYNC\nEnvol G · Entrée M · Synchro avec bob"
    # The video owner may not correct another diver's dive: the copy is rewritten instead.
    assert _edit(client, previous + " · bien synchro", previous=previous) == "refused"
    update = _next_update(client)
    client.post(f"/api/v1/media/photos-mirror/{update['job_id']}/metadata", json={
        **AGENT, "lease_token": update["lease_token"], "metadata_sha256": update["metadata"]["sha256"]})

    from app.models.dive_sync_pair import DiveSyncPair

    # A published synchro carries one letter per diver on its pair.
    db.add(DiveSyncPair(dive_id=ids["partner"], source="reviewed", complete=True, caption_sha256="c" * 64,
                        latest_caption_sha256="c" * 64,
                        evidence={"rating_mode": "per_diver", "first_diver_performance": "G",
                                  "second_diver_performance": "M"}))
    db.commit()
    monkeypatch.setattr(session_clip_triage, "can_manage_dive", lambda *_a, **_k: True)
    assert _edit(client, previous + " · bien synchro", previous=previous) == "applied"
    dive = db.get(Dive, ids["partner"])
    db.refresh(dive)
    assert dive.notes == "bien synchro"


def test_copy_without_confirmed_text_or_unknown_uuid(mirror_env):
    db, client, ids, _video, _ = mirror_env
    _import(db, client, ids["solo"])
    db.query(PhotosMirrorImport).update({PhotosMirrorImport.metadata_sha256: None})
    db.query(Dive).filter_by(id=ids["solo"]).update({Dive.updated_at: datetime.utcnow()})
    db.commit()
    # The app's text never reached Photos: an iPhone edit is still decided, most recent wins.
    old = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
    assert _edit(client, "101B P 3m", previous=None, edited_at=old) == "app_newer"
    assert _edit(client, "101B P 3m", previous=None) == "applied"
    dive = db.get(Dive, ids["solo"])
    db.refresh(dive)
    assert dive.performance == "P"
    assert _edit(client, "101B P 3m", local_uuid="00000000-0000-0000-0000-000000000000") == "unknown"


def test_edit_the_app_refuses_is_rewritten(mirror_env, monkeypatch):
    from fastapi import HTTPException

    from app.services import session_clip_triage

    def refuse(*_args, **_kwargs):
        raise HTTPException(422, "Complete the code, apparatus, height and rating")

    db, client, ids, _video, _ = mirror_env
    _import(db, client, ids["solo"])
    monkeypatch.setattr(session_clip_triage, "update_candidate", refuse)
    assert _edit(client, "101B G/M 7.5m\nEnvol G · Entrée M") == "refused"
    assert db.get(Dive, ids["solo"]).height == "3m"
    assert _next_update(client)["metadata"]["caption"] == SOLO_CAPTION
