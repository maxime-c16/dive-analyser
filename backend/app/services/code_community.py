"""Where the viewer stands on one dive code among the other divers.

Only other divers' public, non-lineup attempts count, even for admins and
machine-key reads: a private dive never shows up in someone else's numbers.
Rows stream in (diver, date) order and each diver keeps a score histogram
(a handful of distinct values, see code_summaries), the last
SPARK_ATTEMPTS scores and its best attempt, so memory is
O(divers x (distinct scores + SPARK_ATTEMPTS)) whatever the history length.
Quantiles match the frontend's `quantile` (linear interpolation).
"""

from __future__ import annotations

import math
import re
from collections import defaultdict, deque

from app.models.dive import Dive
from app.services.user_access import club_visible_clause
from app.models.diver import Diver
from app.models.user_auth import AppUser, UserDiverAccess
from app.services.code_summaries import SPARK_ATTEMPTS, SPARK_WINDOW, _rolling_median, _round, _score_value
from app.services.member_avatar import avatar_identity

MIN_GRADED = 3
POSITIONS = "ABCD"
_POSITIONED = re.compile(r"^(\d{3,4})([A-D])$")


def position_variants(dive_code: str) -> list[str]:
    """The same dive in the other positions: 301C -> 301A, 301B, 301D."""
    match = _POSITIONED.match(dive_code)
    if not match:
        return []
    base, position = match.groups()
    return [base + other for other in POSITIONS if other != position]


def _quantile(items: list[tuple[float, int]], p: float) -> float:
    """Linear-interpolated quantile over sorted (score, count) pairs."""
    total = sum(count for _, count in items)
    position = (total - 1) * p
    low, high = math.floor(position), math.ceil(position)

    def at(rank: int) -> float:
        seen = 0
        for score, count in items:
            seen += count
            if rank < seen:
                return score
        return items[-1][0]

    return at(low) + (at(high) - at(low)) * (position - low)


class _Diver:
    __slots__ = ("attempts", "hist", "last", "best", "last_at")

    def __init__(self):
        self.attempts = 0
        self.hist: dict[float, int] = defaultdict(int)
        self.last: deque[float] = deque(maxlen=SPARK_ATTEMPTS)
        self.best: tuple[float, object, int] | None = None
        self.last_at = None


def _visible_attempts(base_query, codes, own_diver_ids):
    """Other divers' club-visible, non-lineup attempts on these codes."""
    query = base_query.filter(
        Dive.dive_code.in_(codes), Dive.diver_id.is_not(None),
        club_visible_clause(), Dive.is_lineup.is_(False),
    )
    if own_diver_ids:
        query = query.filter(Dive.diver_id.not_in(own_diver_ids))
    return query


def _identities(db, diver_ids: set[int]) -> tuple[dict[int, str], dict[int, dict]]:
    """Diver record names, and the active owning account of each diver that has one."""
    if not diver_ids:
        return {}, {}
    names = dict(db.query(Diver.id, Diver.display_name).filter(Diver.id.in_(diver_ids)).all())
    accounts: dict[int, dict] = {}
    for diver_id, user in db.query(UserDiverAccess.diver_id, AppUser).join(
        AppUser, AppUser.id == UserDiverAccess.user_id
    ).filter(
        UserDiverAccess.diver_id.in_(diver_ids), UserDiverAccess.access_kind == "OWNER", AppUser.is_active.is_(True),
    ).order_by(AppUser.id).all():
        accounts.setdefault(diver_id, {"user_id": user.id, "display_name": user.display_name, **avatar_identity(user)})
    return names, accounts


def variants_for_code(db, base_query, dive_code: str, own_diver_ids: tuple[int, ...]) -> list[dict]:
    """Other divers on the same dive in another position (301A/301B next to 301C).

    One row per diver and code, with the same three-graded floor as the
    ranking. Positions are never pooled: a tuck and a straight score differently.
    Most recently active first.
    """
    codes = position_variants(dive_code)
    if not codes:
        return []
    rows = _visible_attempts(base_query, codes, own_diver_ids).with_entities(
        Dive.diver_id, Dive.dive_code, Dive.dive_datetime,
        Dive.performance, Dive.phase1_performance, Dive.phase2_performance,
    ).order_by(None)
    stats: dict[tuple[int, str], dict] = {}
    for diver_id, code, when, performance, phase1, phase2 in rows.yield_per(500):
        entry = stats.setdefault((diver_id, code), {"hist": defaultdict(int), "last_at": None})
        if when and (entry["last_at"] is None or when > entry["last_at"]):
            entry["last_at"] = when
        score = _score_value(performance, phase1, phase2)
        if score is not None:
            entry["hist"][score] += 1
    kept = {key: entry for key, entry in stats.items() if sum(entry["hist"].values()) >= MIN_GRADED}
    names, accounts = _identities(db, {diver_id for diver_id, _ in kept})
    variants = [{
        "diver_id": diver_id,
        "name": names.get(diver_id) or f"#{diver_id}",
        "account": accounts.get(diver_id),
        "dive_code": code,
        "scored_count": sum(entry["hist"].values()),
        "median": _round(_quantile(sorted(entry["hist"].items()), 0.5)),
        "last_attempt_at": entry["last_at"].isoformat() if entry["last_at"] else None,
    } for (diver_id, code), entry in kept.items()]
    variants.sort(key=lambda row: (row["last_attempt_at"] or "", row["scored_count"]), reverse=True)
    return variants


def community_for_code(db, base_query, dive_code: str, own_diver_ids: tuple[int, ...]) -> dict:
    """Per-diver medians, middle halves, recent series and best attempt ids for one code."""
    rows = _visible_attempts(base_query, (dive_code,), own_diver_ids).with_entities(
        Dive.diver_id, Dive.id, Dive.dive_datetime,
        Dive.performance, Dive.phase1_performance, Dive.phase2_performance,
    ).order_by(None).order_by(Dive.diver_id, Dive.dive_datetime, Dive.id).yield_per(500)

    divers: dict[int, _Diver] = {}
    for diver_id, dive_id, when, performance, phase1, phase2 in rows:
        acc = divers.get(diver_id) or divers.setdefault(diver_id, _Diver())
        acc.attempts += 1
        acc.last_at = when
        score = _score_value(performance, phase1, phase2)
        if score is None:
            continue
        acc.hist[score] += 1
        acc.last.append(score)
        if acc.best is None or score >= acc.best[0]:
            acc.best = (score, when, dive_id)

    ranked = {diver_id: acc for diver_id, acc in divers.items() if sum(acc.hist.values()) >= MIN_GRADED}
    names, accounts = _identities(db, set(ranked))

    members = []
    for diver_id, acc in ranked.items():
        items = sorted(acc.hist.items())
        members.append({
            "diver_id": diver_id,
            "name": names.get(diver_id) or f"#{diver_id}",
            "account": accounts.get(diver_id),
            "attempt_count": acc.attempts,
            "scored_count": sum(acc.hist.values()),
            "median": _round(_quantile(items, 0.5)),
            "q1": _round(_quantile(items, 0.25)),
            "q3": _round(_quantile(items, 0.75)),
            "last_attempt_at": acc.last_at.isoformat() if acc.last_at else None,
            "series": _rolling_median(list(acc.last), SPARK_WINDOW),
            "best_id": acc.best[2],
        })
    members.sort(key=lambda member: (-member["median"], -member["scored_count"], member["diver_id"]))
    return {"dive_code": dive_code, "members": members, "hidden_count": len(divers) - len(ranked)}
