from tests.upload_helpers import publish_upload
"""Deposit batches: pending acceptance, depositor access, claim links, email."""
import sys
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import get_settings
from app.database import Base, get_db
from app.main import app
from app.models.deposit_batch import BatchEmailOutbox, ClaimToken, EvaluatorNote
from app.models.dive import Dive
from app.models.diver import Diver
from app.models.session import Session as TrainingSession
from app.models.user_auth import AppUser, UserDiverAccess
from app.services import claim_tokens, email_service
from app.services.sessions import create_session

MACHINE_KEY = "test-api-key-1234567890abcdef"


def _video(uuid_suffix, person, code="403B", height="3m", perf="G", caption="403B G 3m belle hauteur"):
    return {
        "dive_code": code,
        "height": height,
        "performance": perf,
        "video_uuid": f"deposit-batch-{uuid_suffix}-1234567890abcdef",
        "date": "2026-10-06T12:00:00",
        "is_sync": False,
        "is_smack": False,
        "person_name": person,
        "raw_caption": caption,
    }


@pytest.fixture()
def workspace(tmp_path):
    settings = get_settings()
    prev_auth = settings.user_auth_enabled
    prev_depositor = settings.ingest_depositor_email
    prev_delay = settings.batch_email_delay_minutes
    prev_cache = settings.media_cache_root
    settings.media_cache_root = str(tmp_path)
    settings.user_auth_enabled = True
    settings.ingest_depositor_email = "maxime@example.test"
    settings.batch_email_delay_minutes = 45
    prev_secure = settings.auth_cookie_secure
    settings.auth_cookie_secure = False
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    training = TrainingSession(date=datetime.now().date(), notes="operator notes")
    db.add(training)
    db.flush()
    users, tokens, divers = {}, {}, {}
    for name, admin in (("maxime", True), ("alice", False), ("bob", False)):
        user = AppUser(email=f"{name}@example.test", display_name=name, role="owner" if admin else "friend", is_admin=admin)
        db.add(user)
        db.flush()
        users[name] = user
        diver = Diver(display_name=name, canonical_name=name)
        db.add(diver)
        db.flush()
        divers[name] = diver
        db.add(UserDiverAccess(user_id=user.id, diver_id=diver.id, access_kind="OWNER"))
    db.commit()
    for name in users:
        tokens[name] = create_session(db, user_id=users[name].id, ttl_seconds=3600, revoke_existing=False)[0]
    db.expunge_all()

    def override():
        try:
            yield db
        finally:
            db.rollback()
            db.expunge_all()

    app.dependency_overrides[get_db] = override
    member = TestClient(app)
    machine = TestClient(app, headers={"X-API-Key": MACHINE_KEY})

    def as_user(name):
        member.cookies.clear()
        member.cookies.set(settings.auth_cookie_name, tokens[name])
        return member

    yield db, as_user, machine, users, divers
    member.close()
    machine.close()
    app.dependency_overrides.clear()
    db.close()
    engine.dispose()
    settings.user_auth_enabled = prev_auth
    settings.ingest_depositor_email = prev_depositor
    settings.batch_email_delay_minutes = prev_delay
    settings.auth_cookie_secure = prev_secure
    settings.media_cache_root = prev_cache


def _sync_batch(machine, videos):
    response = machine.post("/api/v1/videos/batch", json={"videos": videos})
    assert response.status_code == 200, response.text
    data = response.json()
    assert data["failed"] == 0, data
    return data


def test_third_party_deposit_pends_public_with_note_and_outbox(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [
        _video("alice1", "alice"),
        _video("alice2", "alice", code="201C"),
        _video("mine1", "maxime"),
    ])
    alice_dives = db.query(Dive).filter(Dive.diver_id == divers["alice"].id).order_by(Dive.id).all()
    assert len(alice_dives) == 2
    for dive in alice_dives:
        # Pending is about attribution, not privacy: the club sees it.
        assert dive.visibility == "public"
        assert dive.accepted_at is None
        assert dive.batch_id is not None
        assert dive.deposited_by_user_id == users["maxime"].id
    mine = db.query(Dive).filter(Dive.diver_id == divers["maxime"].id).one()
    assert mine.accepted_at is not None
    assert mine.deposited_by_user_id == users["maxime"].id
    # Maintainer caption stored as a note-only evaluation.
    note = db.query(EvaluatorNote).filter_by(dive_id=alice_dives[0].id).one()
    assert note.author_user_id == users["maxime"].id
    assert "belle hauteur" in (note.comment or "")
    assert note.score_half_steps is None
    # One email queued for alice, none for the depositor's own clips.
    rows = db.query(BatchEmailOutbox).all()
    assert len(rows) == 1
    assert rows[0].user_id == users["alice"].id
    assert rows[0].diver_id == divers["alice"].id
    # Machine ingest waits for an admin to confirm before any friend is emailed.
    assert rows[0].status == "held"


def test_pending_deposit_is_visible_to_members_but_only_the_owner_reviews_it(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("alice1", "alice")])
    dive_id = db.query(Dive.id).filter(Dive.diver_id == divers["alice"].id).limit(1).scalar()
    assert login("maxime").get(f"/api/v1/dives/{dive_id}").status_code == 200
    assert login("bob").get(f"/api/v1/dives/{dive_id}").status_code == 200
    assert login("bob").get("/api/v1/deposits/pending").json() == {"batches": []}
    pending = login("alice").get("/api/v1/deposits/pending").json()["batches"]
    assert len(pending) == 1 and pending[0]["pending"] == 1


def test_owner_reviews_accepts_and_edits(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("alice1", "alice"), _video("alice2", "alice", code="201C")])
    batch_id = db.query(Dive.batch_id).filter(Dive.diver_id == divers["alice"].id).limit(1).scalar()
    detail = login("alice").get(f"/api/v1/deposits/batches/{batch_id}")
    assert detail.status_code == 200, detail.text
    assert len(detail.json()["dives"]) == 2
    assert detail.json()["dives"][0]["evaluator_note"] is not None
    first_id = detail.json()["dives"][0]["id"]
    # Depositor and admin cannot accept for the owner.
    assert login("maxime").post(f"/api/v1/deposits/batches/{batch_id}/accept", json={}).status_code == 403
    # Owner edits then accepts one clip, then the rest.
    edit = login("alice").patch(f"/api/v1/deposits/dives/{first_id}", json={"dive_code": "403C", "notes": "mes notes"})
    assert edit.status_code == 200, edit.text
    assert edit.json()["dive_code"] == "403C"
    one = login("alice").post(f"/api/v1/deposits/batches/{batch_id}/accept", json={"dive_ids": [first_id]})
    assert one.status_code == 200 and one.json()["accepted"] == [first_id]
    rest = login("alice").post(f"/api/v1/deposits/batches/{batch_id}/accept", json={})
    assert rest.status_code == 200 and len(rest.json()["accepted"]) == 1
    assert login("alice").get("/api/v1/deposits/pending").json() == {"batches": []}
    # Accepted clips are plain library rows again.
    assert db.query(Dive).filter(Dive.batch_id == batch_id, Dive.accepted_at.is_(None)).count() == 0


