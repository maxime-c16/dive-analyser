"""The administrators' monthly recap: figures, timing, one send a month."""
from datetime import date, datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # registers every table
from app.database import Base
from app.models.dive import Dive
from app.models.dive_social import DiveLike, DiveReaction
from app.models.sent_email import SentEmail
from app.models.session import Session as TrainingSession
from app.models.user_auth import AppUser, UserSession
from app.services import admin_recap


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    engine.dispose()


def _club(db):
    admin = AppUser(email="admin@example.test", display_name="Admin", role="friend", is_admin=True,
                    created_at=datetime(2026, 1, 1), last_connected_at=datetime(2026, 11, 20))
    lea = AppUser(email="lea@example.test", display_name="Lea", role="friend",
                  created_at=datetime(2026, 11, 3), last_connected_at=datetime(2026, 11, 28))
    tom = AppUser(email="tom@example.test", display_name="Tom", role="friend",
                  created_at=datetime(2026, 5, 1), last_connected_at=datetime(2026, 9, 1))
    robot = AppUser(email="e2e@local", display_name="e2e", role="friend", created_at=datetime(2026, 11, 2))
    db.add_all([admin, lea, tom, robot])
    training = TrainingSession(date=date(2026, 11, 10))
    db.add(training)
    db.flush()
    dive = Dive(session_id=training.id, dive_code="107B", height="3m", performance="G", performance_numeric=3,
                dive_datetime=datetime(2026, 11, 10, 18), created_at=datetime(2026, 11, 11), video_uuid="v1")
    db.add(dive)
    db.flush()
    db.add_all([
        UserSession(user_id=lea.id, token_hash="a" * 64, created_at=datetime(2026, 11, 4, 9),
                    expires_at=datetime(2027, 1, 1)),
        UserSession(user_id=admin.id, token_hash="b" * 64, created_at=datetime(2026, 11, 20, 9),
                    expires_at=datetime(2027, 1, 1)),
        DiveLike(dive_id=dive.id, user_id=lea.id, created_at=datetime(2026, 11, 12)),
        DiveReaction(dive_id=dive.id, user_id=lea.id, kind="trou", created_at=datetime(2026, 11, 12)),
        DiveReaction(dive_id=dive.id, user_id=robot.id, kind="dix", created_at=datetime(2026, 11, 12)),
        # Lea got an email on the 10th and came back the next day.
        SentEmail(kind="club:reactions", user_id=lea.id, ok=True, sent_at=datetime(2026, 11, 10, 20)),
        UserSession(user_id=lea.id, token_hash="c" * 64, created_at=datetime(2026, 11, 11, 8),
                    expires_at=datetime(2027, 1, 1)),
        SentEmail(kind="club:vote", user_id=tom.id, ok=False, error="smtp", sent_at=datetime(2026, 11, 10, 20)),
    ])
    db.commit()
    return admin


def test_figures_count_members_not_the_test_account(db):
    _club(db)
    data = admin_recap.recap(db, date(2026, 11, 1))
    now = data["current"]
    assert now["members"]["accounts"] == 3 and now["members"]["new"] == 1
    assert now["members"]["active"] == 2
    assert sum(now["members"]["weekly_active"]) >= 2 and len(now["members"]["weekly_active"]) == 5
    assert now["members"]["dormant"] == ["Tom"]
    assert now["content"]["clips"] == 1
    assert now["social"]["reactions"] == {"count": 1, "people": 1, "top_share": 1.0}
    assert now["emails"]["by_kind"] == {"club": {"sent": 1, "failed": 1}}
    assert now["emails"]["returned_48h"] == 1.0
    assert data["previous"]["month"] == "2026-10-01"
    message = admin_recap.render(data, "https://club.example")
    text = message.get_body(("plain",)).get_content()
    assert "novembre 2026" in message["Subject"] and "Tom" in text and "admin?tab=recap&month=2026-11" in text


def test_sent_once_on_the_first_after_eight_paris_time(db):
    admin = _club(db)
    # 1 Dec 06:30 UTC is 07:30 in Paris: too early.
    assert admin_recap.due_month(db, datetime(2026, 12, 1, 6, 30)) is None
    assert admin_recap.due_month(db, datetime(2026, 12, 1, 7, 5)) == date(2026, 11, 1)
    deliveries = []
    sent = admin_recap.send(db, datetime(2026, 12, 1, 7, 5), "https://club.example",
                            lambda message, to: deliveries.append(to) or (True, ""))
    assert sent == 1 and deliveries == [admin.email]
    assert admin_recap.due_month(db, datetime(2026, 12, 1, 7, 20)) is None
    assert admin_recap.due_month(db, datetime(2026, 12, 18, 12)) is None
    # The recap is already "mirrored": the hourly admin copy does not carry it.
    from app.services import email_mirror
    assert admin_recap.KIND not in {row.kind for row in email_mirror.due(db, datetime(2026, 12, 1, 9))}


def test_a_failed_recap_is_retried_for_that_administrator_only(db):
    admin = _club(db)
    other = AppUser(email="other-admin@example.test", display_name="Other", role="friend", is_admin=True)
    db.add(other)
    db.commit()
    first = datetime(2026, 12, 1, 7, 5)
    deliveries = []

    def flaky(message, to):
        deliveries.append(to)
        return (to != other.email, "" if to != other.email else "smtp down")

    assert admin_recap.send(db, first, "https://club.example", flaky) == 1
    assert deliveries == [admin.email, other.email]
    # Next cron run: only the administrator whose send failed is owed it.
    assert admin_recap.due_month(db, datetime(2026, 12, 1, 8, 5)) == date(2026, 11, 1)
    deliveries.clear()
    assert admin_recap.send(db, datetime(2026, 12, 1, 8, 5), "https://club.example", flaky) == 0
    assert deliveries == [other.email]
    # After TRIES failures the month gives up on that address.
    admin_recap.send(db, datetime(2026, 12, 1, 9, 5), "https://club.example", flaky)
    assert admin_recap.due_month(db, datetime(2026, 12, 1, 10, 5)) is None


def test_the_e2e_test_admin_never_gets_the_recap(db):
    admin = _club(db)
    db.add(AppUser(email="e2e-admin@local", display_name="e2e", role="friend", is_admin=True))
    db.commit()
    deliveries = []
    admin_recap.send(db, datetime(2026, 12, 1, 7, 5), "https://club.example",
                     lambda message, to: deliveries.append(to) or (True, ""))
    assert deliveries == [admin.email]
    assert admin_recap.due_month(db, datetime(2026, 12, 1, 8, 5)) is None
