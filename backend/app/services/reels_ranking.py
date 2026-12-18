"""For You ranking: one feed whose mix of social, training, meet preparation,
discovery and fun is rebalanced per viewer, context and behaviour.

No signal owns positions. Each candidate gets five features in [0, 1]
(``SIGNALS`` order); the viewer gets five influences that sum to 1:

    influence = softmax(prior + personal_history + session_intent + context)
    value     = dot(influence, features) + freshness + learned item affinity
                + exploration - seen_cost
    page      = greedy best value with soft costs for repeating a diver,
                code or session in the last few clips

All candidates come from the caller's already authorised ``query``; context
comes only from the viewer's own rows (see ``reels_context``). Returned
features are what the caller stores and feeds back as ``Feedback``.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterable, Optional

from sqlalchemy import func, literal, select, tuple_, union_all
from sqlalchemy.orm import Session, load_only

from app.models.dive import Dive
from app.models.dive_social import DiveLike, DiveReaction, SessionVote
from app.models.dive_sync_pair import DiveSyncPair
from app.models.user_auth import AppUser
from app.services import dive_moments
from app.services.reels_context import (
    ViewerContext, decay, family, guarded, has_tables, load_context, norm_code, norm_height,
)

SIGNALS = ("social", "training", "competition", "discovery", "entertainment")
SOCIAL, TRAINING, COMPETITION, DISCOVERY, ENTERTAINMENT = range(5)
MAX_LIMIT = 21
MAX_HISTORY = 300
# Retrieval bounds control cost only; they never decide how many clips of a
# source reach the viewer.
RECENT, ARRIVALS, SOCIAL_ROWS, SESSION_ROWS, CODE_ROWS, ENGAGED_ROWS, EXPLORE_ROWS = 120, 40, 100, 80, 100, 50, 80
SMACK_ROWS = 30
# Smacks are fun to watch: every smack gets at least this entertainment
# value, likes or not (a club choice, 18 Dec 2026). Failed dives that are not
# smacks still get no engagement bonus.
SMACK_FUN = 0.6
# A diver's first (dive_moments) adds this much, halving every MOMENT_HALF_LIFE days.
# Milestones are rare (a few a week) and worth showing; "first dive" mostly
# means the first time a dive was recorded, so it only nudges.
MOMENT_BONUS = {"first_perfect": 0.30, "first_height": 0.30, "first_success": 0.22, "first_dive": 0.06}
MOMENT_HALF_LIFE = 14
# Exploration reads at most ANCHORS * WINDOW raw dive IDs, from seeded
# positions in the ID range, before eligibility is checked.
EXPLORE_ANCHORS, EXPLORE_WINDOW = 8, 64
# Recent and new arrivals read listed dives in index order, then check
# eligibility on those IDs only: arrivals one window from the top, recent a
# walk that resumes where the visit stopped, up to SCAN_BUDGET rows a page.
SCAN_WINDOW, SCAN_BUDGET = 400, 4000
# A source reads SOURCE_WINDOW raw listed IDs per clip it wants, at most
# SOURCE_READS times, and checks eligibility on those IDs only.
SOURCE_WINDOW, SOURCE_READS = 2, 3
SESSION_IDLE = timedelta(minutes=30)
SESSION_RETAIN = 0.83  # share of the previous in-visit update kept per action
WINDOW = 4  # recent clips that make a repeat costly


@dataclass
class Feedback:
    dive_id: int
    at: datetime
    features: list[float]
    reward: float
    same_session: bool


@dataclass
class Pick:
    dive: Dive
    features: list[float]


@dataclass
class Walk:
    """A visit's place in the newest-first listing (dive_datetime, id).

    Rows newer than ``after`` were served or ineligible when read, so later
    pages don't read them again. ``listed`` holds the dive-only conditions of
    the partial ordering indexes; ``served`` selects the visit's dive IDs.
    """
    after: Optional[tuple[datetime, int]] = None
    listed: tuple = ()
    served: Any = None
    hits: list[tuple[datetime, int]] = field(default_factory=list)  # eligible, in walk order
    checked: Optional[tuple[datetime, int]] = None  # last row whose eligibility is known
    end: bool = False  # no listed row after ``checked``

    def advance(self, stored: set[int]) -> bool:
        """Move past the leading rows that are now served or were ineligible.
        True when every listed row has been read and served or rejected."""
        for at, dive_id in self.hits:
            if dive_id not in stored:
                self.after = (at, dive_id + 1)  # keep this candidate for the next page
                return False
        if self.checked is not None:
            self.after = self.checked
        return self.end


@dataclass
class _Meta:
    diver_id: Optional[int]
    code: str
    height: str
    session_id: Optional[int]


def _clamp(x: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if x < lo else hi if x > hi else x


def _hash01(*parts) -> float:
    digest = hashlib.blake2b("|".join(map(str, parts)).encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big") / 2 ** 64


def _salt(seed: str) -> int:
    return int(_hash01("salt", seed) * 100_000)


def _meta(d: Dive) -> _Meta:
    return _Meta(d.diver_id, norm_code(d.dive_code), norm_height(d.height), d.session_id)


# --- History -----------------------------------------------------------------

def _clean(history: Iterable[Feedback], now: datetime) -> list[Feedback]:
    out = []
    for f in list(history or [])[:MAX_HISTORY]:
        feats = list(f.features or [])
        if len(feats) != len(SIGNALS) or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in feats):
            continue
        if not isinstance(f.reward, (int, float)) or not math.isfinite(f.reward) or not isinstance(f.at, datetime):
            continue
        if not isinstance(f.dive_id, int) or isinstance(f.dive_id, bool):
            continue
        if f.at > now + timedelta(minutes=5) or now - f.at > timedelta(days=31):
            continue
        out.append(Feedback(int(f.dive_id), f.at, [_clamp(float(v)) for v in feats],
                            _clamp(float(f.reward), -1.0, 1.0), bool(f.same_session)))
    out.sort(key=lambda f: f.at, reverse=True)
    return out


@dataclass
class _Learned:
    personal: list[float]
    sensitivity: dict[int, float]
    evidence_days: int
    diver: dict[int, float]
    code: dict[str, float]
    family: dict[str, float]
    height: dict[str, float]
    diver_exposures: dict[int, int]
    dive_exposures: dict[int, int]
    dive_reward: dict[int, float]
    recent_meta: list[_Meta]  # this visit, newest first
    seek_divers: set[int]
    seek_codes: set[str]
    session: list[Feedback]


def _learn(db: Session, history: list[Feedback], now: datetime) -> _Learned:
    past = [f for f in history if not f.same_session]
    # History is newest first. A new view after a pause must not revive
    # intent from before the gap, even if the visit cursor is still valid.
    session = []
    previous = now
    for f in history:
        if not f.same_session:
            continue
        if previous - f.at > SESSION_IDLE:
            break
        session.append(f)
        previous = f.at

    # Long-term preference per signal: reward times the deviation from the
    # viewer's own average exposure, decayed, shrunk toward zero and limited
    # until several distinct days agree (one binge has little lasting effect).
    personal = [0.0] * len(SIGNALS)
    days = {f.at.date() for f in past}
    if past:
        weights = [decay(now - f.at, 10) for f in past]
        total = sum(weights)
        mean = [sum(w * f.features[k] for w, f in zip(weights, past)) / total for k in range(len(SIGNALS))]
        spread = min(1.0, len(days) / 4)
        for k in range(len(SIGNALS)):
            signal = sum(w * f.reward * (f.features[k] - mean[k]) for w, f in zip(weights, past))
            personal[k] = _clamp(4.0 * spread * signal / (total + 15.0), -1.5, 1.5)

    # Per-person sensitivity to contextual cues, from how this viewer treated
    # strongly matching clips (e.g. skips meet preparation before meets).
    sensitivity = {}
    for k in (TRAINING, COMPETITION):
        rows = [(decay(now - f.at, 14), f.reward) for f in past if f.features[k] >= 0.5]
        mean_reward = sum(w * r for w, r in rows) / (sum(w for w, _ in rows) + 5.0)
        sensitivity[k] = _clamp(1.0 + 2.0 * mean_reward, 0.25, 1.5)

    ids = sorted({f.dive_id for f in history})
    meta: dict[int, _Meta] = {}
    for start in range(0, len(ids), 400):
        for row in db.query(Dive.id, Dive.diver_id, Dive.dive_code, Dive.height, Dive.session_id).filter(
                Dive.id.in_(ids[start:start + 400])).all():
            meta[row[0]] = _Meta(row[1], norm_code(row[2]), norm_height(row[3]), row[4])

    sums: dict[str, dict] = {"diver": {}, "code": {}, "family": {}, "height": {}}
    diver_exposures: dict[int, int] = {}
    dive_exposures: dict[int, int] = {}
    dive_reward: dict[int, float] = {}
    for f in history:
        m = meta.get(f.dive_id)
        if f.dive_id not in dive_reward:
            dive_reward[f.dive_id] = f.reward  # newest reaction to this clip
        if not f.same_session:
            dive_exposures[f.dive_id] = dive_exposures.get(f.dive_id, 0) + 1
        if m is None:
            continue
        if m.diver_id is not None:
            diver_exposures[m.diver_id] = diver_exposures.get(m.diver_id, 0) + 1
        w = decay(now - f.at, 14)
        for name, key in (("diver", m.diver_id), ("code", m.code), ("family", family(m.code)),
                          ("height", m.height)):
            if key is None or key == "":
                continue
            s, n = sums[name].get(key, (0.0, 0.0))
            sums[name][key] = (s + w * f.reward, n + w)

    def shrink(table, prior, lo):
        # A skip is weak evidence: never a lasting dislike of a diver or code.
        return {k: _clamp(s / (n + prior), lo, 1.0) for k, (s, n) in table.items()}

    seek_divers, seek_codes = set(), set()
    for f in session[:3]:
        m = meta.get(f.dive_id)
        if m and f.reward >= 0.6:
            if m.diver_id is not None:
                seek_divers.add(m.diver_id)
            seek_codes.add(m.code)
    return _Learned(
        personal=personal, sensitivity=sensitivity, evidence_days=len(days),
        diver=shrink(sums["diver"], 3.0, -0.3), code=shrink(sums["code"], 3.0, -0.3),
        family=shrink(sums["family"], 5.0, -0.2), height=shrink(sums["height"], 8.0, -0.2),
        diver_exposures=diver_exposures, dive_exposures=dive_exposures, dive_reward=dive_reward,
        recent_meta=[meta[f.dive_id] for f in session[:WINDOW] if f.dive_id in meta],
        seek_divers=seek_divers, seek_codes=seek_codes, session=session)


# --- Retrieval ---------------------------------------------------------------

def _explore_ids(db: Session, seed: str) -> list[int]:
    """Up to EXPLORE_ANCHORS * EXPLORE_WINDOW dive IDs following seeded
    anchors in the primary-key order, wrapping past the highest ID. Every ID
    is reachable from some seed. Gaps make the sample slightly uneven."""
    lo, hi = db.query(func.min(Dive.id), func.max(Dive.id)).one()
    if lo is None:
        return []
    span = hi - lo + 1
    anchors = sorted({lo + int(_hash01("explore", seed, i) * span) for i in range(EXPLORE_ANCHORS)})

    def windows(bounds):
        parts = []
        for k, (cond, n) in bounds.items():
            w = select(Dive.id).where(cond).order_by(Dive.id).limit(n).subquery()
            parts.append(select(literal(k).label("k"), w.c.id))
        return db.execute(union_all(*parts)).all() if parts else []

    rows = windows({k: (Dive.id >= a, EXPLORE_WINDOW) for k, a in enumerate(anchors)})
    found: dict[int, int] = {}
    for k, _id in rows:
        found[k] = found.get(k, 0) + 1
    rows += windows({k: (Dive.id < a, EXPLORE_WINDOW - found.get(k, 0))
                     for k, a in enumerate(anchors) if found.get(k, 0) < EXPLORE_WINDOW})
    return sorted({dive_id for _k, dive_id in rows})


def _window(db: Session, walk: Walk, order, size: int, after=None) -> list:
    """Raw (id, key) rows of listed, unserved dives through a partial index."""
    rows = select(Dive.id, order[0].element).where(*walk.listed)
    if walk.served is not None:
        rows = rows.where(Dive.id.not_in(walk.served))
    if after is not None:
        rows = rows.where(tuple_(Dive.dive_datetime, Dive.id) < tuple_(*after))
    return db.execute(rows.order_by(*order).limit(size)).all()


def _walk_recent(db: Session, base, walk: Walk) -> list[Dive]:
    """Up to RECENT eligible dives, newest first, from where the visit
    stopped. Reads at most SCAN_BUDGET listed rows, SCAN_WINDOW at a time."""
    newest = (Dive.dive_datetime.desc(), Dive.id.desc())
    walk.hits, walk.checked, walk.end = [], None, False
    found: list[Dive] = []
    after, read = walk.after, 0
    while len(found) < RECENT and read < SCAN_BUDGET:
        raw = _window(db, walk, newest, SCAN_WINDOW, after)
        read += len(raw)
        want = RECENT - len(found)
        hits = base.filter(Dive.id.in_([r[0] for r in raw])).order_by(*newest).limit(want).all() if raw else []
        found += hits
        walk.hits += [(d.dive_datetime, d.id) for d in hits]
        if hits and len(hits) == want:  # rows after the last hit are unchecked
            walk.checked = (hits[-1].dive_datetime, hits[-1].id)
            break
        if raw:
            walk.checked = after = tuple(raw[-1])[::-1]
        if len(raw) < SCAN_WINDOW:
            walk.end = True
            break
    return found


def _source(db: Session, base, walk: Walk, cond, order, want: int) -> list[Dive]:
    """Up to `want` eligible dives matching `cond`, in `order`. Eligibility
    (readiness, watched and hidden probes) runs per row, so it applies only
    to the raw listed IDs read here, never to every clip that matches: a
    viewer whose codes or divers match thousands of clips costs the same."""
    size = want * SOURCE_WINDOW
    raw = select(Dive.id).where(*walk.listed, cond)
    if walk.served is not None:
        raw = raw.where(Dive.id.not_in(walk.served))
    raw = raw.order_by(*order)
    found: list[Dive] = []
    for k in range(SOURCE_READS):
        ids = db.execute(raw.offset(k * size).limit(size)).scalars().all()
        if ids:
            found += base.filter(Dive.id.in_(ids)).order_by(*order).limit(want - len(found)).all()
        if len(found) >= want or len(ids) < size:
            break
    return found


def _retrieve(db: Session, query, ctx: ViewerContext, learned: _Learned, seed: str, now: datetime,
              walk: Walk) -> list[Dive]:
    # Keep private text and clip metadata out of the retrieval pool. The
    # delivery query hydrates only the chosen page through the library serializer.
    base = query.order_by(None).options(load_only(
        Dive.id, Dive.video_uuid, Dive.photos_asset_id, Dive.diver_id, Dive.dive_code,
        Dive.height, Dive.session_id, Dive.dive_datetime, Dive.performance_numeric,
        Dive.performance, Dive.is_smack, Dive.platform_type, Dive.is_sync,
    ))
    newest = (Dive.dive_datetime.desc(), Dive.id.desc())
    arrived = (func.coalesce(Dive.synced_at, Dive.created_at).desc(), Dive.id.desc())
    # Recent is the source that reaches every eligible clip over a visit;
    # new arrivals only look at the newest listed rows.
    latest = [r[0] for r in _window(db, walk, arrived, SCAN_WINDOW)]
    sources = [
        _walk_recent(db, base, walk),
        base.filter(Dive.id.in_(latest)).order_by(*arrived).limit(ARRIVALS),
    ]
    liked_divers = [d for d, v in sorted(learned.diver.items(), key=lambda kv: -kv[1]) if v > 0][:10]
    divers = list(dict.fromkeys(ctx.top_divers() + liked_divers))
    if divers:
        sources.append(_source(db, base, walk, Dive.diver_id.in_(divers), newest, SOCIAL_ROWS))
    sessions = list(ctx.shared_sessions)
    if sessions:
        sources.append(_source(db, base, walk, Dive.session_id.in_(sessions), newest, SESSION_ROWS))
    liked_codes = [c for c, v in sorted(learned.code.items(), key=lambda kv: -kv[1]) if v > 0][:10]
    codes = list(dict.fromkeys(ctx.meet.codes(20) + ctx.training.codes(20) + liked_codes))
    if codes:
        # Clear older references stay eligible next to new arrivals.
        sources.append(_source(db, base, walk, Dive.dive_code.in_(codes),
                               (Dive.performance_numeric.desc(), *newest), CODE_ROWS))
    sources.append(_source(db, base, walk, Dive.is_smack.is_(True), newest, SMACK_ROWS))
    if has_tables(db, "dive_likes"):
        engaged = select(DiveLike.dive_id).where(DiveLike.created_at >= now - timedelta(days=60))
        sources.append(_source(db, base, walk, Dive.id.in_(engaged), newest, ENGAGED_ROWS))
    # Seeded sample of the whole catalogue: lightly exposed clips and
    # unfamiliar divers get a chance, stable within a visit. Eligibility
    # applies to a bounded set of raw IDs, never to a scan of the pool.
    sample = _explore_ids(db, seed)
    if sample:
        sources.append(base.filter(Dive.id.in_(sample)).order_by(
            ((Dive.id % 104729) * 7919 + _salt(seed)) % 104729, Dive.id).limit(EXPLORE_ROWS))

    out, ids, media = [], set(), set()
    for q in sources:
        for dive in q if isinstance(q, list) else q.all():
            keys = {k for k in (dive.video_uuid and f"v:{dive.video_uuid}",
                                dive.photos_asset_id and f"a:{dive.photos_asset_id}") if k}
            if dive.id in ids or keys & media:
                continue  # one underlying video or source segment, once
            ids.add(dive.id)
            media |= keys
            out.append(dive)
    return out


# --- Features ----------------------------------------------------------------

def _counts(db: Session, user_id: int, ids: list[int]) -> tuple[dict, dict]:
    engagement: dict[int, float] = {}
    partners: dict[int, set] = {}

    def add(rows, weight):
        for dive_id, n in rows:
            engagement[dive_id] = engagement.get(dive_id, 0.0) + weight * n

    for start in range(0, len(ids), 400):
        chunk = ids[start:start + 400]
        if has_tables(db, "dive_likes"):
            add(db.query(DiveLike.dive_id, func.count(DiveLike.user_id)).filter(
                DiveLike.dive_id.in_(chunk), DiveLike.user_id != user_id).group_by(DiveLike.dive_id).all(), 1.0)
        if has_tables(db, "dive_reactions"):
            add(db.query(DiveReaction.dive_id, func.count(DiveReaction.user_id.distinct())).filter(
                DiveReaction.dive_id.in_(chunk), DiveReaction.user_id != user_id, DiveReaction.source == "app",
            ).group_by(DiveReaction.dive_id).all(), 1.0)
        if has_tables(db, "session_votes"):
            # A completed session vote marks a highlight.
            add(db.query(SessionVote.dive_id, func.count()).filter(
                SessionVote.dive_id.in_(chunk), SessionVote.user_id != user_id).group_by(SessionVote.dive_id).all(), 2.0)
        if has_tables(db, "dive_sync_pairs"):
            for dive_id, first, second in db.query(DiveSyncPair.dive_id, DiveSyncPair.first_diver_id,
                                                   DiveSyncPair.second_diver_id).filter(
                    DiveSyncPair.dive_id.in_(chunk), DiveSyncPair.conflict.is_(False)).all():
                partners[dive_id] = {d for d in (first, second) if d is not None}
    return engagement, partners


def _features(db: Session, dives: list[Dive], ctx: ViewerContext, learned: _Learned, user_id: int,
              now: datetime) -> list[list[float]]:
    engagement, partners = guarded(db, lambda: _counts(db, user_id, [d.id for d in dives]), ({}, {}))
    per_diver: dict[Optional[int], list[float]] = {}
    for d in dives:
        per_diver.setdefault(d.diver_id, []).append(engagement.get(d.id, 0.0))
    diver_mean = {k: sum(v) / len(v) for k, v in per_diver.items()}
    interest_families = ctx.training.families() | ctx.meet.families() | {k for k, v in learned.family.items() if v > 0}
    interest_heights = ctx.training.heights() | ctx.meet.heights() | {k for k, v in learned.height.items() if v > 0}
    any_interest = bool(interest_families or interest_heights)

    rows = []
    for d in dives:
        m = _meta(d)
        own = m.diver_id in ctx.own_divers or bool(partners.get(d.id, set()) & ctx.own_divers)
        # Social: decayed distinct interactions with this diver (or the other
        # half of a synchro pair) and recent shared practice.
        aff = max([ctx.affinity.get(x, 0.0) for x in {m.diver_id} | partners.get(d.id, set()) if x is not None] or [0.0])
        social = 0.0 if own else 1 - math.exp(-0.5 * aff)
        if not own and m.session_id in ctx.shared_sessions:
            social = max(social, 0.5 * ctx.shared_sessions[m.session_id])

        # Training: same code/height as recent own attempts (or a recent meet).
        # Before practice favour clear references; after it, the new attempts
        # of that session. Ungraded attempts are never treated as poor.
        match = ctx.training.match(m.code, m.height)
        formats = ctx.formats.get((m.code, m.height))
        if formats and d.platform_type and d.is_sync is not None and (d.platform_type, d.is_sync) not in formats:
            match *= .65
        reference = 1.0 if (d.performance_numeric or 0) >= 3 and not d.is_smack else 0.5
        training = match * (1 - 0.5 * ctx.practice_before + 0.5 * ctx.practice_before * reference)
        if ctx.last_session_id is not None and m.session_id == ctx.last_session_id:
            training = max(training, 0.55 + 0.45 * ctx.practice_after)

        competition = ctx.meet.match(m.code, m.height)

        # Discovery: someone the viewer barely knows, doing something next to
        # their demonstrated interests. Unseen clips get a chance with zero likes.
        if own or m.diver_id is None:
            discovery = 0.0
        else:
            novelty = 1 / (1 + learned.diver_exposures.get(m.diver_id, 0) / 3) * (1 - 0.8 * social)
            adjacency = (0.6 * (family(m.code) in interest_families) + 0.4 * (m.height in interest_heights)
                         if any_interest else 0.5)
            unseen = 1.0 if d.id not in learned.dive_exposures else 0.6
            discovery = novelty * unseen * (0.35 + 0.65 * adjacency)

        # Entertainment: distinct members who liked/reacted, highlights, both
        # absolute and relative to the diver's usual reception. A smack is
        # fun whatever its likes; other failed attempts get no bonus.
        n = engagement.get(d.id, 0.0)
        relative = n / (diver_mean.get(d.diver_id, 0.0) + 1.0)
        entertainment = 0.6 * (1 - math.exp(-n / 4)) + 0.4 * (1 - math.exp(-relative / 2))
        if d.is_smack:
            entertainment = max(entertainment, SMACK_FUN)
        elif (d.performance or "").upper() == "F":
            entertainment = 0.0
        rows.append([round(_clamp(v), 4) for v in (social, training, competition, discovery, entertainment)])
    return rows


# --- Influence and value -----------------------------------------------------

def _influence(ctx: ViewerContext, learned: _Learned, features: list[list[float]]) -> list[float]:
    n = len(SIGNALS)
    if not features:
        return [1 / n] * n
    pool_mean = [sum(r[k] for r in features) / len(features) for k in range(n)]
    available = [max(r[k] for r in features) >= 0.05 for k in range(n)]

    prior = [0.5 if ctx.affinity else 0.0, 0.3 if ctx.training else 0.0, 0.0, 0.3, 0.3]
    shrink = 1 / (1 + learned.evidence_days / 5)

    # Session intent: signed reward times how the reacted clip differed from
    # the eligible pool, decayed per action, cleared after inactivity.
    intent = [0.0] * n
    for i, f in enumerate(learned.session):
        w = SESSION_RETAIN ** i
        for k in range(n):
            intent[k] += w * f.reward * (f.features[k] - pool_mean[k])
    intent = [_clamp(2.5 * v, -2.0, 2.0) for v in intent]

    context = [0.0] * n
    practice = max(ctx.practice_before, ctx.practice_after)
    context[TRAINING] = 1.4 * practice * learned.sensitivity.get(TRAINING, 1.0)
    # A linked meet far away says little; preparation grows as it approaches.
    context[COMPETITION] = -1.0 + 2.8 * ctx.meet_proximity * learned.sensitivity.get(COMPETITION, 1.0)

    logits = [prior[k] * shrink + learned.personal[k] + intent[k] + context[k] for k in range(n)]
    live = [k for k in range(n) if available[k]]
    if not live:
        return [1 / n] * n
    top = max(logits[k] for k in live)
    exps = [math.exp(logits[k] - top) if available[k] else 0.0 for k in range(n)]
    total = sum(exps)
    return [e / total for e in exps]


def _base_values(dives, features, influence, learned: _Learned, seed: str, now: datetime,
                 moments: Optional[dict] = None) -> list[float]:
    explore = 0.10 / (1 + sum(learned.dive_exposures.values()) / 150) + 0.02
    values = []
    for d, f in zip(dives, features):
        m = _meta(d)
        v = sum(w * x for w, x in zip(influence, f))
        age = now - (d.dive_datetime or now)
        v += 0.08 * decay(age, 10)  # recent club moments
        if moments and d.id in moments:  # a first: why this clip matters
            v += MOMENT_BONUS.get(moments[d.id]["kind"], 0.0) * decay(age, MOMENT_HALF_LIFE)
        v += 0.12 * learned.diver.get(m.diver_id, 0.0) + 0.08 * learned.code.get(m.code, 0.0)
        v += 0.04 * learned.family.get(family(m.code), 0.0) + 0.03 * learned.height.get(m.height, 0.0)
        # Exploration among similarly promising clips, favouring uncertainty.
        uncertainty = 1 / (1 + learned.diver_exposures.get(m.diver_id, 0))
        v += explore * _hash01(seed, d.id) * (0.5 + 0.5 * uncertainty)
        seen = learned.dive_exposures.get(d.id, 0)
        if seen:
            liked = learned.dive_reward.get(d.id, 0.0) > 0.3
            v -= (0.04 if liked else 0.12) * min(seen, 3)
        values.append(v)
    return values


def _repeat_cost(m: _Meta, window: list[_Meta], picked_divers: dict, learned: _Learned) -> float:
    cost = 0.0
    relax_diver = 0.4 if m.diver_id in learned.seek_divers else 1.0
    relax_code = 0.4 if m.code in learned.seek_codes else 1.0
    for j, prev in enumerate(window[:WINDOW]):
        w = 0.7 ** j
        if m.diver_id is not None and m.diver_id == prev.diver_id:
            cost += 0.22 * w * relax_diver
        if m.code and m.code == prev.code and m.height == prev.height:
            cost += 0.12 * w * relax_code
        elif m.code and family(m.code) == family(prev.code):
            cost += 0.03 * w
        if m.session_id is not None and m.session_id == prev.session_id:
            cost += 0.05 * w
    extra = picked_divers.get(m.diver_id, 0) - 2
    if m.diver_id is not None and extra > 0:
        cost += 0.12 * extra * relax_diver  # keep one page from being one athlete
    return cost


def rank(db: Session, user: AppUser, query, history: list[Feedback], now: datetime, limit: int,
         seed: str, *, delivered_tail: Iterable[Dive] = (), walk: Optional[Walk] = None,
         context: Optional[ViewerContext] = None) -> list[Pick]:
    limit = max(0, min(int(limit), MAX_LIMIT))
    if limit == 0:
        return []
    feedback = _clean(history, now)
    ctx = context if context is not None else load_context(db, user, now)
    learned = _learn(db, feedback, now)
    dives = _retrieve(db, query, ctx, learned, str(seed), now, walk if walk is not None else Walk())
    if not dives:
        return []
    features = _features(db, dives, ctx, learned, user.id, now)
    influence = _influence(ctx, learned, features)
    moments = guarded(db, lambda: dive_moments.moments(db, dives), {})
    base = _base_values(dives, features, influence, learned, str(seed), now, moments)
    metas = [_meta(d) for d in dives]

    remaining = list(range(len(dives)))
    window = [_meta(d) for d in delivered_tail] or list(learned.recent_meta)  # newest first
    picked_divers: dict[Optional[int], int] = {}
    picks: list[Pick] = []
    while remaining and len(picks) < limit:
        best = max(remaining, key=lambda i: (base[i] - _repeat_cost(metas[i], window, picked_divers, learned),
                                             dives[i].id))
        remaining.remove(best)
        picks.append(Pick(dive=dives[best], features=list(features[best])))
        window.insert(0, metas[best])
        picked_divers[metas[best].diver_id] = picked_divers.get(metas[best].diver_id, 0) + 1
    return picks