def test_outsider_cannot_review_or_edit(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("alice1", "alice")])
    batch_id = db.query(Dive.batch_id).filter(Dive.diver_id == divers["alice"].id).limit(1).scalar()
    dive_id = db.query(Dive.id).filter(Dive.diver_id == divers["alice"].id).limit(1).scalar()
    assert login("bob").get(f"/api/v1/deposits/batches/{batch_id}").status_code == 404
    assert login("bob").post(f"/api/v1/deposits/batches/{batch_id}/accept", json={}).status_code == 404
    assert login("bob").patch(f"/api/v1/deposits/dives/{dive_id}", json={"notes": "hijack"}).status_code == 404


def test_claim_link_signs_in_once(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("alice1", "alice")])
    batch_id = db.query(Dive.batch_id).filter(Dive.diver_id == divers["alice"].id).limit(1).scalar()
    raw = claim_tokens.mint_claim_token(
        db, user_id=users["alice"].id, batch_id=batch_id,
        created_by_user_id=users["maxime"].id, ttl_seconds=3600)
    anon = TestClient(app)
    peek = anon.post("/api/v1/deposits/claim/peek", json={"token": raw})
    assert peek.status_code == 200 and peek.json()["batch_id"] == batch_id
    redeem = anon.post("/api/v1/deposits/claim/redeem", json={"token": raw})
    assert redeem.status_code == 200, redeem.text
    assert redeem.json()["batch_id"] == batch_id
    # The redeemed session works like a normal login.
    assert anon.get("/api/v1/deposits/pending").status_code == 200
    # It signs in once: for any other browser, a used link reads like an unknown one.
    other = TestClient(app)
    assert other.post("/api/v1/deposits/claim/redeem", json={"token": raw}).status_code == 404
    other.close()
    assert anon.post("/api/v1/deposits/claim/redeem", json={"token": "nope-nope-nope-nope"}).status_code == 404
    anon.close()


def test_claim_token_expiry(workspace):
    db, login, machine, users, divers = workspace
    raw = claim_tokens.mint_claim_token(
        db, user_id=users["alice"].id, batch_id="batch-gone",
        created_by_user_id=None, ttl_seconds=3600)
    row = db.query(ClaimToken).filter_by(user_id=users["alice"].id).one()
    row.expires_at = datetime.utcnow() - timedelta(seconds=1)
    db.commit()
    anon = TestClient(app)
    assert anon.post("/api/v1/deposits/claim/peek", json={"token": raw}).status_code == 404
    assert anon.post("/api/v1/deposits/claim/redeem", json={"token": raw}).status_code == 404
    anon.close()


def test_claim_disabled_without_auth(workspace):
    from app.config import get_settings as _settings

    db, login, machine, users, divers = workspace
    raw = claim_tokens.mint_claim_token(
        db, user_id=users["alice"].id, batch_id="batch-x",
        created_by_user_id=None, ttl_seconds=3600)
    settings = _settings()
    previous = settings.user_auth_enabled
    settings.user_auth_enabled = False
    try:
        anon = TestClient(app)
        assert anon.post("/api/v1/deposits/claim/peek", json={"token": raw}).status_code == 404
        assert anon.post("/api/v1/deposits/claim/redeem", json={"token": raw}).status_code == 404
        anon.close()
    finally:
        settings.user_auth_enabled = previous
    # Token unconsumed: still redeemable with auth back on.
    anon = TestClient(app)
    assert anon.post("/api/v1/deposits/claim/peek", json={"token": raw}).status_code == 200
    anon.close()


def test_depositor_rights_end_on_acceptance_and_a_private_choice_sticks(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("alice1", "alice")])
    dive = db.query(Dive).filter(Dive.diver_id == divers["alice"].id).one()
    dive_id, video_uuid, batch_id = dive.id, dive.video_uuid, dive.batch_id
    # Visibility is not a pending-edit field: the owner uses the regular route.
    edited = login("alice").patch(f"/api/v1/deposits/dives/{dive_id}", json={"visibility": "private"})
    assert edited.status_code == 422, edited.text
    assert db.get(Dive, dive_id).visibility == "public"
    made_private = login("alice").put(f"/api/v1/dives/{dive_id}", json={"visibility": "private"})
    assert made_private.status_code == 200, made_private.text
    # Depositor watches their pending deposit, then loses it on acceptance.
    from app.services.user_access import can_user_access_video

    assert can_user_access_video(db, users["maxime"], video_uuid).allowed is True
    login("alice").post(
        f"/api/v1/deposits/batches/{batch_id}/accept", json={})
    assert login("maxime").get(f"/api/v1/dives/{dive_id}").status_code == 404
    assert can_user_access_video(db, users["maxime"], video_uuid).allowed is False


def test_one_email_per_diver_when_owner_has_two_divers(workspace):
    from app.models.deposit_batch import BatchEmailOutbox
    from app.services import deposit_batches

    db, login, machine, users, divers = workspace
    second = Diver(display_name="Alice B", canonical_name="alice b")
    db.add(second)
    db.flush()
    db.add(UserDiverAccess(user_id=users["alice"].id, diver_id=second.id, access_kind="OWNER"))
    db.commit()
    alice_id, second_id, alice_user_id = divers["alice"].id, second.id, users["alice"].id
    _sync_batch(machine, [_video("alice1", "alice"), _video("aliceb1", "Alice B")])
    rows = db.query(BatchEmailOutbox).order_by(BatchEmailOutbox.diver_id).all()
    assert {(r.diver_id, r.user_id) for r in rows} == {
        (alice_id, alice_user_id),
        (second_id, alice_user_id),
    }


def test_agent_day_batch_id_fits_varchar36():
    from app.services import deposit_batches

    batch_id = deposit_batches.agent_day_batch_id("x" * 100, datetime.now().date())
    assert len(batch_id) <= 36
    assert deposit_batches.agent_day_batch_id("mac-1", datetime.now().date()) == \
        deposit_batches.agent_day_batch_id("mac-1", datetime.now())


def test_preconsumed_token_redeem_misses(workspace):
    db, login, machine, users, divers = workspace
    raw = claim_tokens.mint_claim_token(
        db, user_id=users["alice"].id, batch_id="batch-taken",
        created_by_user_id=None, ttl_seconds=3600)
    row = db.query(ClaimToken).filter_by(user_id=users["alice"].id).one()
    row.used_at = datetime.utcnow()
    db.commit()
    assert claim_tokens.redeem_claim_token(db, raw) is None


def test_migration_backfill_never_accepts_live_batches():
    import pathlib

    sql = pathlib.Path(__file__).parent.parent.joinpath("migrations", "add_deposit_batches.sql").read_text()
    assert "WHERE accepted_at IS NULL AND batch_id IS NULL" in sql


