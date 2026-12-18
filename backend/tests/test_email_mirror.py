"""Administrators get a copy of member emails: hourly, failures sooner, never a usable member link."""
from datetime import datetime, timedelta
from email import message_from_bytes, policy
from email.message import EmailMessage

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # every table
from app.config import get_settings
from app.database import Base
from app.models.sent_email import SentEmail
from app.models.user_auth import AppUser
from app.services import email_mirror, email_service

NOW = datetime(2026, 12, 18, 14, 0)


@pytest.fixture()
def factory():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    make = sessionmaker(bind=engine, expire_on_commit=False)
    db = make()
    db.add_all([AppUser(email="admin@example.test", display_name="Admin", role="owner", is_admin=True),
                AppUser(email="louis@example.test", display_name="Louis", role="friend")])
    db.commit()
    db.close()
    yield make
    engine.dispose()


def _member_email(token="Zx9_secret-Token") -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = "[Dive Analyser] Ton 107B a fait réagir maxime"
    message.set_content(f"Bravo : https://app.test/react#t={token}&d=4310&k=like")
    message.add_alternative(f'<a href="https://app.test/react#t={token}&amp;d=4310&amp;k=like">Bravo</a>'
                            f'<a href="https://app.test/claim#t={token}">Voir</a>', subtype="html")
    return message


def _record(factory, ok=True, when=NOW):
    email_mirror.record("club:reactions", 2, "Louis", _member_email(), ok, "" if ok else "SMTPDataError",
                        session_factory=factory)
    db = factory()
    latest = db.query(SentEmail).order_by(SentEmail.id.desc()).first()
    if latest is not None:
        latest.sent_at = when
    db.commit()
    db.close()


def test_the_stored_copy_cannot_act_for_the_member(factory):
    _record(factory)
    db = factory()
    row = db.query(SentEmail).one()
    assert (row.kind, row.user_id, row.to_name, row.ok) == ("club:reactions", 2, "Louis", True)
    copy = message_from_bytes(row.raw, policy=policy.default)
    body = copy.get_body(("html",)).get_content() + copy.get_body(("plain",)).get_content()
    assert "Zx9_secret-Token" not in body
    assert "react#t=copie-admin&amp;d=4310" in body and "claim#t=copie-admin" in body


def test_one_digest_an_hour_and_failures_without_waiting(factory):
    db = factory()
    assert email_mirror.due(db, NOW) == []
    _record(factory)
    assert len(email_mirror.due(db, NOW)) == 1  # the very first digest goes out
    sent = []
    send = lambda message, to: sent.append((message, to)) or (True, "")
    assert email_mirror.send_digest(db, NOW, "https://app.test", send) == 1
    assert [to for _m, to in sent] == ["admin@example.test"]
    assert db.query(SentEmail).one().raw is None  # carried: only the summary stays

    _record(factory, when=NOW + timedelta(minutes=20))
    assert email_mirror.due(db, NOW + timedelta(minutes=30)) == []  # within the hour
    assert len(email_mirror.due(db, NOW + timedelta(minutes=61))) == 1
    _record(factory, ok=False, when=NOW + timedelta(minutes=25))
    assert len(email_mirror.due(db, NOW + timedelta(minutes=30))) == 2  # a failure does not wait


def test_the_digest_lists_each_email_and_attaches_it_as_received(factory):
    _record(factory)
    _record(factory, ok=False)
    db = factory()
    message = email_mirror.render(email_mirror.due(db, NOW), "https://app.test")
    assert message["Subject"] == "[Dive Analyser] Copie admin · ⚠️ 1 échec(s) · 2 mails envoyés"
    text = message.get_body(("plain",)).get_content()
    assert "Louis : Réactions · 18/12 14:00 UTC · envoyé" in text and "ÉCHEC SMTPDataError" in text
    attached = [part for part in message.iter_attachments() if part.get_content_type() == "message/rfc822"]
    assert len(attached) == 2


def test_a_failed_digest_keeps_the_copies_for_the_next_pass(factory):
    _record(factory)
    db = factory()
    assert email_mirror.send_digest(db, NOW, "https://app.test", lambda m, to: (False, "SMTPError")) == 0
    assert db.query(SentEmail).one().raw is not None


def test_the_e2e_test_admin_never_gets_the_digest(factory):
    db = factory()
    db.add(AppUser(email="e2e-regression@local", display_name="e2e", role="owner", is_admin=True))
    db.commit()
    _record(factory)
    sent_to = []
    assert email_mirror.send_digest(factory(), NOW, "https://app.test",
                                    lambda m, to: sent_to.append(to) or (True, "")) == 1
    assert sent_to == ["admin@example.test"]


def test_a_digest_carries_a_bounded_batch_oldest_first(factory, monkeypatch):
    monkeypatch.setattr(email_mirror, "BATCH", 2)
    for minutes in (30, 20, 10):
        _record(factory, ok=False, when=NOW - timedelta(minutes=minutes))
    db = factory()
    assert email_mirror.send_digest(db, NOW, "https://app.test", lambda m, to: (True, "")) == 2
    left = db.query(SentEmail).filter(SentEmail.mirrored_at.is_(None)).all()
    assert [row.sent_at for row in left] == [NOW - timedelta(minutes=10)]


def test_recording_never_breaks_a_send(factory, monkeypatch):
    def broken():
        raise RuntimeError("database down")
    email_mirror.record("batch", 2, "Louis", _member_email(), True, session_factory=lambda: broken())  # no raise

    monkeypatch.setattr(email_service, "is_email_configured", lambda: True)
    monkeypatch.setattr(email_service, "_smtp_send", lambda msg, to, settings: (True, ""))
    recorded = []
    monkeypatch.setattr(email_mirror, "record", lambda *args, **kwargs: recorded.append(args))
    assert email_service.send_message(_member_email(), "louis@example.test") == (True, "")
    assert recorded == []  # not a member email: no copy
    assert email_service.send_message(_member_email(), "louis@example.test", mirror=("batch", 2, "Louis")) == (True, "")
    assert recorded[0][:3] == ("batch", 2, "Louis")


def test_off_means_no_copy(factory, monkeypatch):
    monkeypatch.setattr(get_settings(), "admin_email_mirror", "off")
    _record(factory)
    assert factory().query(SentEmail).count() == 0
