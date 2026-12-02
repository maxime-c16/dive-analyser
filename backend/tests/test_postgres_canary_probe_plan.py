"""Canary cache probe uses the playback lookup index on PostgreSQL.

Seeds deep refresh history, then EXPLAINs the exact per-(asset, rendition)
top-one probe the batched canary listing runs: the plan must ride
``ix_media_cache_playback_lookup`` as a bounded index scan with no sort node,
so per-UUID work does not grow with refresh history. Runs only with a
disposable ``calendar_test_*`` PostgreSQL (``ci/postgres.sh``).
"""

import os
from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

REPO_ROOT = None
PG_URL = os.environ.get("CALENDAR_TEST_DATABASE_URL")

pytestmark = pytest.mark.skipif(not PG_URL, reason="PostgreSQL index plan needs CALENDAR_TEST_DATABASE_URL")


def _engine(**kwargs):
    assert PG_URL, "CALENDAR_TEST_DATABASE_URL is required"
    url = make_url(PG_URL)
    assert url.get_backend_name() == "postgresql", "PostgreSQL only"
    assert (url.database or "").startswith("calendar_test_"), (
        "Disposable calendar_test_* database required — refusing anything else"
    )
    return create_engine(url.set(drivername="postgresql+psycopg2"), **kwargs)


def _schema_name():
    from uuid import uuid4

    return f"canary_probe_{uuid4().hex[:12]}"


def test_top_one_probe_rides_playback_lookup_index():
    from app.api.v1 import media_playback as playback
    from app.database import Base
    from app.models.media import MediaCacheEntry
    from app.models.photos_asset import PhotosAsset

    schema = _schema_name()
    admin = _engine()
    with admin.begin() as conn:
        conn.exec_driver_sql(f'CREATE SCHEMA "{schema}"')
    engine = _engine(connect_args={"options": f"-csearch_path={schema}"})
    try:
        Base.metadata.create_all(engine, tables=[PhotosAsset.__table__, MediaCacheEntry.__table__])
        maker = sessionmaker(bind=engine)
        db = maker()
        try:
            asset = PhotosAsset(video_uuid="plan-probe-video")
            db.add(asset)
            db.flush()
            base = datetime(2023, 6, 1)
            # Deep history across renditions and generations: the probe must
            # still resolve as a single bounded index lookup. Enough rows (and
            # fresh stats, like autovacuum keeps in prod) that the planner can
            # tell the sort from the index scan apart.
            rows = []
            for gen in range(2000):
                rendition = ("original", "proxy_720p", "proxy_360p", "poster", "animated")[gen % 5]
                rows.append(MediaCacheEntry(
                    photos_asset_id=asset.id, media_key=f"plan-{gen:04d}",
                    rendition=rendition, status="ready" if gen % 11 else "failed",
                    storage_path=f"/tmp/plan-{gen}.mp4", size_bytes=17,
                    created_at=base + timedelta(minutes=gen)))
            db.add_all(rows)
            db.commit()
            db.execute(text("ANALYZE media_cache_entries"))

            probe = playback._cache_top1_probe(asset.id, "original")
            stmt = select(probe.label("u0"))
            compiled = stmt.compile(dialect=postgresql.dialect(),
                                    compile_kwargs={"literal_binds": True})
            plan_rows = db.execute(text(f"EXPLAIN (COSTS OFF) {compiled}")).scalars().all()
            plan = "\n".join(plan_rows)
            assert "ix_media_cache_playback_lookup" in plan, plan
            assert "Index Only Scan" in plan or "Index Scan" in plan, plan
            assert "Sort" not in plan, plan
            assert "Seq Scan" not in plan, plan
        finally:
            db.close()
    finally:
        engine.dispose()
        with admin.begin() as conn:
            conn.exec_driver_sql(f'DROP SCHEMA "{schema}" CASCADE')
        admin.dispose()
