"""A dive's moment: the first of something, among the diver's recorded dives."""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # registers every table
from app.database import Base
from app.models.dive import Dive
from app.models.diver import Diver
from app.models.session import Session as TrainingSession
from app.services.dive_moments import moments

NOW = datetime(2026, 12, 16, 19)
SCORE = {"F": 0, "B": 1, "M": 2, "G": 3, "P": 4}


@pytest.fixture()
def db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    yield session
    session.close()
    engine.dispose()


def _world(db):
    training = TrainingSession(date=NOW.date())
    db.add(training)
    db.flush()
    divers = {name: Diver(display_name=name, canonical_name=name.lower()) for name in ("Lea", "New")}
    db.add_all(divers.values())
    db.flush()

    def dive(who, code, height, days_ago, perf="G", **extra):
        row = Dive(session_id=training.id, diver_id=divers[who].id, dive_code=code, height=height,
                   performance=perf, performance_numeric=SCORE[perf], visibility="public",
                   dive_datetime=NOW - timedelta(days=days_ago), **extra)
        db.add(row)
        db.flush()
        return row
    return dive


def test_firsts_and_why(db):
    dive = _world(db)
    dive("Lea", "101B", "1m", 200)  # where Lea's recorded history begins
    first = dive("Lea", "107B", "3m", 2)
    again = dive("Lea", "107B", "3m", 1)
    dive("Lea", "105B", "3m", 40, perf="F")
    success = dive("Lea", "105B", "3m", 3, perf="M")
    dive("Lea", "103B", "3m", 50, perf="G")
    perfect = dive("Lea", "103B", "3m", 4, perf="P")
    height = dive("Lea", "101A", "10m", 5, perf="B")
    synchro = dive("Lea", "5152B", "3m", 2, is_sync=True)
    warmup = dive("Lea", "100A", "1m", 2)
    db.commit()

    found = moments(db, [first, again, success, perfect, height, synchro, warmup])
    assert found == {
        first.id: {"kind": "first_dive", "dive_code": "107B", "height": "3m"},
        success.id: {"kind": "first_success", "dive_code": "105B", "height": "3m"},
        perfect.id: {"kind": "first_perfect", "dive_code": "103B", "height": "3m"},
        height.id: {"kind": "first_height", "dive_code": "101A", "height": "10m"},
    }


def test_a_warm_up_jump_does_not_take_a_first_height_away(db):
    dive = _world(db)
    dive("Lea", "101B", "1m", 200)
    dive("Lea", "100A", "5m", 10)  # a jump from 5 m first
    real = dive("Lea", "101B", "5m", 2)
    db.commit()
    assert moments(db, [real])[real.id]["kind"] == "first_height"


def test_no_first_without_history_or_after_an_earlier_private_dive(db):
    dive = _world(db)
    # New started recording 10 days ago: too soon to know what is a first.
    dive("New", "101B", "1m", 10)
    fresh = dive("New", "107B", "3m", 1)
    # Lea did a 109C in private before the public one.
    dive("Lea", "101B", "1m", 200)
    hidden = dive("Lea", "109C", "3m", 20)
    hidden.visibility = "private"
    shown = dive("Lea", "109C", "3m", 2)
    db.commit()
    assert moments(db, [fresh, shown]) == {}


def test_a_dive_recorded_at_the_same_time_as_a_first_perfect_is_not_one(db):
    dive = _world(db)
    dive("Lea", "101B", "1m", 200)
    dive("Lea", "103B", "3m", 50, perf="G")
    perfect = dive("Lea", "103B", "3m", 4, perf="P")
    twin = dive("Lea", "103B", "3m", 4, perf="B")  # same timestamp, imported together
    db.commit()
    assert moments(db, [perfect, twin]) == {
        perfect.id: {"kind": "first_perfect", "dive_code": "103B", "height": "3m"},
    }


def test_dives_sharing_a_timestamp_get_one_first(db):
    """A meet imported with one time for all its dives: the first one listed is the first."""
    dive = _world(db)
    dive("Lea", "101B", "1m", 200)
    one = dive("Lea", "101B", "10m", 4, perf="P")
    two = dive("Lea", "101B", "10m", 4, perf="P")
    db.commit()
    assert moments(db, [one, two]) == {one.id: {"kind": "first_height", "dive_code": "101B", "height": "10m"}}
