"""What a club friend meets around the app: the session email opened twice, two
devices, one dive count per member, the bell, the lock screen and the search."""
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

from fastapi.testclient import TestClient

from app.config import get_settings
from app.main import app
from app.models.deposit_batch import ClaimToken
from app.models.dive import Dive
from app.models.dive_sync_pair import DiveSyncPair
from app.models.diver import Diver
from app.models.notification import Notification
from app.models.user_auth import AppUser, UserCredential, UserDiverAccess, UserSession
from app.services import claim_tokens, sessions
from app.services.passwords import hash_password
from app.services.push_service import _payload_for
from tests.test_member_dive_visibility import workspace  # fixture reuse

DAY = 86400


def _cookie_name():
    return get_settings().auth_cookie_name


def _expiry(db, user_id):
    db.expire_all()
    return [row.expires_at for row in db.query(UserSession).filter_by(user_id=user_id, revoked_at=None).order_by(UserSession.id)]


def _synchro(db, dives, users, training_id, *, conflict=False):
    """A public synchro stored under alice, done with bob."""
    alice, bob = (db.query(UserDiverAccess.diver_id).filter_by(user_id=users[name].id).scalar() for name in ("alice", "bob"))
    dive = Dive(session_id=training_id, dive_code="301B", performance="P", performance_numeric=4, height="3m", is_sync=True,
                dive_datetime=datetime.now(), diver_id=alice, visibility="public", video_uuid="synchro-video")
    db.add(dive)
    db.flush()
    db.add(DiveSyncPair(dive_id=dive.id, first_diver_id=alice, second_diver_id=bob, source="reviewed", complete=True,
                        conflict=conflict, caption_sha256="a" * 64, latest_caption_sha256="a" * 64))
    db.commit()
    return dive.id


# --- the session email ----------------------------------------------------------

def test_every_link_of_the_email_opens_after_the_first_click(workspace):
    db, login, dives, users, _ = workspace
    dive = db.get(Dive, dives["bob-public"])
    dive.batch_id, dive.accepted_at = "batch-1", None
    session_id, diver_id = dive.session_id, dive.diver_id
    db.commit()
    raw = claim_tokens.mint_claim_token(db, user_id=users["bob"].id, batch_id="batch-1", created_by_user_id=None, ttl_seconds=3600)
    phone, stranger = TestClient(app, base_url="https://testserver"), TestClient(app, base_url="https://testserver")
    first = phone.post("/api/v1/deposits/claim/redeem", json={"token": raw})
    assert first.status_code == 200 and first.json()["accepted"] == 1
    session = phone.cookies.get(_cookie_name())

    assert phone.post("/api/v1/deposits/claim/peek", json={"token": raw}).status_code == 200
    again = phone.post("/api/v1/deposits/claim/redeem", json={"token": raw})
    assert again.status_code == 200, again.text
    assert again.json() == {**first.json(), "reopened": True}

    # Another email's clip accepted in the same seconds stays out of this link.
    db.add(Dive(session_id=session_id, dive_code="101B", performance="P", performance_numeric=4, height="3m",
                dive_datetime=datetime.now(), diver_id=diver_id, batch_id="batch-2",
                accepted_at=db.query(ClaimToken.used_at).scalar() + timedelta(milliseconds=5)))
    db.commit()
    assert phone.post("/api/v1/deposits/claim/redeem", json={"token": raw}).json() == {**first.json(), "reopened": True}
    assert phone.cookies.get(_cookie_name()) == session, "no second session"

    # The link signs in once: a forwarded email, or another member, gets nothing.
    for client in (stranger, login("alice")):
        for step in ("peek", "redeem"):
            assert client.post(f"/api/v1/deposits/claim/{step}", json={"token": raw}).status_code == 404
    db.query(ClaimToken).update({"expires_at": datetime.utcnow() - timedelta(seconds=1)})
    db.commit()
    assert phone.post("/api/v1/deposits/claim/redeem", json={"token": raw}).status_code == 404


# --- staying signed in ----------------------------------------------------------

