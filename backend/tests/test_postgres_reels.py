"""Verify migration replay, cross-tab reset exclusion and bounded For You
reads in disposable schemas (synthetic data only)."""
import atexit
import fcntl
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, OperationalError
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.models.dive import Dive
from app.models.reels import ReelVisit
from app.models.user_auth import AppUser
from app.services import reels, reels_context, reels_ranking

pytestmark = pytest.mark.skipif(not os.environ.get("CALENDAR_TEST_DATABASE_URL"),
                                reason="Disposable PostgreSQL required")
MIGRATIONS = Path(__file__).parents[1] / "migrations"


def _url():
    url = make_url(os.environ["CALENDAR_TEST_DATABASE_URL"])
    assert url.get_backend_name() == "postgresql" and (url.database or "").startswith("calendar_test_")
    return url.set(drivername="postgresql+psycopg2")


def test_new_ranking_waits_for_reset_even_when_there_are_no_visits():
    url = _url()
    schema = "test_reels_" + uuid4().hex
    engine = create_engine(url, connect_args={"options": f"-csearch_path={schema}"})
    migration = (MIGRATIONS / "add_reels.sql").read_text()
    try:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.execute(text(f"CREATE SCHEMA {schema}"))
            conn.execute(text("CREATE TABLE app_users (id integer primary key)"))
            conn.execute(text("CREATE TABLE dives (id integer primary key)"))
            conn.execute(text("INSERT INTO app_users VALUES (1)"))
            for _ in range(2):
                conn.exec_driver_sql(migration)
        _startup(engine)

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


# --- Bounded reads ---------------------------------------------------------------

N = 40_000
NOW = datetime(2026, 12, 16, 12)
# One page may read the exploration sample (8 x 64 IDs) and recheck what the
# visit served; no step may touch a share of the catalogue.
NODE_ROWS = 1_000


def _apply(engine, name, passes=2):
    sql = "\n".join(line for line in (MIGRATIONS / name).read_text().splitlines() if not line.startswith("--"))
    statements = [s for s in sql.split(";") if s.strip()]
    for _ in range(passes):
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            if name == "add_reels.sql":
                conn.exec_driver_sql((MIGRATIONS / name).read_text())
            else:  # psql -f sends each statement on its own, outside a transaction
                for statement in statements:
                    conn.exec_driver_sql(statement)


def _repeat(conn, table, first, varying):
    """Insert ``first``, then N - 1 copies of it with the ``varying`` SQL expressions of i."""
    conn.execute(table.insert(), [first])
    columns = [c.name for c in table.columns if c.name != "id" or "id" in varying]
    values = ", ".join(f"{varying[c]}" if c in varying else f't."{c}"' for c in columns)
    sql = (f"INSERT INTO {table.name} ({', '.join(chr(34) + c + chr(34) for c in columns)}) "
           f"SELECT {values} FROM {table.name} t, generate_series(2, {N}) i ORDER BY i")
    inserted = conn.execute(text(sql), {"now": NOW} if ":now" in sql else {})
    assert inserted.rowcount == N - 1


# Building the catalogue takes seconds and every test starts from the same one:
# build it once, then hand each test its own copy of the whole database (tables,
# indexes and planner statistics). The name is chosen at import, so the forked
# workers of ci/pytest_fork.py share one template.
TEMPLATE = "calendar_test_reels_" + uuid4().hex
SCHEMA = "test_reels_scan"


def _admin():
    return create_engine(_url(), isolation_level="AUTOCOMMIT", poolclass=NullPool)


def _drop_template():
    if TEMPLATE_READY.exists():
        TEMPLATE_READY.unlink()
        TEMPLATE_READY.with_suffix(".lock").unlink(missing_ok=True)
        with _admin().connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {TEMPLATE} WITH (FORCE)"))


TEMPLATE_READY = Path(tempfile.gettempdir()) / f"{TEMPLATE}.ready"
atexit.register(_drop_template)  # workers leave through os._exit: only the parent runs it