def test_email_pref_and_render_without_smtp(workspace):
    db, login, machine, users, divers = workspace
    assert not email_service.is_email_configured()
    assert email_service.email_enabled(db, users["alice"].id) is True
    assert login("alice").get("/api/v1/deposits/email-pref").json() == {"enabled": True}
    put = login("alice").put("/api/v1/deposits/email-pref", json={"enabled": False})
    assert put.status_code == 200 and put.json() == {"enabled": False}
    assert email_service.email_enabled(db, users["alice"].id) is False
    msg = email_service.render_batch_email(
        recipient_name="Alice", diver_name="Alice", depositor_name="Maxime",
        dives=[{"dive_code": "403B", "height": "3m", "dive_datetime": "2026-10-06T12:00:00"}],
        evaluator_note="belle hauteur", claim_url="https://app.test/claim/abc",
        library_url="https://app.test/dives", settings_url="https://app.test/account", posters=[])
    assert "Récupérer mes plongeons" in msg.get_body(("html",)).get_content()
    assert "https://app.test/claim/abc" in msg.get_body(("plain",)).get_content()
    ok, _error = email_service.send_message(msg, "alice@example.test")
    assert ok is False


def _stub_browser_upload(monkeypatch, tmp_path):
    from app.services import browser_upload
    folder = tmp_path / "prepared"
    folder.mkdir(exist_ok=True)
    for name in ("source", "original.mp4", "poster.jpg"):
        (folder / name).write_bytes(b"test")
    monkeypatch.setattr(browser_upload, "prepare_video", lambda file: (folder, 4))
    import boto3

    from app.config import get_settings as _get_settings

    _settings = _get_settings()
    for key, value in [("b2_upload_key_id", "test"), ("b2_upload_key_secret", "test"), ("b2_upload_region", "test")]:
        monkeypatch.setattr(_settings, key, value)

    class _Stream:
        def iter_chunks(self, chunk_size):
            yield b"test"

        def close(self):
            pass

    class _Client:
        def upload_file(self, *args, **kwargs):
            pass

        def get_object(self, **kwargs):
            return {"Body": _Stream()}

    monkeypatch.setattr(boto3, "client", lambda *a, **kw: _Client())


def test_admin_browser_upload_on_behalf_pends(workspace, monkeypatch, tmp_path):
    db, login, machine, users, divers = workspace
    _stub_browser_upload(monkeypatch, tmp_path)
    fields = dict(
        dive_code="403B", height="3m", performance="G",
        dive_datetime="2026-10-06T12:00:00", diver_id=str(divers["alice"].id),
        upload_id="12345678-1234-1234-1234-123456789012", notes="serre les genoux")
    response = publish_upload(db, login("maxime"), data=fields, files={"file": ("clip.mp4", b"video")})
    assert response.status_code == 200, response.text
    dive = db.query(Dive).filter(Dive.diver_id == divers["alice"].id).one()
    assert dive.visibility == "public" and dive.accepted_at is None
    assert dive.notes is None  # owner's field stays theirs
    assert db.query(EvaluatorNote).filter_by(dive_id=dive.id).one().comment == "serre les genoux"
    assert db.query(BatchEmailOutbox).filter_by(user_id=users["alice"].id).count() == 1
    # A non-admin still cannot deposit for someone else.
    fields["upload_id"] = "22345678-1234-1234-1234-123456789012"
    assert publish_upload(db, login("bob"), data=fields, files={"file": ("clip.mp4", b"video")}).status_code == 403


def test_captionless_admin_deposit_still_queues_the_email(workspace, monkeypatch, tmp_path):
    db, login, machine, users, divers = workspace
    _stub_browser_upload(monkeypatch, tmp_path)
    fields = dict(
        dive_code="403B", height="3m", performance="G",
        dive_datetime="2026-10-06T12:00:00", diver_id=str(divers["alice"].id),
        upload_id="32345678-1234-1234-1234-123456789012")
    response = publish_upload(db, login("maxime"), data=fields, files={"file": ("clip.mp4", b"video")})
    assert response.status_code == 200, response.text
    dive = db.query(Dive).filter(Dive.diver_id == divers["alice"].id).one()
    assert dive.accepted_at is None
    assert db.query(EvaluatorNote).filter_by(dive_id=dive.id).count() == 0
    assert db.query(BatchEmailOutbox).filter_by(user_id=users["alice"].id).count() == 1


def test_acceptance_keeps_the_owner_visibility_choice(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("alice1", "alice")])
    dive = db.query(Dive).filter(Dive.diver_id == divers["alice"].id).one()
    dive_id, batch_id = dive.id, dive.batch_id
    # The owner can hide a pending clip before accepting it; accepting keeps that.
    assert login("alice").put(f"/api/v1/dives/{dive_id}", json={"visibility": "private"}).status_code == 200
    assert login("bob").get(f"/api/v1/dives/{dive_id}").status_code == 404
    assert login("alice").post(f"/api/v1/deposits/batches/{batch_id}/accept", json={}).status_code == 200
    assert db.get(Dive, dive_id).visibility == "private"
    published = login("alice").put(f"/api/v1/dives/{dive_id}", json={"visibility": "public"})
    assert published.status_code == 200, published.text
    assert login("bob").get(f"/api/v1/dives/{dive_id}").status_code == 200


def test_batch_review_is_scoped_to_one_diver(workspace):
    db, login, machine, users, divers = workspace
    second = Diver(display_name="Alice B", canonical_name="alice b")
    db.add(second)
    db.flush()
    db.add(UserDiverAccess(user_id=users["alice"].id, diver_id=second.id, access_kind="OWNER"))
    db.commit()
    alice_id, second_id, alice_user_id = divers["alice"].id, second.id, users["alice"].id
    _sync_batch(machine, [_video("alice1", "alice"), _video("aliceb1", "Alice B", code="305C")])
    first = db.query(Dive).filter(Dive.diver_id == alice_id).one()
    other = db.query(Dive).filter(Dive.diver_id == second_id).one()
    first_id, other_id = first.id, other.id
    # Force the shared agent-day batch id the mac-agent produces.
    other.batch_id = first.batch_id
    batch_id = first.batch_id
    db.commit()

    ambiguous = login("alice").get(f"/api/v1/deposits/batches/{batch_id}")
    assert ambiguous.status_code == 400, ambiguous.text

    detail = login("alice").get(f"/api/v1/deposits/batches/{batch_id}?diver_id={second_id}")
    assert detail.status_code == 200
    assert detail.json()["diver_id"] == second_id
    assert [d["id"] for d in detail.json()["dives"]] == [other_id]

    accepted = login("alice").post(
        f"/api/v1/deposits/batches/{batch_id}/accept?diver_id={second_id}", json={})
    assert accepted.status_code == 200 and accepted.json()["accepted"] == [other_id]
    assert db.get(Dive, other_id).accepted_at is not None
    assert db.get(Dive, first_id).accepted_at is None

    # The claim link is bound to the diver it was emailed for.
    raw = claim_tokens.mint_claim_token(
        db, user_id=alice_user_id, batch_id=batch_id, diver_id=alice_id,
        created_by_user_id=users["maxime"].id, ttl_seconds=3600)
    anon = TestClient(app)
    peek = anon.post("/api/v1/deposits/claim/peek", json={"token": raw})
    assert peek.status_code == 200
    assert peek.json()["diver_id"] == alice_id and peek.json()["pending"] == 1
    redeem = anon.post("/api/v1/deposits/claim/redeem", json={"token": raw})
    assert redeem.status_code == 200 and redeem.json()["diver_id"] == alice_id
    anon.close()


