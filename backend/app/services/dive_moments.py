"""Why a clip matters: a diver's first dive from a height, first of a dive at
a height, first success or first perfect on it.

Computed per page of dives, never stored: a clip imported later from an
older session moves the "first" to the right dive by itself. Each clip asks
"was there an earlier one?" through the partial indexes of
migrations/add_dive_moments_indexes.sql, so a page reads a few index rows per
clip, never the divers' whole history. Individual dives only; synchro keeps
its own history, as the code statistics do.

A recording only knows what it saw. A "first" counts when the diver's
recorded history starts at least HISTORY earlier, so the first weeks of
recording do not turn every dive into a first.
"""
from datetime import timedelta
from typing import Iterable, Optional

from sqlalchemy import and_, exists, func, select, tuple_
from sqlalchemy.orm import Session, aliased

from app.models.dive import Dive
from app.models.diver import Diver
from app.services.dive_access import unscoped_reads

HISTORY = timedelta(days=30)
# The strongest reason first; a dive shows one.
KINDS = ("first_height", "first_perfect", "first_dive", "first_success")
SUCCESS, PERFECT = 2, 4  # performance_numeric: M or better, P
CHUNK = 500


WARMUPS = ("100", "200", "300", "400")


def countable_code(code: Optional[str]) -> bool:
    """A real dive, not a 100–400 warm-up jump."""
    return bool(code) and not code.startswith(WARMUPS)


def _countable(dive) -> bool:
    return bool(dive.diver_id and countable_code(dive.dive_code) and dive.height and dive.dive_datetime
                and not dive.is_sync and not dive.__dict__.get("is_lineup"))


def _history(row):
    # Same predicate as the partial indexes.
    return (row.is_lineup.is_(False), row.is_sync.is_not(True))


def moments(db: Session, dives: Iterable) -> dict[int, dict]:
    """``{dive_id: {kind, dive_code, height}}`` for the dives that are a first.

    Reads the page's divers' dives, private ones included, so a public clip
    is never called a first when an earlier private one exists; the answer
    only says something about the clip it is attached to."""
    dives = {dive.id: dive for dive in dives if _countable(dive)}
    if not dives:
        return {}
    page, earlier = aliased(Dive, name="page"), aliased(Dive, name="earlier")

    def before(*same):
        return exists().where(earlier.diver_id == page.diver_id, earlier.height == page.height, *same,
                              earlier.dive_datetime <= page.dive_datetime,
                              # Dives imported with one timestamp (a meet): the lower id came first.
                              tuple_(earlier.dive_datetime, earlier.id) < tuple_(page.dive_datetime, page.id),
                              *_history(earlier))

    same_code = earlier.dive_code == page.dive_code
    # A warm-up jump is never a first, so it does not take one away either.
    real = and_(earlier.dive_code.is_not(None), *(earlier.dive_code.not_like(w + "%") for w in WARMUPS))
    out = {}
    with unscoped_reads(db):
        start = dict(db.execute(select(Diver.id, select(func.min(Dive.dive_datetime)).where(
            Dive.diver_id == Diver.id, *_history(Dive)).scalar_subquery()).where(
            Diver.id.in_(sorted({dive.diver_id for dive in dives.values()})))).all())
        ids = sorted(dives)
        for chunk in range(0, len(ids), CHUNK):
            rows = db.execute(select(
                page.id, page.dive_datetime, page.performance_numeric,
                before(real), before(same_code),
                before(same_code, earlier.performance_numeric >= SUCCESS),
                before(same_code, earlier.performance_numeric >= PERFECT),
            ).where(page.id.in_(ids[chunk:chunk + CHUNK]))).all()
            for dive_id, at, score, *seen in rows:
                first = start.get(dives[dive_id].diver_id)
                if first is None or at - first < HISTORY:
                    continue
                kind = _kind(score or 0, *seen)
                if kind:
                    dive = dives[dive_id]
                    out[dive_id] = {"kind": kind, "dive_code": dive.dive_code, "height": dive.height}
    return out


def _kind(score, seen_height, seen_code, seen_success, seen_perfect) -> Optional[str]:
    """Each flag says an earlier dive exists at this height: any dive, this
    code, this code as a success, this code as a perfect."""
    if not seen_height:
        return "first_height"
    if score >= PERFECT and not seen_perfect:
        return "first_perfect"
    if not seen_code:
        return "first_dive"
    if score >= SUCCESS and not seen_success:
        return "first_success"
    return None
