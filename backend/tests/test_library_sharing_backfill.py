"""Backfill exclusion upsert: backfilled dives stay out of automatic reviews.

The operator script only runs on PostgreSQL, so this pins the generated
upsert shape by compiling for the PG dialect (no database needed): a
conflicting ReviewExclusion row — creatable today as excluded=False through
PUT /dives/{dive_id}/automatic-review while the dive is still private — must
flip to excluded=true instead of surviving via DO NOTHING.
"""

import importlib.util
from pathlib import Path

from sqlalchemy.dialects import postgresql

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backfill_library_sharing.py"


def _load():
    spec = importlib.util.spec_from_file_location("backfill_library_sharing", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_backfill_exclusion_upsert_overwrites_opt_in():
    module = _load()
    stmt = module.exclusion_upsert_stmt([3, 1, 2])
    sql = str(stmt.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))
    lowered = sql.lower()
    assert "on conflict" in lowered
    assert "do update set" in lowered
    assert "do nothing" not in lowered
    assert "excluded" in lowered
    # Deterministic row order regardless of input order.
    assert sql.index("(1,") < sql.index("(2,") < sql.index("(3,")