def test_pending_list_filters_visibility_before_paging(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("alice1", "alice", code="403B")])
    _sync_batch(machine, [_video("bob1", "bob", code="305C")])
    alice_dive = db.query(Dive).filter(Dive.diver_id == divers["alice"].id).one()
    bob_dive = db.query(Dive).filter(Dive.diver_id == divers["bob"].id).one()
    alice_dive.created_at = datetime.utcnow() - timedelta(days=2)
    bob_dive.created_at = datetime.utcnow()  # newer: wins the global order
    db.commit()
    # Alice's older batch is not pushed out of her own page by bob's newer one.
    mine = login("alice").get("/api/v1/deposits/pending", params={"limit": 1})
    assert mine.status_code == 200
    assert [b["diver_id"] for b in mine.json()["batches"]] == [divers["alice"].id]
    # Admin triage pages through every pending batch.
    first = login("maxime").get("/api/v1/deposits/pending", params={"limit": 1}).json()["batches"]
    second = login("maxime").get("/api/v1/deposits/pending", params={"limit": 1, "offset": 1}).json()["batches"]
    assert [b["diver_id"] for b in first] == [divers["bob"].id]
    assert [b["diver_id"] for b in second] == [divers["alice"].id]
    assert {b["diver_id"] for b in login("maxime").get("/api/v1/deposits/pending").json()["batches"]} == {
        divers["alice"].id, divers["bob"].id}


def test_held_emails_need_admin_confirmation_and_cron_ignores_them(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("alice1", "alice"), _video("alice2", "alice", code="201C")])
    row = db.query(BatchEmailOutbox).one()
    row_id = row.id
    assert row.status == "held"
    # Only admins see or act on the held list.
    assert login("alice").get("/api/v1/deposits/outbox/held").status_code == 403
    assert login("alice").post("/api/v1/deposits/outbox/release", json={}).status_code == 403
    held = login("maxime").get("/api/v1/deposits/outbox/held")
    assert held.status_code == 200, held.text
    groups = held.json()["groups"]
    assert [(g["diver_name"], g["recipient_email"], g["clips"], g["sessions"]) for g in groups] == [
        ("alice", "alice@example.test", 2, 1)]
    # The sender only picks 'pending' rows: nothing is due while held.
    due = db.query(BatchEmailOutbox).filter(
        BatchEmailOutbox.status == BatchEmailOutbox.STATUS_PENDING).count()
    assert due == 0
    released = login("maxime").post("/api/v1/deposits/outbox/release", json={"ids": [row_id]})
    assert released.status_code == 200 and released.json()["released"] == 1
    db.expire_all()
    fresh = db.get(BatchEmailOutbox, row_id)
    assert fresh.status == "pending" and fresh.scheduled_for <= datetime.utcnow()
    assert login("maxime").get("/api/v1/deposits/outbox/held").json()["groups"] == []


def test_discarding_a_held_email_is_terminal(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("alice1", "alice")])
    row_id = db.query(BatchEmailOutbox).one().id
    discarded = login("maxime").post("/api/v1/deposits/outbox/discard", json={})
    assert discarded.status_code == 200 and discarded.json() == {"discarded": 1}
    db.expire_all()
    row = db.get(BatchEmailOutbox, row_id)
    assert row.status == "sent" and "discarded" in (row.error or "")
    # Releasing afterwards finds nothing held.
    assert login("maxime").post("/api/v1/deposits/outbox/release", json={}).json()["released"] == 0


def test_admin_browser_deposit_is_not_held(workspace, monkeypatch, tmp_path):
    db, login, machine, users, divers = workspace
    _stub_browser_upload(monkeypatch, tmp_path)
    fields = dict(
        dive_code="403B", height="3m", performance="G",
        dive_datetime="2026-10-06T12:00:00", diver_id=str(divers["alice"].id),
        upload_id="42345678-1234-1234-1234-123456789012")
    assert publish_upload(db, login("maxime"), data=fields, files={"file": ("clip.mp4", b"video")}).status_code == 200
    assert db.query(BatchEmailOutbox).one().status == "pending"


def test_claim_peek_names_the_diver(workspace):
    db, login, machine, users, divers = workspace
    raw = claim_tokens.mint_claim_token(
        db, user_id=users["alice"].id, batch_id="batch-x", diver_id=divers["alice"].id,
        created_by_user_id=None, ttl_seconds=3600)
    peek = TestClient(app).post("/api/v1/deposits/claim/peek", json={"token": raw})
    assert peek.status_code == 200 and peek.json()["diver_name"] == "alice"


def test_email_headers_are_spam_filter_friendly(workspace):
    settings = get_settings()
    prev = settings.email_from
    settings.email_from = "Dive Analyser <notifs@example.test>"
    try:
        msg = email_service.render_batch_email(
            recipient_name="Alice", diver_name="Alice", depositor_name="Maxime",
            dives=[{"dive_code": "403B", "height": "3m", "dive_datetime": ""}],
            evaluator_note=None, claim_url="https://app.test/claim#t=abc",
            library_url="https://app.test/dives", settings_url="https://app.test/account", posters=[])
    finally:
        settings.email_from = prev
    assert msg["Reply-To"] == "notifs@example.test"
    assert msg["Message-ID"].rstrip(">").endswith("@example.test")


def test_machine_ingest_re_holds_a_still_pending_row_for_the_same_batch(workspace):
    from app.services import deposit_batches

    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("alice1", "alice")])
    row = db.query(BatchEmailOutbox).one()
    row_id, batch_id = row.id, row.batch_id
    # A row queued before the hold existed (or already scheduled) is pending.
    row.status = BatchEmailOutbox.STATUS_PENDING
    db.commit()
    deposit_batches.queue_batch_email(
        db, batch_id=batch_id, diver_id=divers["alice"].id,
        exclude_user_id=users["maxime"].id, hold=True)
    db.commit()
    db.expire_all()
    assert db.get(BatchEmailOutbox, row_id).status == "held"
    # A new clip in a batch whose email already went out reopens it for a new,
    # confirmed email (the agent-day id is reused all day).
    row = db.get(BatchEmailOutbox, row_id)
    row.status = BatchEmailOutbox.STATUS_SENT
    row.sent_at = datetime.utcnow()
    row.error = "skipped: discarded by admin"
    db.commit()
    deposit_batches.queue_batch_email(
        db, batch_id=batch_id, diver_id=divers["alice"].id,
        exclude_user_id=users["maxime"].id, hold=True)
    db.commit()
    db.expire_all()
    reopened = db.get(BatchEmailOutbox, row_id)
    assert (reopened.status, reopened.sent_at, reopened.error) == ("held", None, None)


