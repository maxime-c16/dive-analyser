"""Merging a diver's two profiles: everything moves, the old name keeps resolving."""
import os
from datetime import datetime

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # every table, for the foreign-key scan
from app.database import Base
from app.models.dive import Dive
from app.models.dive_sync_pair import DiveSyncPair
from app.models.session import Session as TrainingSession
from app.models.diver import Diver, DiverAlias
from app.models.technique_history import TechniqueTrack
from app.models.user_auth import AppUser, UserDiverAccess
from app.services import diver_merge
from app.services.diver_identity import resolve_diver


# Production runs PostgreSQL: set DIVER_MERGE_TEST_DATABASE_URL to an empty
# throwaway database to run the same tests there.
PG_URL = os.environ.get("DIVER_MERGE_TEST_DATABASE_URL")
_USED = ("app_users", "divers", "diver_aliases", "user_diver_access", "sessions", "dives",
         "dive_sync_pairs", "technique_tracks", "analytics_cache")


def _with_dependencies(names):
    tables, todo = {}, [Base.metadata.tables[name] for name in names]
    while todo:
        table = todo.pop()
        if table.name not in tables:
            tables[table.name] = table
            todo += [fk.column.table for fk in table.foreign_keys]
    return list(tables.values())


@pytest.fixture()
def db():
    if PG_URL:
        engine = create_engine(PG_URL)
        tables = _with_dependencies(_USED)
    else:
        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        tables = None
    Base.metadata.create_all(engine, tables=tables)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    yield session
    session.close()
    if PG_URL:
        Base.metadata.drop_all(engine, tables=tables)
    engine.dispose()


def _dive(db, diver_id, code="101B"):
    training = db.scalars(select(TrainingSession)).first()
    if training is None:
        training = TrainingSession(date=datetime(2026, 12, 16).date())
        db.add(training)
        db.flush()
    dive = Dive(session_id=training.id, dive_code=code, performance="G", performance_numeric=3, height="3m",
                dive_datetime=datetime(2026, 12, 16, 19, 18), diver_id=diver_id)
    db.add(dive)
    db.flush()
    return dive


def _pair(db, dive, first, second):
    db.add(DiveSyncPair(dive_id=dive.id, first_diver_id=first, second_diver_id=second, source="reviewed",
                        complete=True, caption_sha256="a" * 64, latest_caption_sha256="a" * 64))


@pytest.fixture()
def louis(db):
    """One account owning the old label profile (with dives) and its signup profile."""
    user = AppUser(email="l@example.test", display_name="Louis", role="friend")
    primary = Diver(display_name="Maxime", canonical_name="maxime", is_primary_user=True)
    old = Diver(display_name="LOUIS", canonical_name="louis")
    signup = Diver(display_name="Louis", canonical_name="member-23-abc")
    db.add_all([user, primary, old, signup])
    db.flush()
    db.add_all([UserDiverAccess(user_id=user.id, diver_id=old.id, access_kind="OWNER"),
                UserDiverAccess(user_id=user.id, diver_id=signup.id, access_kind="OWNER"),
                DiverAlias(diver_id=old.id, alias="Loulou", canonical_alias="loulou")])
    for code in ("107C", "107B", "105B"):
        _dive(db, old.id, code)
    _dive(db, signup.id, "101A")
    _pair(db, _dive(db, primary.id, "5231D"), primary.id, old.id)
    db.add(TechniqueTrack(diver_id=old.id, name="entrées"))
    db.commit()
    return user.id, primary.id, old.id, signup.id


def test_merge_moves_everything_onto_the_signup_profile(db, louis):
    user_id, primary_id, old_id, signup_id = louis
    report = diver_merge.merge(db, keep_id=signup_id, drop_id=old_id)
    db.commit()
    assert db.get(Diver, old_id) is None
    assert sorted(db.scalars(select(Dive.dive_code).where(Dive.diver_id == signup_id))) == ["101A", "105B", "107B", "107C"]
    assert db.scalars(select(DiveSyncPair.second_diver_id)).one() == signup_id
    assert db.scalars(select(TechniqueTrack.diver_id)).one() == signup_id
    # The account keeps one binding, not two.
    assert db.scalars(select(UserDiverAccess.diver_id).where(UserDiverAccess.user_id == user_id)).all() == [signup_id]
    assert report.removed_duplicates["user_diver_access"] == 1
    assert report.moved["dives.diver_id"] == 3
    # Captions and imports that still say "LOUIS" (or the old alias) land on the kept profile.
    assert report.aliases_added == ["louis"]
    assert resolve_diver(db, "LOUIS", create=False).id == signup_id
    assert resolve_diver(db, "Loulou", create=False).id == signup_id
    assert db.get(Diver, signup_id).display_name == "Louis"


def test_a_dry_run_changes_nothing(db, louis):
    _, _, old_id, signup_id = louis
    diver_merge.merge(db, keep_id=signup_id, drop_id=old_id)
    db.rollback()
    db.expire_all()
    assert db.get(Diver, old_id) is not None
    assert db.scalars(select(Dive.id).where(Dive.diver_id == old_id)).all()


def test_profiles_of_two_different_accounts_are_never_merged(db, louis):
    _, _, old_id, _ = louis
    other_user = AppUser(email="m@example.test", display_name="Mat", role="friend")
    mat = Diver(display_name="Mat", canonical_name="mat")
    db.add_all([other_user, mat])
    db.flush()
    db.add(UserDiverAccess(user_id=other_user.id, diver_id=mat.id, access_kind="OWNER"))
    db.commit()
    with pytest.raises(diver_merge.MergeRefused, match="different accounts"):
        diver_merge.merge(db, keep_id=mat.id, drop_id=old_id)


def test_the_primary_diver_is_never_dropped(db, louis):
    _, primary_id, _, signup_id = louis
    with pytest.raises(diver_merge.MergeRefused, match="primary"):
        diver_merge.merge(db, keep_id=signup_id, drop_id=primary_id)


def test_a_synchro_pair_naming_both_profiles_is_refused(db, louis):
    _, _, old_id, signup_id = louis
    _pair(db, _dive(db, old_id, "5132D"), old_id, signup_id)
    db.commit()
    with pytest.raises(diver_merge.MergeRefused, match="dive_sync_pairs"):
        diver_merge.merge(db, keep_id=signup_id, drop_id=old_id)


def test_the_same_track_on_both_profiles_is_refused(db, louis):
    _, _, old_id, signup_id = louis
    db.add(TechniqueTrack(diver_id=signup_id, name="entrées"))
    db.commit()
    with pytest.raises(diver_merge.MergeRefused, match="technique_tracks"):
        diver_merge.merge(db, keep_id=signup_id, drop_id=old_id)


def test_a_name_already_aliased_to_another_diver_is_refused(db, louis):
    _, primary_id, old_id, signup_id = louis
    db.add(DiverAlias(diver_id=primary_id, alias="Louis", canonical_alias="louis"))
    db.commit()
    with pytest.raises(diver_merge.MergeRefused, match="already an alias of diver"):
        diver_merge.merge(db, keep_id=signup_id, drop_id=old_id)


def test_accounts_with_several_divers_are_listed(db, louis):
    user_id, _, old_id, signup_id = louis
    assert diver_merge.accounts_with_several_divers(db) == {user_id: sorted([old_id, signup_id])}