def test_signing_in_elsewhere_leaves_the_other_device_alone(workspace):
    db, _, _, users, _ = workspace
    db.add(UserCredential(user_id=users["bob"].id, password_hash=hash_password("correct-horse-battery")))
    db.commit()
    body = {"email": "bob@example.test", "password": "correct-horse-battery"}
    phone, laptop = (TestClient(app, base_url="https://testserver") for _ in range(2))
    for device in (phone, laptop):
        assert device.post("/api/v1/auth/login", json=body).status_code == 200
    assert all(device.get("/api/v1/auth/me").status_code == 200 for device in (phone, laptop))

    # Signing in again on the phone retires the phone's previous session only.
    before = len(_expiry(db, users["bob"].id))
    assert phone.post("/api/v1/auth/login", json=body).status_code == 200
    assert len(_expiry(db, users["bob"].id)) == before
    assert laptop.get("/api/v1/auth/me").status_code == 200

    # A new password signs every other device out.
    changed = phone.post("/api/v1/auth/change-password", json={
        "current_password": body["password"], "new_password": "another-horse-battery"})
    assert changed.status_code == 200, changed.text
    assert phone.get("/api/v1/auth/me").status_code == 200
    assert laptop.get("/api/v1/auth/me").status_code == 401


def test_opening_the_app_extends_a_kept_session(workspace):
    db, _, _, users, _ = workspace
    settings = get_settings()
    keep, short = int(settings.auth_session_remember_ttl_seconds), int(settings.auth_session_ttl_seconds)
    user_id, now = users["viewer"].id, datetime.utcnow()

    def opened(lifetime, days_ago):
        db.query(UserSession).filter_by(user_id=user_id).delete()
        raw, row = sessions.create_session(db, user_id=user_id, ttl_seconds=lifetime)
        row.created_at = now - timedelta(days=days_ago)
        row.expires_at = row.created_at + timedelta(seconds=lifetime)
        db.commit()
        with TestClient(app) as client:
            client.cookies.set(_cookie_name(), raw)
            response = client.get("/api/v1/bootstrap")
        assert response.status_code == 200
        return response.headers.get("set-cookie") or "", _expiry(db, user_id)[0]

    cookie, expires = opened(keep, 20)
    assert f"Max-Age={keep}" in cookie and expires > now + timedelta(seconds=keep - 60)
    # Already extended today, or "stay signed in" was unticked: left as is.
    assert opened(keep, 0)[0] == ""
    cookie, expires = opened(short, 3)
    assert cookie == "" and expires < now + timedelta(seconds=short - 2 * DAY)


# --- one member, one number of dives ----------------------------------------------

def test_community_counts_what_the_profile_counts(workspace):
    db, login, dives, users, training_id = workspace
    synchro = _synchro(db, dives, users, training_id)
    lineup = db.get(Dive, dives["alice-public"])
    db.add(Dive(session_id=training_id, dive_code="LINEUP", performance="G", performance_numeric=3, height="3m", is_lineup=True,
                dive_datetime=datetime.now(), diver_id=lineup.diver_id, visibility="public", video_uuid="lineup-video"))
    db.commit()
    for viewer in ("viewer", "alice", "bob"):
        client = login(viewer)
        directory = {row["user_id"]: row["accessible_dive_count"] for row in client.get("/api/v1/users/directory").json()["items"]}
        search = {row["user_id"]: row["accessible_dive_count"] for row in client.get("/api/v1/users").json()["items"]}
        for name in ("alice", "bob"):
            profile = client.get(f"/api/v1/users/{users[name].id}/codes").json()["totals"]["attempt_count"]
            assert directory[users[name].id] == search[users[name].id] == profile, (viewer, name)
    # Bob's public dive plus the synchro stored under Alice, not her other ones.
    assert directory[users["bob"].id] == 3
    db.query(DiveSyncPair).filter_by(dive_id=synchro).update({"conflict": True})
    db.commit()
    assert {row["user_id"]: row["accessible_dive_count"] for row in login("viewer").get("/api/v1/users/directory").json()["items"]}[users["bob"].id] == 1


def test_the_test_account_is_nobodys_club_mate(workspace):
    db, login, dives, users, _ = workspace
    robot = users["bob"].id
    db.get(AppUser, robot).email = "robot@local"
    db.commit()

    def seen(viewer):
        client = login(viewer)
        directory = client.get("/api/v1/users/directory").json()
        return (robot in [row["user_id"] for row in directory["items"]],
                robot in [row["user_id"] for row in client.get("/api/v1/users?q=bob").json()["items"]],
                robot in [row["user_id"] for row in client.get("/api/v1/users/leaderboard").json()["members"]],
                directory["totals"])

    *anywhere, totals = seen("viewer")
    assert anywhere == [False, False, False]
    assert (totals["members"], totals["divers"]) == (1, 1), "alice alone"
    assert seen("bob")[:3] == (True, True, True), "the suite still finds itself"


# --- the bell -------------------------------------------------------------------