def test_sender_only_sends_pending_rows_and_rechecks_before_sending(workspace, monkeypatch):
    import importlib.util
    import pathlib

    db, login, machine, users, divers = workspace
    now = datetime.utcnow() - timedelta(minutes=1)
    db.add_all([
        BatchEmailOutbox(batch_id="b-held", diver_id=divers["alice"].id, user_id=users["alice"].id,
                         status="held", scheduled_for=now),
        BatchEmailOutbox(batch_id="b-due", diver_id=divers["alice"].id, user_id=users["alice"].id,
                         status="pending", scheduled_for=now),
    ])
    db.commit()
    path = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "send_batch_emails.py"
    spec = importlib.util.spec_from_file_location("send_batch_emails_under_test", path)
    sender = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sender)
    sent = []
    monkeypatch.setattr(sender, "SessionLocal", lambda: db)
    monkeypatch.setattr(sender.email_service, "is_email_configured", lambda: True)
    monkeypatch.setattr(sender, "_send_group", lambda _db, group, _dry: sent.append(sorted(b for (b,) in group.batch_ids(_db))) or "sent to a@b (1 clips)")
    monkeypatch.setattr(sys, "argv", ["send_batch_emails.py"])
    assert sender.main() == 0
    assert sent == [["b-due"]]
    statuses = {r.batch_id: r.status for r in db.query(BatchEmailOutbox).all()}
    assert statuses == {"b-held": "held", "b-due": "sent"}


def test_save_download_accepts_only_owner_diver_and_retries_include_accepted(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video('download-a1', 'alice'), _video('download-a2', 'alice'), _video('download-b1', 'bob')])
    from app.services.dive_access import unscoped_reads
    with unscoped_reads(db):
        alice = db.query(Dive).filter(Dive.diver_id == divers['alice'].id).all()
        bob = db.query(Dive).filter(Dive.diver_id == divers['bob'].id).one()
        batch_id = alice[0].batch_id
        alice_ids = {d.id for d in alice}
        bob_id = bob.id
    path = f'/api/v1/deposits/batches/{batch_id}/save-download?diver_id={divers["alice"].id}'
    assert login('maxime').post(path).status_code == 404
    assert login('bob').post(path).status_code == 404
    response = login('alice').post(path)
    assert response.status_code == 200, response.text
    clips = response.json()['clips']
    assert {d['id'] for d in clips} == alice_ids
    assert all(d['url'] == f'/api/v1/dives/{d["id"]}/download' for d in clips)
    assert login('alice').post(path).json() == response.json()
    with unscoped_reads(db):
        db.expire_all()
        assert all(db.get(Dive, dive_id).accepted_at for dive_id in alice_ids)
        assert db.get(Dive, bob_id).accepted_at is None
        assert all(db.get(Dive, dive_id).visibility == 'public' for dive_id in alice_ids)


def test_save_download_accepts_entire_batch_and_pages_manifest(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video('page-seed', 'alice')])
    seed = db.query(Dive).filter(Dive.diver_id == divers['alice'].id).one()
    batch_id = seed.batch_id
    for number in range(500):
        db.add(Dive(session_id=seed.session_id, diver_id=seed.diver_id, batch_id=batch_id,
                    dive_code='101B', height='3m', performance='G', performance_numeric=3, dive_datetime=seed.dive_datetime,
                    visibility='private', video_uuid=f'page-video-{number}'))
    db.commit()
    path = f'/api/v1/deposits/batches/{batch_id}/save-download?diver_id={divers["alice"].id}'
    first = login('alice').post(path).json()
    assert len(first['clips']) == 500 and first['next_offset'] == 500
    assert db.query(Dive).filter(Dive.batch_id == batch_id, Dive.accepted_at.is_(None)).count() == 0
    second = login('alice').post(path + '&offset=500').json()
    assert len(second['clips']) == 1 and second['next_offset'] is None
    assert second['clips'][0]['id'] not in {d['id'] for d in first['clips']}


def _load_sender():
    import importlib.util
    import pathlib

    path = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "send_batch_emails.py"
    spec = importlib.util.spec_from_file_location("send_batch_emails_grouped", path)
    sender = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(sender)
    return sender


def _pending_dive(db, seed, batch_id, uuid, created_at=None):
    dive = Dive(session_id=seed.session_id, diver_id=seed.diver_id, batch_id=batch_id,
                dive_code="101B", height="3m", performance="G", performance_numeric=3,
                dive_datetime=seed.dive_datetime, visibility="public", video_uuid=uuid,
                deposited_by_user_id=seed.deposited_by_user_id)
    if created_at is not None:
        dive.created_at = created_at
    db.add(dive)
    return dive


def test_sender_mails_each_diver_once_for_all_sessions(workspace, monkeypatch):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("multi-seed", "alice")])
    seed = db.query(Dive).filter(Dive.diver_id == divers["alice"].id).one()
    seed_batch = seed.batch_id
    for batch in ("clip-sv-2", "clip-sv-3"):
        _pending_dive(db, seed, batch, f"multi-{batch}")
    due = datetime.utcnow() - timedelta(minutes=1)
    db.query(BatchEmailOutbox).update({"status": "pending", "scheduled_for": due})
    db.add_all([
        BatchEmailOutbox(batch_id=batch, diver_id=divers["alice"].id, user_id=users["alice"].id,
                         status="pending", scheduled_for=due)
        for batch in ("clip-sv-2", "clip-sv-3")
    ] + [
        # Not confirmed yet: stays out of the email.
        BatchEmailOutbox(batch_id="clip-sv-4", diver_id=divers["alice"].id, user_id=users["alice"].id,
                         status="held", scheduled_for=due),
    ])
    db.commit()
    settings = get_settings()
    prev_url = settings.app_public_url
    settings.app_public_url = "https://app.test"
    sender = _load_sender()
    sent = []
    monkeypatch.setattr(sender, "SessionLocal", lambda: db)
    monkeypatch.setattr(sender.email_service, "is_email_configured", lambda: True)
    monkeypatch.setattr(sender.email_service, "send_message", lambda msg, to, **_: sent.append((to, msg)) or (True, None))
    monkeypatch.setattr(sys, "argv", ["send_batch_emails.py"])
    try:
        assert sender.main() == 0
    finally:
        settings.app_public_url = prev_url
    assert [to for to, _msg in sent] == ["alice@example.test"]
    body = sent[0][1].get_body(("plain",)).get_content()
    assert "3 plongeons" in body
    statuses = {r.batch_id: r.status for r in db.query(BatchEmailOutbox).all()}
    assert statuses == {seed_batch: "sent", "clip-sv-2": "sent", "clip-sv-3": "sent", "clip-sv-4": "held"}
    token = db.query(ClaimToken).one()
    assert token.batch_id == claim_tokens.ALL_BATCHES and token.diver_id == divers["alice"].id
    # The link is scoped by the stamp shared with exactly the emailed rows.
    stamped = {r.batch_id for r in db.query(BatchEmailOutbox).filter(BatchEmailOutbox.sent_at == token.created_at)}
    assert stamped == {seed_batch, "clip-sv-2", "clip-sv-3"}


def _outbox(db, batch_id, user, diver, status, error=None, sent_at=None):
    db.add(BatchEmailOutbox(batch_id=batch_id, diver_id=diver.id, user_id=user.id, status=status,
                            scheduled_for=datetime.utcnow(), error=error, sent_at=sent_at))


