"""Self-signup follow-up: team welcome message, admin alert, Telegram line."""
from app.models.direct_message import Conversation, DirectMessage
from app.models.notification import Notification
from app.models.user_auth import AppUser
from app.services import new_member, notification_service
from tests.test_friend_access import _register, client, db, flags


def _admin(db):
    owner = db.query(AppUser).filter_by(email="owner@example.test").one()
    owner.is_admin = True
    db.commit()
    return owner


def _new_user(db):
    return db.query(AppUser).filter_by(email="friend@example.test").one()


def test_signup_sends_welcome_and_alerts_admins(client, db, monkeypatch):
    admin = _admin(db)
    sent = []
    monkeypatch.setattr("app.services.telegram.configured", lambda: True)
    monkeypatch.setattr("app.services.telegram.send", lambda text: sent.append(text) or True)

    assert _register(client).status_code == 201
    user = _new_user(db)

    conv = db.query(Conversation).filter_by(direct_key=f"team:{user.id}").one()
    message = db.query(DirectMessage).filter_by(conversation_id=conv.id).one()
    assert message.sender_id == admin.id
    assert message.body.startswith("Bonjour Friend, bienvenue")
    assert "plongée" not in message.body

    alert = db.query(Notification).filter_by(user_id=admin.id, type="new_member").one()
    assert alert.title == "Nouveau membre : Friend"
    assert "code d’invitation" in alert.body
    assert alert.conversation_id == conv.id
    # The new member is told about the message, not about themselves.
    assert db.query(Notification).filter_by(user_id=user.id, type="direct_message").count() == 1
    assert db.query(Notification).filter_by(user_id=user.id, type="new_member").count() == 0

    assert len(sent) == 1 and f"(#{user.id})" in sent[0] and "friend@example.test" not in sent[0]

    # The member sees the welcome in their inbox as an official conversation.
    items = client.get("/api/v1/messages/conversations").json()["items"]
    assert [item["official"] for item in items] == [True]


def test_english_browser_gets_english_welcome(client, db):
    _admin(db)
    response = client.post(
        "/api/v1/auth/register",
        json={"email": "friend@example.test", "password": "correct-horse-battery-friend",
              "display_name": "Friend", "invite_code": "friends-invite-test-code"},
        headers={"Accept-Language": "en-GB,en;q=0.9,fr;q=0.5"},
    )
    assert response.status_code == 201
    assert db.query(DirectMessage).one().body.startswith("Hi Friend, welcome")


def test_signup_succeeds_when_follow_up_fails(client, db, monkeypatch):
    _admin(db)

    def boom(*args, **kwargs):
        raise RuntimeError("down")

    monkeypatch.setattr(new_member, "send_welcome", boom)
    monkeypatch.setattr(new_member, "notify_admins", boom)
    assert _register(client).status_code == 201
    assert client.get("/api/v1/auth/me").status_code == 200


def test_no_admin_means_no_welcome_but_signup_works(client, db):
    assert _register(client).status_code == 201
    assert db.query(DirectMessage).count() == 0


def test_welcome_is_sent_once(client, db):
    _admin(db)
    assert _register(client).status_code == 201
    user = _new_user(db)
    new_member.send_welcome(db, user, english=False)
    assert db.query(DirectMessage).count() == 1


def test_new_member_alert_is_not_a_member_preference():
    assert "new_member" not in notification_service.DEFAULTS
    assert notification_service._ALL_DEFAULTS["new_member"] is True


def test_accept_language_parsing():
    assert new_member.prefers_english("en-US,en;q=0.9")
    assert not new_member.prefers_english("fr-FR,fr;q=0.9,en;q=0.8")
    assert not new_member.prefers_english(None)
