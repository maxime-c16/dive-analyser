"""Verify migration replay and cross-tab reset exclusion in a disposable schema."""
import os
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.models.reels import ReelVisit
from app.services import reels


@pytest.mark.skipif(not os.environ.get("CALENDAR_TEST_DATABASE_URL"), reason="Disposable PostgreSQL required")
def test_new_ranking_waits_for_reset_even_when_there_are_no_visits():
    url = make_url(os.environ["CALENDAR_TEST_DATABASE_URL"])
    assert url.get_backend_name() == "postgresql" and (url.database or "").startswith("calendar_test_")
    schema = "test_reels_" + uuid4().hex
    engine = create_engine(url.set(drivername="postgresql+psycopg2"),
                           connect_args={"options": f"-csearch_path={schema}"})
    migration = (Path(__file__).parents[1] / "migrations/add_reels.sql").read_text()
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f"CREATE SCHEMA {schema}"))
            conn.execute(text("CREATE TABLE app_users (id integer primary key)"))
            conn.execute(text("CREATE TABLE dives (id integer primary key)"))
            conn.execute(text("INSERT INTO app_users VALUES (1)"))
            for _ in range(2):
                conn.exec_driver_sql(migration)

        with Session(engine) as resetter, Session(engine) as tab:
            reels.reset(resetter, 1)
            tab.execute(text("SET LOCAL lock_timeout = '300ms'"))
            with pytest.raises(OperationalError) as locked:
                reels.page(tab, SimpleNamespace(id=1), None, 5, datetime.utcnow())
            assert locked.value.orig.pgcode == "55P03"
            assert "pg_advisory_xact_lock" in locked.value.statement
            tab.rollback()
            # Unrelated members remain independent.
            reels._lock_viewer(tab, 2)
            resetter.commit()
            reels._lock_viewer(tab, 1)
            assert tab.query(ReelVisit).count() == 0
    finally:
        with engine.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        engine.dispose()