def test_claim_link_accepts_every_session_of_the_diver(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("claim-a1", "alice"), _video("claim-b1", "bob")])
    seed = db.query(Dive).filter(Dive.diver_id == divers["alice"].id).one()
    # The sender stamps rows once their clips exist; a second of slack here.
    stamp = datetime.utcnow() + timedelta(seconds=1)
    db.query(BatchEmailOutbox).update({"status": "sent", "sent_at": stamp})
    other_session = _pending_dive(db, seed, "clip-sv-9", "claim-a2")
    _outbox(db, "clip-sv-9", users["alice"], divers["alice"], "sent", sent_at=stamp)
    other_session.club_members_only = True
    # Leased but not marked sent yet (link opened right after SMTP): claimed.
    in_flight = _pending_dive(db, seed, "clip-sv-13", "claim-a6")
    _outbox(db, "clip-sv-13", users["alice"], divers["alice"], "pending", sent_at=stamp)
    # Confirmed but still inside its delay, or sent in another email: not this link.
    waiting = _pending_dive(db, seed, "clip-sv-14", "claim-a7")
    _outbox(db, "clip-sv-14", users["alice"], divers["alice"], "pending")
    other_email = _pending_dive(db, seed, "clip-sv-15", "claim-a8")
    _outbox(db, "clip-sv-15", users["alice"], divers["alice"], "sent", sent_at=stamp - timedelta(days=1))
    # Not confirmed by an admin, or skipped: never claimed through the link.
    held = _pending_dive(db, seed, "clip-sv-11", "claim-a4")
    _outbox(db, "clip-sv-11", users["alice"], divers["alice"], "held")
    skipped = _pending_dive(db, seed, "clip-sv-12", "claim-a5")
    _outbox(db, "clip-sv-12", users["alice"], divers["alice"], "sent", error="skipped: discarded by admin")
    db.commit()
    raw = claim_tokens.mint_claim_token(
        db, user_id=users["alice"].id, batch_id=claim_tokens.ALL_BATCHES,
        diver_id=divers["alice"].id, created_by_user_id=users["maxime"].id, ttl_seconds=3600,
        created_at=stamp)
    # Deposited after the email into a batch of the same email: not listed, not claimed.
    later = _pending_dive(db, seed, "clip-sv-9", "claim-a3", created_at=datetime.utcnow() + timedelta(minutes=5))
    db.commit()
    shared_id = other_session.id
    claimed_ids = {seed.id, shared_id, in_flight.id}
    later_id = later.id
    unconfirmed_ids = {held.id, skipped.id, waiting.id, other_email.id}
    bob_id = db.query(Dive.id).filter(Dive.diver_id == divers["bob"].id).scalar()
    anon = TestClient(app)
    peek = anon.post("/api/v1/deposits/claim/peek", json={"token": raw})
    assert peek.status_code == 200 and peek.json()["pending"] == 3
    redeem = anon.post("/api/v1/deposits/claim/redeem", json={"token": raw})
    assert redeem.status_code == 200, redeem.text
    assert redeem.json()["accepted"] == len(claimed_ids)
    claimed_at = redeem.json()["claimed_at"]
    db.expire_all()
    assert all(db.get(Dive, i).accepted_at is not None for i in claimed_ids)
    assert all(db.get(Dive, i).visibility == "public" for i in claimed_ids)
    assert login("bob").get(f"/api/v1/dives/{shared_id}").status_code == 200
    # Clips deposited after the email, and other divers' clips, stay pending.
    assert db.get(Dive, later_id).accepted_at is None
    assert db.get(Dive, bob_id).accepted_at is None
    assert all(db.get(Dive, i).accepted_at is None for i in unconfirmed_ids)
    # The claimed clips can be downloaded right away, only by their owner.
    manifest = anon.post(
        "/api/v1/deposits/claimed-download",
        params={"diver_id": divers["alice"].id, "claimed_at": claimed_at})
    assert manifest.status_code == 200, manifest.text
    assert {c["id"] for c in manifest.json()["clips"]} == claimed_ids
    assert manifest.json()["next_offset"] is None
    assert login("bob").post(
        "/api/v1/deposits/claimed-download",
        params={"diver_id": divers["alice"].id, "claimed_at": claimed_at}).status_code == 404
    anon.close()


def test_claim_link_never_accepts_for_a_non_owner(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("claim-x1", "alice")])
    raw = claim_tokens.mint_claim_token(
        db, user_id=users["bob"].id, batch_id=claim_tokens.ALL_BATCHES,
        diver_id=divers["alice"].id, created_by_user_id=None, ttl_seconds=3600)
    redeem = TestClient(app).post("/api/v1/deposits/claim/redeem", json={"token": raw})
    assert redeem.status_code == 200 and redeem.json()["accepted"] == 0
    db.expire_all()
    assert db.query(Dive).filter(Dive.diver_id == divers["alice"].id, Dive.accepted_at.is_(None)).count() == 1


def test_claim_link_accepts_more_than_one_page_of_clips(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("claim-big", "alice")])
    seed = db.query(Dive).filter(Dive.diver_id == divers["alice"].id).one()
    for number in range(500):
        _pending_dive(db, seed, seed.batch_id, f"claim-big-{number}")
    db.commit()
    stamp = datetime.utcnow()
    db.query(BatchEmailOutbox).update({"status": "sent", "sent_at": stamp})
    db.commit()
    raw = claim_tokens.mint_claim_token(
        db, user_id=users["alice"].id, batch_id=claim_tokens.ALL_BATCHES,
        diver_id=divers["alice"].id, created_by_user_id=None, ttl_seconds=3600, created_at=stamp)
    anon = TestClient(app)
    assert anon.post("/api/v1/deposits/claim/peek", json={"token": raw}).json()["pending"] == 501
    redeem = anon.post("/api/v1/deposits/claim/redeem", json={"token": raw})
    assert redeem.status_code == 200 and redeem.json()["accepted"] == 501
    db.expire_all()
    assert db.query(Dive).filter(Dive.diver_id == divers["alice"].id, Dive.accepted_at.is_(None)).count() == 0
    path = "/api/v1/deposits/claimed-download"
    params = {"diver_id": divers["alice"].id, "claimed_at": redeem.json()["claimed_at"]}
    first = anon.post(path, params=params).json()
    assert len(first["clips"]) == 500 and first["next_offset"] == 500
    second = anon.post(path, params={**params, "offset": 500}).json()
    assert len(second["clips"]) == 1 and second["next_offset"] is None
    anon.close()