def test_reading_the_conversation_empties_the_bell(workspace):
    db, login, _, users, _ = workspace
    cid = login("alice").post("/api/v1/messages/conversations", json={"user_id": users["bob"].id}).json()["id"]
    url = f"/api/v1/messages/conversations/{cid}"
    first, second = (login("alice").post(url + "/messages", json={"client_id": str(uuid4()), "body": text}).json()["id"] for text in ("One", "Two"))
    db.add(Notification(user_id=users["bob"].id, type="new_comment", title="New comment"))
    db.commit()

    def unread(name="bob"):
        return login(name).get("/api/v1/notifications").json()["unread_count"]

    def acknowledge(ids, read):
        assert login("bob").post(url + "/receipts", json={"message_ids": ids, "read": read}).status_code in (200, 204)

    assert unread() == 3
    acknowledge([first, second], False)
    acknowledge([first], True)
    assert unread() == 3, "a message is still waiting"
    acknowledge([second], True)
    assert unread() == 1, "the comment stays"
    # Rows left behind by an earlier version go at the next visit.
    db.query(Notification).filter_by(type="direct_message").update({"read_at": None})
    db.commit()
    acknowledge([second], True)
    assert unread() == 1


# --- the lock screen --------------------------------------------------------------

def test_push_text_is_french_and_keeps_what_people_wrote():
    def push(type, title, body, **extra):
        row = SimpleNamespace(type=type, title=title, body=body, conversation_id=None, session_id=None, dive_id=None, **extra)
        payload = json.loads(_payload_for(row))
        return payload["title"], payload["body"]

    assert push("direct_message", "New message", "Zoé sent you a message.") == ("Nouveau message", "Zoé vous a envoyé un message.")
    assert push("new_comment", "New comment", "New reply") == ("Nouveau commentaire", "New reply")
    assert push("comment_reply", "New reply", "101B synced") == ("Nouvelle réponse", "101B synced")
    assert push("new_video", "New videos synced", "4 new clips synced") == ("Nouvelles vidéos synchronisées", "4 nouveaux extraits synchronisés")
    assert push("new_video", "New video synced", "101B synced") == ("Nouvelle vidéo synchronisée", "101B synchronisé")
    assert push("new_video", "New video from Zoé", "101B · 3m") == ("Nouvelle vidéo de Zoé", "101B · 3m")
    assert push("milestone", "New milestone", "3 new milestones detected") == ("Nouvelle étape", "3 nouvelles étapes détectées")
    assert push("announcement", "New message", "Hello") == ("New message", "Hello")


# --- the library search -------------------------------------------------------------

def test_library_search_finds_a_diver_by_name(workspace):
    db, login, dives, users, training_id = workspace
    synchro = _synchro(db, dives, users, training_id)
    # The account goes by a nickname; the diver's record keeps the real name.
    db.get(AppUser, users["alice"].id).display_name = "Loulou"
    db.commit()

    def found(viewer, text):
        rows = login(viewer).get("/api/v1/dives/library", params={"diver_scope": "all", "search_text": text}).json()["items"]
        return {row["id"] for row in rows}

    assert found("viewer", "alice") == found("viewer", "LOULOU") == {dives["alice-public"], synchro}
    assert found("viewer", "bob") == {dives["bob-public"], synchro}, "the synchro partner counts"
    assert found("bob", "bob") == {dives["bob-public"], dives["bob-private"], synchro}
    # The browser filters its rows again: the card carries both names.
    card = login("viewer").get(f"/api/v1/dives/{dives['alice-public']}").json()["divers"][0]
    assert (card["display_name"], card["diver_name"]) == ("Loulou", "alice")
    assert found("viewer", "nobody") == set()
    assert found("viewer", "personal notes") == set(), "notes stay private"


def test_journey_counts_days_trained_not_days_elapsed(workspace):
    db, login, dives, users, _ = workspace
    rows = [db.get(Dive, dives[f"alice-{kind}"]) for kind in ("public", "private")]
    rows[0].dive_datetime, rows[1].dive_datetime = datetime(2025, 1, 4, 10), datetime(2026, 12, 5, 10)
    db.add(Dive(session_id=rows[0].session_id, dive_code="103B", performance="G", performance_numeric=3, height="3m",
                dive_datetime=datetime(2025, 1, 4, 11), diver_id=rows[0].diver_id, video_uuid="same-day-video"))
    db.commit()
    assert login("alice").get("/api/v1/journey").json()["overview"]["days_of_training"] == 2
