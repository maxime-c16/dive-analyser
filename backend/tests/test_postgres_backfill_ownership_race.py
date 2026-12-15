"""Backfill ownership race on real PostgreSQL (disposable calendar_test_* only).

Wired into the CI ``postgres`` tier (``ci/postgres.sh``). Proves what SQLite
cannot (row locks are ignored there):

- the backfill apply takes the SAME Diver-row lock ownership writers take
  (``admin_users.unbind_diver`` locks it before removing an OWNER binding):
  while another transaction holds that lock, apply blocks on it instead of
  publishing (lock_timeout turns the wait into an error);
- when the revocation wins first (binding gone before apply), the recheck
  under the diver lock classifies the dive as "no active owner" and the dive
  stays private with no journal or review-exclusion row.

No prod DB: refuses anything but ``calendar_test_*``.
"""

import importlib.util
import json
import os
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.models.diver import Diver

REPO_ROOT = Path(__file__).resolve().parents[2]
PG_URL = os.environ.get("CALENDAR_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(not PG_URL, reason="Disposable PostgreSQL required")

SCRIPT = REPO_ROOT / "backend" / "scripts" / "backfill_library_sharing.py"


def _engine(**kwargs):
    assert PG_URL, "CALENDAR_TEST_DATABASE_URL is required"
    url = make_url(PG_URL)
    assert url.get_backend_name() == "postgresql", "PostgreSQL only"
    assert (url.database or "").startswith("calendar_test_"), (
        "Disposable calendar_test_* database required — refusing anything else"
    )
    return create_engine(url.set(drivername="postgresql+psycopg2"), **kwargs)


def _load_script():
    spec = importlib.util.spec_from_file_location("backfill_library_sharing", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture()
def pg_schema():
    from uuid import uuid4

    from app.database import Base
    from app.models.dive import Dive
    from app.models.diver import Diver
    from app.models.matchmaking import ReviewExclusion
    from app.models.migration_log import MigrationLog
    from app.models.photos_asset import PhotosAsset
    from app.models.session import Session as TrainingSession
    from app.models.user_auth import AppUser, UserDiverAccess

    schema = f"backfill_race_{uuid4().hex[:12]}"
    admin_engine = _engine()
    with admin_engine.begin() as conn:
        conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    engine = _engine(connect_args={"options": f"-csearch_path={schema}"})
    # Only the tables the backfill touches: full create_all trips over
    # unrelated tables needing extensions (e.g. pgcrypto UUID defaults), and
    # the shared database may carry migrated table shapes.
    Base.metadata.create_all(engine, tables=[
        TrainingSession.__table__,
        Diver.__table__,
        AppUser.__table__,
        PhotosAsset.__table__,
        MigrationLog.__table__,
        UserDiverAccess.__table__,
        Dive.__table__,
        ReviewExclusion.__table__,
    ])
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE IF NOT EXISTS dive_library_backfill ("
            "dive_id INTEGER PRIMARY KEY REFERENCES dives(id) ON DELETE CASCADE, "
            "applied_at TIMESTAMP NOT NULL, rolled_back_at TIMESTAMP)"
        ))
    yield engine, schema
    with admin_engine.begin() as conn:
        conn.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
    engine.dispose()
    admin_engine.dispose()


def _seed_candidate(db, tag, day, *, sharing=True):
    from app.models.dive import Dive
    from app.models.diver import Diver
    from app.models.session import Session as TrainingSession
    from app.models.user_auth import AppUser, UserDiverAccess

    moment = datetime(2020, 1, day, 12, 0, 0)
    training = TrainingSession(date=moment.date(), notes=f"seed-{tag}")
    db.add(training)
    db.flush()
    owner = AppUser(email=f"owner-{tag}@example.test", display_name=f"owner-{tag}", role="friend",
                    library_sharing_enabled=sharing)
    db.add(owner)
    db.flush()
    diver = Diver(display_name=f"owner-{tag}", canonical_name=f"owner-{tag}")
    db.add(diver)
    db.flush()
    db.add(UserDiverAccess(user_id=owner.id, diver_id=diver.id, access_kind="OWNER"))
    dive = Dive(session_id=training.id, dive_code="101B", performance="G", performance_numeric=3,
                height="3m", dive_datetime=moment, diver_id=diver.id,
                visibility="private", video_uuid=f"race-video-{tag}", is_lineup=False,
                created_at=moment)
    db.add(dive)
    db.commit()
    # Plain scalars: the seeding session is closed by the caller.
    return owner.id, diver.id, dive.id, dive.updated_at


def _manifest(tmp_path, dive_id, diver_id, video_uuid, updated_at):
    manifest = tmp_path / "candidates.jsonl"
    with manifest.open("w", encoding="utf-8") as stream:
        stream.write(json.dumps({"before": datetime(2026, 1, 1).isoformat()}) + "\n")
        stream.write(json.dumps({
            "id": dive_id, "diver_id": diver_id, "video_uuid": video_uuid,
            "updated_at": updated_at.isoformat() if updated_at else None,
        }) + "\n")
    return manifest


def test_apply_blocks_on_diver_lock_held_by_ownership_writer(pg_schema, tmp_path, monkeypatch):
    pg_schema, schema = pg_schema
    """The reported race, made deterministic: hold the diver lock (as an
    in-flight unbind would), then apply must wait on that same lock instead
    of publishing past the ownership change."""
    from app.models.dive import Dive
    from app.models.matchmaking import ReviewExclusion
    from app.models.user_auth import UserDiverAccess

    module = _load_script()
    maker = sessionmaker(bind=pg_schema)
    db = maker()
    _, diver_id, dive_id, updated_at = _seed_candidate(db, "lock", 5)
    manifest = _manifest(tmp_path, dive_id, diver_id, "race-video-lock", updated_at)
    db.close()

    # T2 holds the Diver row lock exactly like unbind_diver does.
    holder = maker()
    holder.execute(
        select(Diver.id).where(Diver.id == diver_id).with_for_update()
    ).all()

    timeout_engine = _engine(connect_args={"options": f"-c lock_timeout=2000 -csearch_path={schema}"})
    monkeypatch.setattr(module, "SessionLocal", sessionmaker(bind=timeout_engine))
    try:
        with pytest.raises(OperationalError) as excinfo:
            module.apply(manifest)
        assert "55P03" in str(getattr(excinfo.value.orig, "pgcode", "") or "") or "lock timeout" in str(excinfo.value).lower()
    finally:
        holder.rollback()
        holder.close()
        timeout_engine.dispose()

    # Nothing was published by the timed-out attempt.
    check = maker()
    try:
        assert check.get(Dive, dive_id).visibility == "private"
        assert check.query(ReviewExclusion).filter_by(dive_id=dive_id).one_or_none() is None
        assert check.execute(text("SELECT COUNT(*) FROM dive_library_backfill")).scalar() == 0
    finally:
        check.close()

    # Once the lock is free, the same manifest publishes normally.
    monkeypatch.setattr(module, "SessionLocal", sessionmaker(bind=pg_schema))
    counts = dict(module.apply(manifest))
    assert counts.get("shared") == 1
    verify = maker()
    try:
        assert verify.get(Dive, dive_id).visibility == "public"
        assert verify.query(ReviewExclusion).filter_by(dive_id=dive_id).one().excluded is True
    finally:
        verify.close()


def test_apply_skips_dive_whose_last_owner_was_revoked(pg_schema, tmp_path, monkeypatch):
    pg_schema, schema = pg_schema
    """The other serialization order: revocation commits first, so the
    recheck under the diver lock must classify "no active owner" and leave
    the dive private with no journal or exclusion row."""
    from app.models.dive import Dive
    from app.models.matchmaking import ReviewExclusion
    from app.models.user_auth import UserDiverAccess

    module = _load_script()
    monkeypatch.setattr(module, "SessionLocal", sessionmaker(bind=pg_schema))
    maker = sessionmaker(bind=pg_schema)
    db = maker()
    owner_id, diver_id, dive_id, updated_at = _seed_candidate(db, "revoked", 6)
    manifest = _manifest(tmp_path, dive_id, diver_id, "race-video-revoked", updated_at)
    # Same lock-then-delete order as unbind_diver, committed before apply.
    db.query(Diver).filter_by(id=diver_id).with_for_update().first()
    db.query(UserDiverAccess).filter_by(user_id=owner_id, diver_id=diver_id, access_kind="OWNER").delete()
    db.commit()
    db.close()

    counts = dict(module.apply(manifest))
    assert counts.get("no active owner") == 1
    assert counts.get("shared", 0) == 0
    check = maker()
    try:
        assert check.get(Dive, dive_id).visibility == "private"
        assert check.query(ReviewExclusion).filter_by(dive_id=dive_id).one_or_none() is None
        assert check.execute(text("SELECT COUNT(*) FROM dive_library_backfill")).scalar() == 0
    finally:
        check.close()


def test_apply_and_unbind_interleaved_never_leaves_ownerless_public_dive(pg_schema, tmp_path, monkeypatch):
    pg_schema, schema = pg_schema
    """The actual unbind/backfill interleaving, raced with a barrier.

    Both sides take the Diver-row lock first (backfill before its dive/user
    locks and recheck, unbind before deleting the binding), so PostgreSQL
    serializes them instead of deadlocking: either the backfill publishes
    first and the unbind then privatizes (last owner gone), or the unbind
    wins and the backfill rechecks to "no active owner". The assertion holds
    in every order, so the test cannot flake on timing — only a lock-order
    cycle (40P01) or an ownerless public dive fails it.
    """
    import threading

    from app.models.dive import Dive
    from app.models.matchmaking import ReviewExclusion
    from app.models.user_auth import UserDiverAccess
    from app.services.dive_access import privatize_diver_public_dives_on_last_owner_removed

    module = _load_script()
    monkeypatch.setattr(module, "SessionLocal", sessionmaker(bind=pg_schema))

    for tag, day in (("race-a", 11), ("race-b", 12), ("race-c", 13)):
        maker = sessionmaker(bind=pg_schema)
        db = maker()
        owner_id, diver_id, dive_id, updated_at = _seed_candidate(db, tag, day)
        outdir = tmp_path / tag
        outdir.mkdir(exist_ok=True)
        manifest = _manifest(outdir, dive_id, diver_id, f"race-video-{tag}", updated_at)
        db.close()

        barrier = threading.Barrier(2)
        errors: list = []

        def run_apply(barrier=barrier, manifest=manifest, errors=errors):
            try:
                barrier.wait(timeout=30)
                module.apply(manifest)
            except Exception as exc:  # re-raised below
                errors.append(exc)

        def run_unbind(barrier=barrier, errors=errors, owner_id=owner_id, diver_id=diver_id, maker=maker):
            session = maker()
            try:
                barrier.wait(timeout=30)
                session.query(Diver).filter_by(id=diver_id).with_for_update().first()
                session.query(UserDiverAccess).filter_by(
                    user_id=owner_id, diver_id=diver_id, access_kind="OWNER").delete()
                session.flush()
                privatize_diver_public_dives_on_last_owner_removed(session, diver_id)
                session.commit()
            except Exception as exc:  # re-raised below
                session.rollback()
                errors.append(exc)
            finally:
                session.close()

        first, second = threading.Thread(target=run_apply), threading.Thread(target=run_unbind)
        first.start()
        second.start()
        first.join(timeout=90)
        second.join(timeout=90)
        assert not first.is_alive() and not second.is_alive(), "worker thread hung"
        deadlocks = [e for e in errors if "40P01" in str(getattr(getattr(e, "orig", None), "pgcode", "") or "") or "deadlock" in str(e).lower()]
        assert not deadlocks, f"lock-order cycle aborted a transaction: {deadlocks!r}"
        assert not errors, f"worker failed: {errors!r}"

        check = maker()
        try:
            visibility = check.get(Dive, dive_id).visibility
            owners = check.query(UserDiverAccess).filter_by(diver_id=diver_id, access_kind="OWNER").count()
            assert not (visibility == "public" and owners == 0), (
                f"ownerless public dive {dive_id}: the backfill/unbind race leaked it")
        finally:
            check.close()


def test_plan_orders_newest_first_and_can_reapply_rolled_back_dives(pg_schema, tmp_path, monkeypatch):
    engine, _ = pg_schema
    module = _load_script()
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(module, "SessionLocal", factory)
    monkeypatch.setattr(module, "BATCH_SIZE", 1)
    with factory() as db:
        _, _, recent, _ = _seed_candidate(db, "recent", 6)
        _, _, older, _ = _seed_candidate(db, "older", 5)

    before = datetime(2026, 1, 1)
    first = tmp_path / "first.jsonl"
    assert module.plan(before, first)["candidate"] == 2
    assert [json.loads(row)["id"] for row in first.read_text().splitlines()[1:]] == [recent, older]
    assert module.apply(first)["shared"] == 2
    assert module.rollback()["restored"] == 2

    revised = tmp_path / "revised.jsonl"
    assert module.plan(before, revised)["candidate"] == 2
    assert module.apply(revised)["shared"] == 2
    assert module.rollback()["restored"] == 2