@pytest.fixture
def catalogue():
    own = f"{TEMPLATE}_{uuid4().hex[:8]}"
    with open(TEMPLATE_READY.with_suffix(".lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not TEMPLATE_READY.exists():
            with _admin().connect() as conn:
                conn.execute(text(f"DROP DATABASE IF EXISTS {TEMPLATE} WITH (FORCE)"))
                conn.execute(text(f"CREATE DATABASE {TEMPLATE}"))
            _build_catalogue()
            TEMPLATE_READY.touch()
    with _admin().connect() as conn:
        conn.execute(text(f"CREATE DATABASE {own} TEMPLATE {TEMPLATE}"))
    engine = create_engine(_url().set(database=own), connect_args={"options": f"-csearch_path={SCHEMA}"})
    try:
        yield engine
    finally:
        engine.dispose()
        with _admin().connect() as conn:
            conn.execute(text(f"DROP DATABASE IF EXISTS {own} WITH (FORCE)"))


def _build_catalogue():
    from app.database import Base
    import app.models  # registers every mapped table
    from app.models.dive import Dive
    from app.models.diver import Diver
    from app.models.media import MediaCacheEntry
    from app.models.photos_asset import PhotosAsset
    from app.models.session import Session as TrainingSession
    from app.models.user_auth import AppUser

    engine = create_engine(_url().set(database=TEMPLATE), connect_args={"options": f"-csearch_path={SCHEMA}"})
    try:
        with engine.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA {SCHEMA}"))
        tables = {Base.metadata.tables[t] for t in ("dives", "media_cache_entries", "media_revisions",
                                                    "dive_sync_pairs", "dive_likes", "dive_comments", "dive_reactions",
                                                    "session_votes", "user_diver_access")}
        while True:
            grown = tables | {fk.column.table for t in tables for fk in t.foreign_keys}
            if grown == tables:
                break
            tables = grown
        Base.metadata.create_all(engine, tables=[t for t in tables if not t.name.startswith("reel_")])
        # Documented order, then a replay of both files in that order.
        with pytest.raises(DBAPIError) as wrapped:  # inside a transaction block
            with engine.begin() as conn:
                conn.exec_driver_sql((MIGRATIONS / "add_reels_listing_indexes.sql").read_text())
        assert wrapped.value.orig.pgcode == "25001"
        for _ in range(2):
            _apply(engine, "add_reels.sql")
            _apply(engine, "add_reels_listing_indexes.sql")
            _apply(engine, "add_reels_smack_index.sql")
            _apply(engine, "add_dive_moments_indexes.sql")
            _startup(engine)
        with engine.connect() as conn:
            valid = dict(conn.execute(text(
                "SELECT c.relname, i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE i.indrelid = 'dives'::regclass AND c.relname LIKE 'ix_dives_reels_%'")).all())
        assert valid == {"ix_dives_reels_recent": True, "ix_dives_reels_arrivals": True,
                         "ix_dives_reels_smacks": True}
        with engine.connect() as conn:
            valid = dict(conn.execute(text(
                "SELECT c.relname, i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE i.indrelid = 'dive_sync_pairs'::regclass AND c.relname LIKE 'ix_dive_sync_pairs_%'")).all())
        assert valid == {"ix_dive_sync_pairs_reviewed_first": True, "ix_dive_sync_pairs_reviewed_second": True}

        with engine.connect() as conn:
            valid = dict(conn.execute(text(
                "SELECT c.relname, i.indisvalid FROM pg_index i JOIN pg_class c ON c.oid = i.indexrelid "
                "WHERE c.relname IN ('ix_dive_likes_reels_viewer', 'ix_dive_comments_reels_viewer', "
                "'ix_session_votes_reels_viewer') AND c.relnamespace = current_schema()::regnamespace")).all())
        assert valid == {
            "ix_dive_likes_reels_viewer": True,
            "ix_dive_comments_reels_viewer": True,
            "ix_session_votes_reels_viewer": True,
        }

        with Session(engine) as db:
            db.add(AppUser(id=1, email="viewer@example.test", display_name="Viewer", role="friend"))
            db.add_all(Diver(id=g, display_name=f"D{g}", canonical_name=f"d{g}") for g in range(1, 201))
            db.add_all(TrainingSession(id=g, date=(NOW - timedelta(days=g)).date()) for g in range(1, 401))
            db.flush()
            conn = db.connection()
            # Row 1 goes through the models; PostgreSQL then repeats it for i = 2..N
            # with the per-clip expressions, so every other column keeps its default.
            _repeat(conn, PhotosAsset.__table__, dict(id=1, video_uuid="v1"), dict(id="i", video_uuid="'v' || i"))
            # IDs run against time; a few private and lineup clips are never listed.
            _repeat(conn, Dive.__table__, dict(
                id=7919 % N + 1, session_id=2, diver_id=2, dive_code="101B",
                height="3m", performance="G", performance_numeric=3,
                dive_datetime=NOW - (N - 1) * timedelta(minutes=5),
                history_occurred_at=NOW - (N - 1) * timedelta(minutes=5),
                visibility="public", is_lineup=False,
                video_uuid="v1", photos_asset_id=1, synced_at=NOW - (N - 1) * timedelta(minutes=4),
            ), dict(
                id=f"(i::bigint * 7919) % {N} + 1", session_id="1 + i % 400", diver_id="1 + i % 200",
                dive_datetime=f"CAST(:now AS timestamp) - ({N} - i) * interval '5 minutes'",
                history_occurred_at=f"CAST(:now AS timestamp) - ({N} - i) * interval '5 minutes'",
                visibility="CASE WHEN i % 13 = 0 THEN 'private' ELSE 'public' END", is_lineup="i % 17 = 0",
                video_uuid="'v' || i", photos_asset_id="i",
                synced_at=f"CAST(:now AS timestamp) - ({N} - i) * interval '4 minutes'",
            ))
            _repeat(conn, MediaCacheEntry.__table__, dict(
                photos_asset_id=1, media_key="k1", rendition="proxy_720p", storage_path="/dev/null",
                size_bytes=17, content_type="video/mp4", status="ready"),
                dict(photos_asset_id="i", media_key="'k' || i"))
            db.commit()
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql("VACUUM ANALYZE")
    finally:
        engine.dispose()


def _page(engine, db, cursor, limit, explain=False):
    statements = []
    listener = lambda conn, cur, sql, params, *rest: statements.append((sql, params))
    event.listen(engine, "before_cursor_execute", listener)
    try:
        rows, cursor = reels.page(db, SimpleNamespace(id=1), cursor, limit, NOW)
    finally:
        event.remove(engine, "before_cursor_execute", listener)
    plans = []
    if explain:
        for sql, params in statements:
            if sql.lstrip().startswith("SELECT") and "FROM dives" in sql:
                plans.append(db.connection().exec_driver_sql(
                    "EXPLAIN (ANALYZE, FORMAT JSON) " + sql, params).scalar()[0]["Plan"])
    db.commit()
    return [dive.id for dive, _ in rows], cursor, plans


def _startup(engine):
    """What init_db does on deploy: create reel_watches and its copy state if missing."""
    from app.database import Base
    from app.models.reels import ReelWatch, ReelWatchBackfill
    Base.metadata.create_all(engine, tables=[ReelWatchBackfill.__table__, ReelWatch.__table__])


def _redeploy(engine):
    """Recreate reel_watches over impressions inserted directly, as the first
    deploy does over existing history."""
    with engine.begin() as conn:
        conn.exec_driver_sql("DROP TABLE reel_watches, reel_watch_backfill")
    _startup(engine)


def _copy(engine, visits=reels.BACKFILL_VISITS, impressions=reels.BACKFILL_IMPRESSIONS):
    """One batch, as the route runs it after a first page's commit."""
    with Session(engine) as db:
        reels.copy_watches(db, NOW, visits, impressions)


def _copy_all(engine, visits=reels.BACKFILL_VISITS, impressions=reels.BACKFILL_IMPRESSIONS):
    """Run the batches that new visits run, until the copy is done."""
    for batches in range(1, 1000):
        _copy(engine, visits, impressions)
        with Session(engine) as db:
            if reels._watch_history_ready(db):
                return batches
    raise AssertionError("copy never finished")


def _record_backfill(engine):
    """The finished copy, as a starting point. The tests of the copy itself use
    the production batch sizes; here larger batches and fresh statistics only
    make the same rows arrive sooner."""
    _redeploy(engine)
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        conn.exec_driver_sql("ANALYZE")
    _copy_all(engine, 20 * reels.BACKFILL_VISITS, 20 * reels.BACKFILL_IMPRESSIONS)


def _nodes(plan):
    yield plan
    for child in plan.get("Plans", []):
        yield from _nodes(child)


def _assert_bounded(plans):
    used = set()
    for plan in plans:
        for node in _nodes(plan):
            if node.get("Relation Name") == "dives":
                assert node["Node Type"] != "Seq Scan", node
                assert node["Actual Rows"] * node["Actual Loops"] <= NODE_ROWS, node
                used.add(node.get("Index Name"))
    assert {"ix_dives_reels_recent", "ix_dives_reels_arrivals"} <= used


def test_listing_indexes_bound_every_page_and_the_visit_still_reaches_every_clip(catalogue, monkeypatch):
    engine = catalogue
    with Session(engine) as db:
        # Normal eligibility: first page, then a later page of the same visit.
        served, cursor, plans = _page(engine, db, None, 20, explain=True)
        _assert_bounded(plans)
        for _ in range(15):
            ids, cursor, _ = _page(engine, db, cursor, 20)
            served += ids
        ids, cursor, plans = _page(engine, db, cursor, 20, explain=True)
        _assert_bounded(plans)
        assert len(served + ids) == len(set(served + ids)) == 340

        # Sparse eligibility: 1 listed clip in 500 still has a ready rendition.
        db.execute(text("DELETE FROM media_cache_entries WHERE photos_asset_id % 500 <> 0"))
        db.commit()
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql("VACUUM ANALYZE")
        expected = set(db.execute(text(
            "SELECT id FROM dives WHERE photos_asset_id % 500 = 0 AND visibility = 'public' "
            "AND is_lineup IS FALSE")).scalars())
        assert 40 < len(expected) < 100

        served, cursor, plans = _page(engine, db, None, 20, explain=True)
        _assert_bounded(plans)
        reads = []
        window = reels_ranking._window
        monkeypatch.setattr(reels_ranking, "_window", lambda *a, **k: reads.append(len(window(*a, **k))) or
                            window(*a, **k))
        pages = 1
        while cursor:
            reads.clear()
            ids, cursor, _ = _page(engine, db, cursor, 20)
            served += ids
            pages += 1
            # Each request reads at most one budget, plus the arrivals window.
            assert sum(reads) <= reels_ranking.SCAN_BUDGET + reels_ranking.SCAN_WINDOW
            assert pages <= N // reels_ranking.SCAN_BUDGET + len(expected) // 20 + 2
        assert len(served) == len(set(served))
        assert set(served) == expected


def test_every_source_checks_eligibility_on_a_bounded_set_for_a_busy_viewer(catalogue, monkeypatch):
    """The viewer follows ten divers (2,000 clips), shares twenty sessions
    (2,000 clips), trains the one code every clip uses and the club liked
    3,000 clips this month. Each retrieval source picks its candidates by index
    and checks eligibility on a bounded set of them, however many clips match."""
    from app.models.dive_social import DiveLike

    engine = catalogue
    ctx = reels_context.ViewerContext(
        user_id=1, affinity={d: 1.0 for d in range(1, 11)}, shared_sessions={s: 1.0 for s in range(1, 21)},
        training=reels_context.CodeMatcher({("101B", "3m"): 1.0}))
    monkeypatch.setattr(reels_ranking, "load_context", lambda *a, **k: ctx)
    with Session(engine) as db:
        db.add(AppUser(id=2, email="other@example.test", display_name="Other", role="friend"))
        db.flush()
        liked = db.execute(text("SELECT id FROM dives WHERE id % 13 = 1 LIMIT 3000")).scalars().all()
        db.execute(DiveLike.__table__.insert(), [
            dict(dive_id=d, user_id=2, created_at=NOW - timedelta(days=d % 50)) for d in liked])
        db.commit()
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql("VACUUM ANALYZE")

        served, _, plans = _page(engine, db, None, 20, explain=True)
        assert len(served) == 20
        probes = 0
        for plan in plans:
            for node in _nodes(plan):
                if node.get("Relation Name") == "media_cache_entries":
                    probes += node["Actual Rows"] * node["Actual Loops"]
        # One readiness probe per candidate checked: the walk's window, then
        # a few hundred per source, never the thousands that match.
        assert probes <= 4 * NODE_ROWS, probes


def test_synchro_partners_read_only_the_viewers_pairs_and_merge_ties_before_the_bound(catalogue):
    """Every clip has a pair (a third from captions, some in conflict); the
    viewer's profile 1 is first on its own 200 clips and second on diver 200's.
    Their 400 recent rows form four partner/session ties. The oldest clip of
    profile 1 is the only one with partner 50: 200 raw rows would drop it."""
    engine = catalogue
    with Session(engine) as db:
        db.execute(text(
            "INSERT INTO dive_sync_pairs (dive_id, first_diver_id, second_diver_id, source, complete, conflict, "
            "caption_sha256, latest_caption_sha256, evidence, updated_at) "
            "SELECT id, diver_id, diver_id % 200 + 1, CASE WHEN id % 3 = 0 THEN 'caption' ELSE 'reviewed' END, "
            "true, id % 11 = 0, 'x', 'x', '{}', now() FROM dives"))
        oldest = db.execute(text(
            "SELECT id FROM dives WHERE diver_id = 1 ORDER BY dive_datetime LIMIT 1")).scalar()
        db.execute(text("UPDATE dive_sync_pairs SET second_diver_id = 50, source = 'reviewed', conflict = false "
                        "WHERE dive_id = :d"), {"d": oldest})
        db.commit()
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql("VACUUM ANALYZE dive_sync_pairs")
        crowded = set(db.execute(text(
            "SELECT CASE WHEN p.first_diver_id = 1 THEN p.second_diver_id ELSE p.first_diver_id END "
            "FROM dive_sync_pairs p JOIN dives d ON d.id = p.dive_id WHERE p.source = 'reviewed' "
            "AND p.conflict IS FALSE AND 1 IN (p.first_diver_id, p.second_diver_id) "
            "ORDER BY d.dive_datetime DESC LIMIT 200")).scalars())
        assert crowded == {2, 200}  # the old raw-row bound

        statements = []
        listener = lambda conn, cur, sql, params, *rest: statements.append((sql, params))
        event.listen(engine, "before_cursor_execute", listener)
        affinity = {}
        try:
            reels_context._synchro_partners(db, SimpleNamespace(own_divers=frozenset({1})), NOW, affinity)
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        oldest_at = db.execute(text("SELECT dive_datetime FROM dives WHERE id = :d"), {"d": oldest}).scalar()
        assert set(affinity) == {2, 50, 200}
        assert affinity[50] == pytest.approx(1.5 * reels_context.decay(NOW - oldest_at, 45))

        [(sql, params)] = [s for s in statements if "dive_sync_pairs" in s[0] and "GROUP BY" in s[0]]
        plan = db.connection().exec_driver_sql("EXPLAIN (ANALYZE, FORMAT JSON) " + sql, params).scalar()[0]["Plan"]
        for node in _nodes(plan):
            if node.get("Relation Name") in ("dive_sync_pairs", "dives"):
                assert node["Node Type"] != "Seq Scan", node
                # Only the viewer's own reviewed pairs (about 250 of 40,000) are read.
                assert node["Actual Rows"] * node["Actual Loops"] <= 400, node
        used = {node.get("Index Name") for node in _nodes(plan)}
        assert {"ix_dive_sync_pairs_reviewed_first", "ix_dive_sync_pairs_reviewed_second"} <= used


def test_watched_history_is_probed_per_candidate_not_loaded_per_page(catalogue):
    """The viewer watched 20,000 clips over 200 earlier visits; another member
    watched every clip. A new visit skips the viewer's watched clips and their
    Photos asset siblings, but each read only probes the candidates it checks."""
    engine = catalogue
    with Session(engine) as db:
        db.add(AppUser(id=2, email="other@example.test", display_name="Other", role="friend"))
        db.flush()
        db.execute(text(
            "INSERT INTO reel_visits (id, user_id, created_at, pages, exhausted) "
            "SELECT 'v' || u || '-' || g, u, :now - g * interval '3 hours', 1, false "
            "FROM generate_series(1, 200) g, generate_series(1, 2) u"), {"now": NOW})
        # The viewer was served the 20,000 newest listed clips and watched
        # nine in ten; member 2 watched every clip.
        db.execute(text(
            "INSERT INTO reel_impressions (id, visit_id, dive_id, page, position, features, signals) "
            "SELECT 'i1-' || d.id, 'v1-' || (1 + d.rn % 200), d.id, 0, d.rn, '[]', "
            "CASE WHEN d.rn % 10 = 0 THEN 0 ELSE 1 END "
            "FROM (SELECT id, row_number() OVER (ORDER BY dive_datetime DESC, id DESC) AS rn FROM dives "
            "      WHERE visibility = 'public' AND is_lineup IS FALSE) d WHERE d.rn <= 20000"))
        db.execute(text(
            "INSERT INTO reel_impressions (id, visit_id, dive_id, page, position, features, signals) "
            "SELECT 'i2-' || id, 'v2-' || (1 + id % 200), id, 0, id, '[]', 1 FROM dives"))
        # One unwatched clip shares the Photos asset of a watched one.
        twin = db.execute(text(
            "SELECT i.dive_id FROM reel_impressions i WHERE i.id LIKE 'i1-%' AND i.signals = 1 "
            "ORDER BY i.position LIMIT 1")).scalar()
        preload = db.execute(text(
            "SELECT i.dive_id FROM reel_impressions i WHERE i.id LIKE 'i1-%' AND i.signals = 0 "
            "ORDER BY i.position LIMIT 1")).scalar()
        sibling = db.execute(text(
            "SELECT id FROM dives WHERE visibility = 'public' AND is_lineup IS FALSE ORDER BY dive_datetime "
            "LIMIT 1")).scalar()
        db.execute(text("UPDATE dives SET photos_asset_id = (SELECT photos_asset_id FROM dives WHERE id = :t), "
                        "dive_datetime = :now WHERE id = :s"), {"t": twin, "s": sibling, "now": NOW})
        db.commit()
        _record_backfill(engine)
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql("VACUUM ANALYZE")
        watched = set(db.execute(text(
            "SELECT dive_id FROM reel_impressions WHERE id LIKE 'i1-%' AND signals = 1")).scalars())

        served, _, plans = _page(engine, db, None, 20, explain=True)
        assert len(served) == 20 and not watched & set(served) and sibling not in served
        later = SimpleNamespace(id="later", user_id=1)
        fresh = {d.id for d in reels.eligible(db, 1).filter(
            reels._unseen(later, NOW), Dive.id.in_([preload, sibling, twin]))}
        assert fresh == {preload}
        _assert_bounded(plans)
        for plan in plans:
            for node in _nodes(plan):
                if node.get("Relation Name") in ("reel_impressions", "reel_visits", "reel_watches"):
                    # One index probe per candidate read, never the history.
                    assert node["Node Type"] != "Seq Scan", node
                    assert node["Actual Rows"] * node["Actual Loops"] <= NODE_ROWS, node


def test_unwatched_popular_clips_cost_one_probe_after_heavy_history(catalogue):
    """The adversarial case for a per-candidate LIMIT 1 probe: the viewer opened
    3,000 visits in 30 days without watching the newest clips, while 20 other
    members watched each of them in 60 visits. Every candidate the page checks
    is unwatched, so a probe that searches impressions (by dive, or by the
    viewer's visits) never stops early."""
    engine = catalogue
    with Session(engine) as db:
        db.add_all(AppUser(id=u, email=f"m{u}@example.test", display_name=f"M{u}", role="friend")
                   for u in range(2, 22))
        db.flush()
        db.execute(text(
            "INSERT INTO reel_visits (id, user_id, created_at, pages, exhausted) "
            "SELECT 'v1-' || g, 1, :now - g * interval '13 minutes', 1, false FROM generate_series(1, 3000) g "
            "UNION ALL SELECT 'v' || u || '-' || g, u, :now - g * interval '2 hours', 1, false "
            "FROM generate_series(2, 21) u, generate_series(1, 300) g"), {"now": NOW})
        newest = ("SELECT id, row_number() OVER (ORDER BY dive_datetime DESC, id DESC) AS rn FROM dives "
                  "WHERE visibility = 'public' AND is_lineup IS FALSE")
        # 1,200 newest clips x 60 watches by others = 72,000 impressions.
        db.execute(text(
            "INSERT INTO reel_impressions (id, visit_id, dive_id, page, position, features, signals) "
            "SELECT 'o' || d.id || '-' || k, 'v' || (2 + k % 20) || '-' || (1 + (d.rn * 7 + k) % 300), d.id, "
            f"0, d.rn, '[]', 1 FROM ({newest}) d, generate_series(0, 59) k WHERE d.rn <= 1200"))
        # The viewer's own visits each served (and showed) one old clip.
        db.execute(text(
            "INSERT INTO reel_impressions (id, visit_id, dive_id, page, position, features, signals) "
            f"SELECT 'w' || g, 'v1-' || g, d.id, 0, 0, '[]', 1 FROM ({newest}) d "
            "JOIN generate_series(1, 3000) g ON d.rn = 20000 + g"))
        db.commit()
        _record_backfill(engine)
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql("VACUUM ANALYZE")
        watched = set(db.execute(text("SELECT dive_id FROM reel_impressions WHERE id LIKE 'w%'")).scalars())
        # The backfill keeps one row per viewer and dive, on the newest visit.
        assert db.execute(text("SELECT count(*) FROM reel_watches")).scalar() == 3000 + 1200 * 20
        assert db.execute(text(
            "SELECT count(*) FROM reel_watches w JOIN reel_visits v ON v.id = w.visit_id "
            "WHERE v.created_at < (SELECT max(v2.created_at) FROM reel_impressions i "
            "JOIN reel_visits v2 ON v2.id = i.visit_id WHERE v2.user_id = w.user_id AND i.dive_id = w.dive_id)"
        )).scalar() == 0

        popular = set(db.execute(text("SELECT dive_id FROM reel_impressions WHERE id LIKE 'o%'")).scalars())

        served, _, plans = _page(engine, db, None, 20, explain=True)
        # The unwatched popular clips are served; the viewer's watched ones are not.
        assert len(served) == 20 and set(served) <= popular and not watched & set(served)
        _assert_bounded(plans)
        reads = 0
        for plan in plans:
            for node in _nodes(plan):
                if node.get("Relation Name") in ("reel_impressions", "reel_visits", "reel_watches"):
                    assert node["Node Type"] != "Seq Scan", node
                    reads += node["Actual Rows"] * node["Actual Loops"]
                    assert node["Actual Rows"] * node["Actual Loops"] <= NODE_ROWS, node
        assert reads <= 2 * NODE_ROWS


def test_startup_only_flags_the_copy_and_batches_resume_on_active_visits(catalogue):
    """Startup copies nothing under init_db's lock. New visits copy the last 30
    days in bounded batches that resume where they stopped, skip a turn while
    a viewer is busy, keep newer live playback and leave Undo in place.
    Watched-clip exclusion waits for the end of the copy."""
    engine = catalogue
    with Session(engine) as db:
        db.add(AppUser(id=2, email="other@example.test", display_name="Other", role="friend"))
        db.flush()
        a, b, c, d = db.execute(text(
            "SELECT id FROM dives WHERE visibility = 'public' AND is_lineup IS FALSE ORDER BY id LIMIT 4")).scalars()
        db.execute(text(
            "INSERT INTO reel_visits (id, user_id, created_at, pages, exhausted) VALUES "
            "('expired', 1, :now - interval '40 days', 1, false), ('older', 1, :now - interval '10 days', 1, false), "
            "('newer', 1, :now - interval '5 days', 1, false), ('other', 2, :now - interval '7 days', 1, false), "
            "('live', 1, :now - interval '1 hour', 1, false)"), {"now": NOW})
        db.execute(text(
            "INSERT INTO reel_impressions (id, visit_id, dive_id, page, position, features, signals) VALUES "
            # Expired playback is never copied; B played twice keeps the newer visit; C was restored by Undo;
            # D was played live after the deploy, in the newest visit.
            "('e', 'expired', :a, 0, 0, '[]', 1), ('o', 'older', :b, 0, 0, '[]', 1), "
            "('n', 'newer', :b, 0, 0, '[]', 3), ('r', 'newer', :c, 0, 1, '[]', 257), "
            "('od', 'older', :d, 0, 1, '[]', 1), ('ld', 'live', :d, 0, 0, '[]', 1), "
            "('x', 'other', :a, 0, 0, '[]', 1)"), {"a": a, "b": b, "c": c, "d": d})
        db.commit()
        _redeploy(engine)
        assert db.execute(text("SELECT count(*) FROM reel_watches")).scalar() == 0
        assert not reels._watch_history_ready(db)
        db.execute(text("INSERT INTO reel_watches VALUES (1, :d, 'live')"), {"d": d})
        db.commit()

        later = SimpleNamespace(id="later", user_id=1)

        def fresh():
            ready = reels._watch_history_ready(db)
            return {row.id for row in reels.eligible(db, 1).filter(
                reels._unseen(later, NOW, ready), Dive.id.in_([a, b, c, d]))}

        # Before the copy ends, a new visit keeps the previous behaviour.
        assert fresh() == {a, b, c, d}

        # A busy viewer makes the batch skip its turn without progress.
        with Session(engine) as busy:
            reels._lock_viewer(busy, 2)
            _copy(engine, 2)
            state = db.execute(text("SELECT done, after_id FROM reel_watch_backfill")).one()
            assert tuple(state) == (False, None)
            busy.rollback()

        # Two visits per batch, oldest active visit first: older, other.
        _copy(engine, 2)
        state = db.execute(text("SELECT done, after_id FROM reel_watch_backfill")).one()
        assert tuple(state) == (False, "other")
        db.commit()
        assert _copy_all(engine, 2) == 2  # newer and live, then an empty batch
        rows = dict(db.execute(text("SELECT dive_id, visit_id FROM reel_watches WHERE user_id = 1")).all())
        assert rows == {b: "newer", d: "live"}
        assert dict(db.execute(text("SELECT dive_id, visit_id FROM reel_watches WHERE user_id = 2")).all()) == {
            a: "other"}
        db.commit()
        assert fresh() == {a, c}

        # Once done, new visits only read the flag.
        statements = []
        listener = lambda conn, cur, sql, *rest: statements.append(sql)
        event.listen(engine, "before_cursor_execute", listener)
        try:
            _page(engine, db, None, 5)
            reels.copy_watches(db, NOW)
        finally:
            event.remove(engine, "before_cursor_execute", listener)
        assert not any("INSERT INTO reel_watches" in sql or "pg_try_advisory" in sql for sql in statements)


def test_playback_keeps_the_newest_visit_whatever_the_event_order(catalogue):
    """Two live visits served the same clips. Whether the older visit's view
    arrives later or in the same batch, the watch stays on the newer visit, so
    purging the older one keeps the clip excluded."""
    engine = catalogue
    with Session(engine) as db:
        x, y = db.execute(text(
            "SELECT id FROM dives WHERE visibility = 'public' AND is_lineup IS FALSE ORDER BY id LIMIT 2")).scalars()
        db.execute(text(
            "INSERT INTO reel_visits (id, user_id, created_at, pages, exhausted) VALUES "
            "('a', 1, :now - interval '90 minutes', 1, false), ('b', 1, :now - interval '30 minutes', 1, false)"),
            {"now": NOW})
        # The older visit's impression IDs sort last, as record() locks them.
        db.execute(text(
            "INSERT INTO reel_impressions (id, visit_id, dive_id, page, position, features, signals) VALUES "
            "('fa', 'a', :x, 0, 0, '[]', 0), ('0b', 'b', :x, 0, 0, '[]', 0), "
            "('fy', 'a', :y, 0, 1, '[]', 0), ('0y', 'b', :y, 0, 1, '[]', 0)"), {"x": x, "y": y})
        db.commit()

        def view(*ids):
            reels.record(db, 1, [SimpleNamespace(impression_id=i, kind="view", hide_version=1) for i in ids], NOW)
            db.commit()

        view("0b")
        view("fa")  # late event from the older visit
        view("fy", "0y")  # both visits in one batch
        assert dict(db.execute(text("SELECT dive_id, visit_id FROM reel_watches")).all()) == {x: "b", y: "b"}

        # The copy meets the same rule: its older playback never replaces b.
        db.execute(text("UPDATE reel_watch_backfill SET done = false, after_at = NULL, after_id = NULL"))
        db.commit()
        _copy_all(engine)
        assert dict(db.execute(text("SELECT dive_id, visit_id FROM reel_watches")).all()) == {x: "b", y: "b"}

        db.execute(text("UPDATE reel_visits SET created_at = :old WHERE id = 'a'"), {"old": NOW - timedelta(days=31)})
        db.commit()
        served, _, _ = _page(engine, db, None, 20)  # the new visit purges a
        assert db.execute(text("SELECT count(*) FROM reel_visits WHERE id = 'a'")).scalar() == 0
        assert dict(db.execute(text("SELECT dive_id, visit_id FROM reel_watches")).all()) == {x: "b", y: "b"}
        assert not {x, y} & set(served)


def _impression_reads(engine, db, run):
    """Rows each SELECT of reel_impressions read while `run` ran, from its plan."""
    statements = []
    listener = lambda conn, cur, sql, params, *rest: statements.append((sql, params))
    event.listen(engine, "before_cursor_execute", listener)
    try:
        run()
    finally:
        event.remove(engine, "before_cursor_execute", listener)
    reads = []
    for sql, params in statements:
        if sql.lstrip().startswith("SELECT") and "FROM reel_impressions" in sql:
            plan = db.connection().exec_driver_sql("EXPLAIN (ANALYZE, FORMAT JSON) " + sql, params).scalar()[0]
            nodes = [n for n in _nodes(plan["Plan"]) if n.get("Relation Name") == "reel_impressions"]
            assert nodes and all(n["Node Type"] != "Seq Scan" for n in nodes), nodes
            reads.append(sum(n["Actual Rows"] * n["Actual Loops"] for n in nodes))
    db.rollback()
    return reads


def test_copy_bounds_each_batch_for_a_huge_visit_and_runs_of_empty_visits(catalogue):
    """One visit played 2,500 clips, then 250 visits played none. Each batch
    reads at most 100 visits and 1,000 + 100 impressions, through the
    (visit_id, dive_id) index, and the next batch resumes inside the visit."""
    engine = catalogue
    with Session(engine) as db:
        db.execute(text(
            "INSERT INTO reel_visits (id, user_id, created_at, pages, exhausted) "
            "SELECT 'empty' || lpad(g::text, 3, '0'), 1, :now - interval '4 days' + g * interval '1 minute', 1, false "
            "FROM generate_series(1, 250) g UNION ALL "
            "SELECT 'big', 1, :now - interval '5 days', 1, false UNION ALL "
            "SELECT 'tail', 1, :now - interval '1 day', 1, false"), {"now": NOW})
        # Every third clip is a preload and every seventh was restored by Undo.
        db.execute(text(
            "INSERT INTO reel_impressions (id, visit_id, dive_id, page, position, features, signals) "
            "SELECT 'big' || rn, 'big', id, rn / 20, rn % 20, '[]'::json, "
            "CASE WHEN rn % 3 = 0 THEN 0 WHEN rn % 7 = 0 THEN 257 ELSE 1 END "
            "FROM (SELECT id, row_number() OVER (ORDER BY id) AS rn FROM dives) d WHERE rn <= 2500 UNION ALL "
            "SELECT 'tail' || rn, 'tail', id, 0, rn, '[]'::json, 1 "
            "FROM (SELECT id, row_number() OVER (ORDER BY id DESC) AS rn FROM dives) d WHERE rn <= 3"))
        db.commit()
        expected = set(db.execute(text(
            "SELECT dive_id FROM reel_impressions WHERE signals = 1")).scalars())
        _redeploy(engine)
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
            conn.exec_driver_sql("VACUUM ANALYZE")

        progress = []
        for _ in range(10):
            reads = _impression_reads(engine, db, lambda: _copy(engine, 100, 1000))
            assert len(reads) <= 100 and sum(reads) <= 1000 + 100, reads
            state = tuple(db.execute(text(
                "SELECT done, after_id, after_dive FROM reel_watch_backfill")).one())
            db.rollback()
            progress.append(state)
            if state[0]:
                break
        # Big visit in three parts (the third continues into 99 empty visits),
        # then 100 empty visits, then the last 51 and the tail.
        assert [(done, after_id, after_dive is not None) for done, after_id, after_dive in progress] == [
            (False, "big", True), (False, "big", True), (False, "empty099", False),
            (False, "empty199", False), (True, "tail", False)]
        assert set(db.execute(text("SELECT dive_id FROM reel_watches")).scalars()) == expected


def test_first_page_and_copy_share_one_pooled_connection(catalogue):
    """The route commits the page, then copies on the same session. With one
    pooled connection (and with six viewers on two), no request waits for a
    second connection while it holds one."""
    from concurrent.futures import ThreadPoolExecutor
    engine = catalogue
    with Session(engine) as db:
        db.add_all(AppUser(id=u, email=f"m{u}@example.test", display_name=f"M{u}", role="friend")
                   for u in range(2, 7))
        db.flush()
        db.execute(text(
            "INSERT INTO reel_visits (id, user_id, created_at, pages, exhausted) "
            "SELECT 'old' || g, 1 + g % 6, :now - g * interval '1 hour', 1, false FROM generate_series(1, 30) g"),
            {"now": NOW})
        db.execute(text(
            "INSERT INTO reel_impressions (id, visit_id, dive_id, page, position, features, signals) "
            "SELECT 'i' || g || '-' || d.id, 'old' || g, d.id, 0, d.id, '[]', 1 FROM generate_series(1, 30) g, "
            "(SELECT id FROM dives ORDER BY id LIMIT 4) d"))
        db.commit()
    _redeploy(engine)
    search_path = engine.connect().execute(text("SHOW search_path")).scalar()

    def first_page(small, user_id):
        with Session(small) as db:
            rows, _ = reels.page(db, SimpleNamespace(id=user_id), None, 5, NOW)
            db.commit()
            reels.copy_watches(db, NOW, 2, 1000)
            return len(rows)

    for size, viewers in ((1, [1]), (2, range(1, 7))):
        small = create_engine(engine.url, pool_size=size, max_overflow=0, pool_timeout=3,
                              connect_args={"options": f"-csearch_path={search_path}"})
        try:
            with ThreadPoolExecutor(len(viewers)) as pool:
                assert all(pool.map(first_page, [small] * len(viewers), viewers))
        finally:
            small.dispose()
    with Session(engine) as db:
        # Seven batches of two visits each ran without a pool timeout.
        assert db.execute(text("SELECT after_id FROM reel_watch_backfill")).scalar() is not None
        assert db.execute(text("SELECT count(*) FROM reel_watches")).scalar() > 0