def test_held_listing_groups_sessions_and_acts_on_the_whole_group(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("group-a1", "alice"), _video("group-b1", "bob")])
    seed = db.query(Dive).filter(Dive.diver_id == divers["alice"].id).one()
    for number in range(MAX_GROUP_SESSIONS := 250):
        _pending_dive(db, seed, f"clip-sv-g{number}", f"group-a-{number}")
        _outbox(db, f"clip-sv-g{number}", users["alice"], divers["alice"], "held")
    # More diver-recipient groups than one action may name: all are listed.
    for number in range(205):
        extra = Diver(display_name=f"extra{number}", canonical_name=f"extra{number}")
        db.add(extra)
        db.flush()
        _outbox(db, f"clip-sv-x{number}", users["bob"], extra, "held")
    db.commit()
    groups, offset = [], 0
    while offset is not None:
        page = login("maxime").get("/api/v1/deposits/outbox/held", params={"offset": offset}).json()
        assert page["total"] == 207 and len(page["groups"]) <= 50
        groups += page["groups"]
        offset = page["next_offset"]
    by_diver = {g["diver_name"]: g for g in groups}
    assert len(groups) == 207 and {"alice", "bob"} <= set(by_diver)
    # Every held session counts, past the 200-row listing cap.
    assert by_diver["alice"]["sessions"] == MAX_GROUP_SESSIONS + 1
    assert by_diver["alice"]["clips"] == MAX_GROUP_SESSIONS + 1
    released = login("maxime").post("/api/v1/deposits/outbox/release", json={
        "groups": [{"diver_id": divers["alice"].id, "user_id": users["alice"].id}]})
    assert released.json()["released"] == MAX_GROUP_SESSIONS + 1
    db.expire_all()
    assert db.query(BatchEmailOutbox).filter_by(status="held").count() == 206
    remaining = login("maxime").get("/api/v1/deposits/outbox/held").json()
    assert remaining["total"] == 206
    assert "alice" not in {g["diver_name"] for g in remaining["groups"]}


def test_sender_leases_rows_during_delivery_and_keeps_future_rows_waiting(workspace, monkeypatch):
    db, login, machine, users, divers = workspace
    due = datetime.utcnow() - timedelta(minutes=1)
    later = datetime.utcnow() + timedelta(minutes=30)
    db.add_all([
        BatchEmailOutbox(batch_id="b-due", diver_id=divers["alice"].id, user_id=users["alice"].id,
                         status="pending", scheduled_for=due),
        BatchEmailOutbox(batch_id="b-later", diver_id=divers["alice"].id, user_id=users["alice"].id,
                         status="pending", scheduled_for=later),
    ])
    db.commit()
    sender = _load_sender()
    seen = []

    def deliver(_db, group, _dry):
        # While SMTP runs, an overlapping pass finds nothing due.
        overlapping = db.query(BatchEmailOutbox).filter(*sender._due(datetime.utcnow())).count()
        seen.append((sorted(b for (b,) in group.batch_ids(_db)), overlapping))
        return "sent to a@b (1 clips)"

    monkeypatch.setattr(sender, "SessionLocal", lambda: db)
    monkeypatch.setattr(sender.email_service, "is_email_configured", lambda: True)
    monkeypatch.setattr(sender, "_send_group", deliver)
    monkeypatch.setattr(sys, "argv", ["send_batch_emails.py"])
    assert sender.main() == 0
    assert seen == [(["b-due"], 0)]
    db.expire_all()
    statuses = {r.batch_id: r.status for r in db.query(BatchEmailOutbox).all()}
    # A session still inside its delay waits for its own email.
    assert statuses == {"b-due": "sent", "b-later": "pending"}


def test_sender_sends_one_email_for_a_large_backlog(workspace, monkeypatch):
    db, login, machine, users, divers = workspace
    due = datetime.utcnow() - timedelta(minutes=1)
    db.add_all([
        BatchEmailOutbox(batch_id=f"b-{n:03d}", diver_id=divers["alice"].id, user_id=users["alice"].id,
                         status="pending", scheduled_for=due)
        for n in range(150)
    ])
    db.commit()
    sender = _load_sender()
    sent = []
    monkeypatch.setattr(sender, "SessionLocal", lambda: db)
    monkeypatch.setattr(sender.email_service, "is_email_configured", lambda: True)
    monkeypatch.setattr(sender, "_send_group", lambda _db, group, _dry: sent.append(group.sessions(_db)) or "sent to a@b (1 clips)")
    monkeypatch.setattr(sys, "argv", ["send_batch_emails.py"])
    assert sender.main() == 0
    # Every confirmed session in one email; rows are leased and settled in SQL.
    assert sent == [150]
    db.expire_all()
    assert db.query(BatchEmailOutbox).filter_by(status="sent").count() == 150


def test_clips_added_after_an_email_get_a_new_email_that_claims_them(workspace, monkeypatch):
    db, login, machine, users, divers = workspace

    def sync_one(suffix, code):
        # The Mac agent syncs clip by clip into one agent-day batch.
        response = machine.post("/api/v1/videos/sync", json={**_video(suffix, "alice", code=code), "agent_id": "mac-1"})
        assert response.status_code == 201, response.text

    sync_one("late-a1", "403B")
    row = db.query(BatchEmailOutbox).one()
    stamp = datetime.utcnow()
    row.status, row.sent_at = "sent", stamp
    db.commit()
    # Same agent-day batch, later the same day.
    sync_one("late-a2", "201C")
    db.expire_all()
    row = db.query(BatchEmailOutbox).one()
    assert row.status == "held"
    groups = login("maxime").get("/api/v1/deposits/outbox/held").json()["groups"]
    assert [(g["diver_name"], g["clips"]) for g in groups] == [("alice", 2)]
    assert login("maxime").post("/api/v1/deposits/outbox/release", json={}).json()["released"] == 1
    settings = get_settings()
    prev_url = settings.app_public_url
    settings.app_public_url = "https://app.test"
    sender = _load_sender()
    sent = []
    monkeypatch.setattr(sender, "SessionLocal", lambda: db)
    monkeypatch.setattr(sender.email_service, "is_email_configured", lambda: True)
    monkeypatch.setattr(sender.email_service, "send_message", lambda msg, to, **_: sent.append(msg) or (True, None))
    monkeypatch.setattr(sys, "argv", ["send_batch_emails.py"])
    try:
        assert sender.main() == 0
    finally:
        settings.app_public_url = prev_url
    assert len(sent) == 1
    raw = sent[0].get_body(("plain",)).get_content().split("#t=")[1].split()[0]
    redeem = TestClient(app).post("/api/v1/deposits/claim/redeem", json={"token": raw})
    assert redeem.status_code == 200 and redeem.json()["accepted"] == 2


def _unowned_diver(db, name):
    diver = Diver(display_name=name, canonical_name=name.lower())
    db.add(diver)
    db.commit()
    return diver.id


def _new_friend(db, email):
    user = AppUser(email=email, display_name=email.split("@")[0], role="friend")
    db.add(user)
    db.commit()
    return user.id


def test_a_diver_bound_before_the_session_email_gets_it_too(workspace):
    """Clips of a diver without an account are accepted on creation; binding
    that diver while the session's email still waits brings them back as
    pending and lists a held email for the new account next to the others."""
    db, login, machine, users, divers = workspace
    carol_id = _unowned_diver(db, "Carol")
    _sync_batch(machine, [_video("bind-a1", "alice"), _video("bind-c1", "Carol"), _video("bind-c2", "Carol", code="201C")])
    carol_dives = db.query(Dive).filter(Dive.diver_id == carol_id).all()
    assert len(carol_dives) == 2 and all(d.accepted_at is not None for d in carol_dives)
    batch_id = carol_dives[0].batch_id

    listing = login("maxime").get("/api/v1/deposits/outbox/held").json()
    assert [g["diver_name"] for g in listing["groups"]] == ["alice"]
    assert listing["no_account"] == [{"diver_id": carol_id, "diver_name": "Carol", "clips": 2, "invited": False}]

    carol_user = _new_friend(db, "carol@example.test")
    bound = login("maxime").post(f"/api/v1/admin/users/{carol_user}/divers", json={"diver_id": carol_id})
    assert bound.status_code == 200, bound.text
    assert bound.json()["clips_waiting"] == 2
    db.expire_all()
    assert all(d.accepted_at is None for d in db.query(Dive).filter(Dive.diver_id == carol_id))
    row = db.query(BatchEmailOutbox).filter_by(diver_id=carol_id).one()
    assert (row.batch_id, row.user_id, row.status) == (batch_id, carol_user, "held")

    listing = login("maxime").get("/api/v1/deposits/outbox/held").json()
    assert sorted((g["diver_name"], g["recipient_email"], g["clips"]) for g in listing["groups"]) == [
        ("Carol", "carol@example.test", 2), ("alice", "alice@example.test", 1)]
    assert listing["no_account"] == []


def test_binding_after_the_session_email_went_out_changes_nothing(workspace):
    db, login, machine, users, divers = workspace
    carol_id = _unowned_diver(db, "Carol")
    _sync_batch(machine, [_video("late-bind-a1", "alice"), _video("late-bind-c1", "Carol")])
    db.query(BatchEmailOutbox).update({"status": "sent", "sent_at": datetime.utcnow()})
    db.commit()
    assert login("maxime").get("/api/v1/deposits/outbox/held").json()["no_account"] == []
    carol_user = _new_friend(db, "carol@example.test")
    bound = login("maxime").post(f"/api/v1/admin/users/{carol_user}/divers", json={"diver_id": carol_id})
    assert bound.status_code == 200 and bound.json()["clips_waiting"] == 0
    db.expire_all()
    assert db.query(Dive).filter(Dive.diver_id == carol_id, Dive.accepted_at.is_(None)).count() == 0
    assert db.query(BatchEmailOutbox).filter_by(diver_id=carol_id).count() == 0


def test_a_second_owner_or_a_clip_accepted_by_hand_is_never_reopened(workspace):
    db, login, machine, users, divers = workspace
    from app.services import deposit_batches

    carol_id = _unowned_diver(db, "Carol")
    _sync_batch(machine, [_video("hand-a1", "alice"), _video("hand-c1", "Carol"), _video("hand-c2", "Carol", code="201C")])
    first, second = db.query(Dive).filter(Dive.diver_id == carol_id).order_by(Dive.id).all()
    # Accepted by a person long after it was created: theirs to keep.
    second.accepted_at = second.created_at + timedelta(hours=2)
    db.commit()
    carol_user = _new_friend(db, "carol@example.test")
    db.add(UserDiverAccess(user_id=carol_user, diver_id=carol_id, access_kind="OWNER"))
    db.flush()
    assert deposit_batches.queue_open_batches_for_new_owner(db, diver_id=carol_id, user_id=carol_user) == 1
    db.commit()
    db.expire_all()
    assert db.get(Dive, first.id).accepted_at is None
    assert db.get(Dive, second.id).accepted_at is not None
    # A second account on the same diver: its clips already have someone.
    other = _new_friend(db, "carol2@example.test")
    db.add(UserDiverAccess(user_id=other, diver_id=carol_id, access_kind="OWNER"))
    db.flush()
    assert deposit_batches.queue_open_batches_for_new_owner(db, diver_id=carol_id, user_id=other) == 0


def test_release_can_wait_for_a_later_time_and_be_taken_back(workspace):
    db, login, machine, users, divers = workspace
    _sync_batch(machine, [_video("later-a1", "alice")])
    admin = login("maxime")
    group = {"diver_id": divers["alice"].id, "user_id": users["alice"].id}
    too_far = (datetime.utcnow() + timedelta(days=8)).isoformat() + "Z"
    assert admin.post("/api/v1/deposits/outbox/release", json={"groups": [group], "send_at": too_far}).status_code == 422
    morning = datetime.utcnow().replace(microsecond=0) + timedelta(hours=8)
    released = admin.post("/api/v1/deposits/outbox/release",
                          json={"groups": [group], "send_at": morning.isoformat() + "+00:00"})
    assert released.status_code == 200 and released.json()["released"] == 1
    db.expire_all()
    row = db.query(BatchEmailOutbox).one()
    assert (row.status, row.scheduled_for) == ("pending", morning)
    listing = admin.get("/api/v1/deposits/outbox/held").json()
    assert listing["groups"] == []
    assert [(g["diver_name"], g["clips"], g["send_at"]) for g in listing["scheduled"]] == [
        ("alice", 1, morning.isoformat())]
    # The sender leaves it alone until then.
    due = db.query(BatchEmailOutbox).filter(BatchEmailOutbox.scheduled_for <= datetime.utcnow()).count()
    assert due == 0
    # Taken back: waiting for a go-ahead again.
    assert admin.post("/api/v1/deposits/outbox/unschedule", json={"groups": [group]}).json() == {"held": 1}
    listing = admin.get("/api/v1/deposits/outbox/held").json()
    assert [g["diver_name"] for g in listing["groups"]] == ["alice"] and listing["scheduled"] == []
    # An email released for now is not "scheduled" and cannot be taken back.
    admin.post("/api/v1/deposits/outbox/release", json={})
    assert admin.post("/api/v1/deposits/outbox/unschedule", json={}).json() == {"held": 0}


def test_scheduled_and_unreachable_lists_page_with_a_total(workspace, monkeypatch):
    from app.api.v1 import deposits as deposits_api

    monkeypatch.setattr(deposits_api, "SIDE_LIST_PAGE", 1)
    db, login, machine, users, divers = workspace
    for name in ("Carol", "Dan"):
        _unowned_diver(db, name)
    _sync_batch(machine, [_video("page-a1", "alice"), _video("page-b1", "bob"),
                          _video("page-c1", "Carol"), _video("page-d1", "Dan")])
    admin = login("maxime")
    morning = (datetime.utcnow() + timedelta(hours=8)).isoformat() + "Z"
    assert admin.post("/api/v1/deposits/outbox/release", json={"send_at": morning}).json()["released"] == 2
    first = admin.get("/api/v1/deposits/outbox/held").json()
    assert (len(first["scheduled"]), first["scheduled_total"]) == (1, 2)
    assert ([d["diver_name"] for d in first["no_account"]], first["no_account_total"]) == (["Carol"], 2)
    more = admin.get("/api/v1/deposits/outbox/scheduled", params={"offset": 1}).json()
    assert (len(more["items"]), more["total"], more["next_offset"]) == (1, 2, None)
    assert {more["items"][0]["diver_name"], first["scheduled"][0]["diver_name"]} == {"alice", "bob"}
    rest = admin.get("/api/v1/deposits/outbox/no-account", params={"offset": 1}).json()
    assert ([d["diver_name"] for d in rest["items"]], rest["next_offset"]) == (["Dan"], None)
    assert login("alice").get("/api/v1/deposits/outbox/scheduled").status_code == 403
    assert login("alice").get("/api/v1/deposits/outbox/no-account").status_code == 403
