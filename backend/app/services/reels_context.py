"""What the For You feed may know about one viewer, read only from their own rows.

Everything here is bounded, read-only and private to the ranker: no text
(notes, captions, comments, titles), no emotions and no scores leave this
module, only per-diver and per-code weights. Optional schema (calendar,
Series, meet results) is skipped when its tables are missing or the calendar
is off, so the feed falls back to history alone.

Evidence used:
- social: the viewer's own likes, app reactions (not email), comments (ids
  and dates only) and session votes, counted once per diver and session;
  members who reacted to the viewer's dives; divers from shared sessions;
  reviewed synchro partners; a weak start from current training group.
- training: the viewer's own recent attempts by code and height, the last
  session, nearby training occurrences they can see (weak evidence, never
  attendance) and, after a meet, the codes of their own linked result rows.
- competition: slots of the viewer's own Series linked to a visible,
  published, upcoming meet they have not declined.
"""
from __future__ import annotations

import logging
import math
import weakref
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Callable, Iterable, Optional, TypeVar

from sqlalchemy import func, inspect, or_, select, union_all
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.dive import Dive
from app.models.dive_social import DiveComment, DiveLike, DiveReaction, SessionVote
from app.models.dive_sync_pair import DiveSyncPair
from app.models.user_auth import AppUser, UserDiverAccess

log = logging.getLogger(__name__)
T = TypeVar("T")

OWN_HISTORY_DAYS = 120
OWN_HISTORY_ROWS = 400
SOCIAL_DAYS = 180
SOCIAL_ROWS = 600
SHARED_SESSIONS = 8
TOP_DIVERS = 40
PRACTICE_LOOKAHEAD = timedelta(hours=36)
PRACTICE_LOOKBACK = timedelta(hours=12)
MEET_HORIZON_DAYS = 60
MEET_RESULT_DAYS = 21
MAX_SERIES = 20

_READY: "weakref.WeakKeyDictionary[object, set[str]]" = weakref.WeakKeyDictionary()


@dataclass
class CodeInterest:
    """Weights by (code, height) with fast lookups for looser matches."""

    exact: dict[tuple[str, str], float] = field(default_factory=dict)

    def add(self, code: str, height: str, weight: float) -> None:
        if code and weight > 0:
            key = (code, height)
            self.exact[key] = max(self.exact.get(key, 0.0), 0.0) + weight

    def cap(self, weight_by_key: dict[tuple[str, str], float]) -> None:
        for key, weight in weight_by_key.items():
            self.exact[key] = max(self.exact.get(key, 0.0), weight)

    def normalized(self) -> "CodeMatcher":
        top = max(self.exact.values(), default=0.0)
        if top <= 0:
            return CodeMatcher({})
        return CodeMatcher({k: min(1.0, v / top) for k, v in self.exact.items()})

    def __bool__(self) -> bool:
        return bool(self.exact)


class CodeMatcher:
    """Exact code and height first, then the same code elsewhere, the same
    dive in another position, and finally the same group at that height."""

    TIERS = (1.0, 0.55, 0.4, 0.15)

    def __init__(self, weights: dict[tuple[str, str], float]):
        self.exact = weights
        self.code: dict[str, float] = {}
        self.number: dict[tuple[str, str], float] = {}
        self.family: dict[tuple[str, str], float] = {}
        for (code, height), w in weights.items():
            self.code[code] = max(self.code.get(code, 0.0), w)
            nk, fk = (dive_number(code), height), (family(code), height)
            self.number[nk] = max(self.number.get(nk, 0.0), w)
            self.family[fk] = max(self.family.get(fk, 0.0), w)

    def __bool__(self) -> bool:
        return bool(self.exact)

    def match(self, code: str, height: str) -> float:
        if not self.exact or not code:
            return 0.0
        a, b, c, d = self.TIERS
        return max(a * self.exact.get((code, height), 0.0), b * self.code.get(code, 0.0),
                   c * self.number.get((dive_number(code), height), 0.0),
                   d * self.family.get((family(code), height), 0.0))

    def codes(self, limit: int) -> list[str]:
        return [c for c, _ in sorted(self.code.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]]

    def families(self) -> set[str]:
        return {f for (f, _h) in self.family}

    def heights(self) -> set[str]:
        return {h for (_f, h) in self.family}


@dataclass
class ViewerContext:
    user_id: int
    own_divers: frozenset = frozenset()
    affinity: dict[int, float] = field(default_factory=dict)  # diver -> decayed distinct interactions
    shared_sessions: dict[int, float] = field(default_factory=dict)  # session -> recency 0..1
    training: CodeMatcher = field(default_factory=lambda: CodeMatcher({}))
    training_raw: CodeInterest = field(default_factory=CodeInterest)
    formats: dict[tuple[str, str], set[tuple[str, bool]]] = field(default_factory=dict)
    last_session_id: Optional[int] = None
    last_practice_at: Optional[datetime] = None
    practice_before: float = 0.0  # 0..1, an upcoming practice the viewer may attend
    practice_after: float = 0.0  # 0..1, a practice that just happened
    meet: CodeMatcher = field(default_factory=lambda: CodeMatcher({}))
    meet_proximity: float = 0.0  # 0..1, rises smoothly as the nearest linked meet approaches
    calendar_on: bool = False

    def top_divers(self, limit: int = TOP_DIVERS) -> list[int]:
        ranked = sorted(self.affinity.items(), key=lambda kv: (-kv[1], kv[0]))
        return [d for d, _ in ranked[:limit]]


# --- Optional schema -------------------------------------------------------

def has_tables(db: Session, *names: str) -> bool:
    """True when every table exists; only positive answers are cached, so an
    additive migration is picked up without a restart."""
    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)
    try:
        known = _READY.setdefault(engine, set())
    except TypeError:
        known = set()
    missing = [n for n in names if n not in known]
    if not missing:
        return True
    try:
        inspector = inspect(db.connection())
        for name in missing:
            if not inspector.has_table(name):
                return False
            known.add(name)
    except SQLAlchemyError:
        return False
    return True


def guarded(db: Session, fn: Callable[[], T], default: T) -> T:
    """Run an optional read; on error keep the outer transaction usable."""
    try:
        if db.get_bind().dialect.name == "sqlite":
            return fn()
        with db.begin_nested():
            return fn()
    except SQLAlchemyError as exc:  # never fail the feed for an optional signal
        log.warning("reels context: optional signal skipped (%s)", type(exc).__name__)
        return default


# --- Normalisation ---------------------------------------------------------

def norm_code(value) -> str:
    return "".join(str(value or "").split()).upper()


def norm_height(value) -> str:
    text = str(value or "").strip().lower().rstrip("m").strip()
    try:
        number = float(text)
    except ValueError:
        return text
    return f"{number:g}" if math.isfinite(number) else ""


def dive_number(code: str) -> str:
    return code[:-1] if code and code[-1] in "ABCD" else code


def family(code: str) -> str:
    return code[:1]


def decay(age: timedelta, half_life_days: float) -> float:
    days = max(age.total_seconds(), 0.0) / 86400.0
    return 0.5 ** (days / half_life_days)


def _chunks(values: Iterable[int], size: int = 400):
    values = list(values)
    for i in range(0, len(values), size):
        yield values[i:i + size]


# --- Readers ---------------------------------------------------------------

def _own_divers(db: Session, user_id: int) -> frozenset:
    rows = db.query(UserDiverAccess.diver_id).filter(
        UserDiverAccess.user_id == user_id, UserDiverAccess.access_kind == "OWNER").all()
    return frozenset(r[0] for r in rows)


def _divers_for_users(db: Session, user_ids: Iterable[int]) -> dict[int, list[int]]:
    out: dict[int, list[int]] = {}
    for chunk in _chunks(set(user_ids)):
        for uid, did in db.query(UserDiverAccess.user_id, UserDiverAccess.diver_id).filter(
                UserDiverAccess.user_id.in_(chunk), UserDiverAccess.access_kind == "OWNER").all():
            out.setdefault(uid, []).append(did)
    return out


def _own_history(db: Session, ctx: ViewerContext, now: datetime) -> None:
    if not ctx.own_divers:
        return
    since = now - timedelta(days=OWN_HISTORY_DAYS)
    rows = db.query(Dive.dive_code, Dive.height, Dive.dive_datetime, Dive.session_id,
                    Dive.platform_type, Dive.is_sync).filter(
        Dive.is_lineup.is_(False), Dive.diver_id.in_(list(ctx.own_divers)), Dive.dive_datetime >= since,
        Dive.dive_datetime <= now + timedelta(days=1),
    ).order_by(Dive.dive_datetime.desc(), Dive.id.desc()).limit(OWN_HISTORY_ROWS).all()
    interest = CodeInterest()
    sessions: dict[int, datetime] = {}
    for code, height, at, session_id, apparatus, sync in rows:
        key = (norm_code(code), norm_height(height))
        interest.add(*key, decay(now - at, 21))
        if apparatus and sync is not None:
            ctx.formats.setdefault(key, set()).add((apparatus, sync))
        if session_id not in sessions and len(sessions) < SHARED_SESSIONS:
            sessions[session_id] = at
    ctx.training = interest.normalized()
    if rows:
        ctx.last_practice_at = rows[0][2]
        ctx.last_session_id = rows[0][3]
        hours = (now - ctx.last_practice_at).total_seconds() / 3600
        if -1 <= hours <= 48:
            ctx.practice_after = math.exp(-max(hours, 0.0) / 18)
    ctx.shared_sessions = {sid: decay(now - at, 14) for sid, at in sessions.items()}
    ctx.training_raw = interest  # meet results add to it later


def _bump(affinity: dict[int, float], diver_id, weight: float, own: frozenset) -> None:
    if diver_id is not None and diver_id not in own and weight > 0:
        affinity[diver_id] = affinity.get(diver_id, 0.0) + weight


def _social(db: Session, ctx: ViewerContext, now: datetime) -> None:
    uid, since = ctx.user_id, now - timedelta(days=SOCIAL_DAYS)
    touched: dict[int, datetime] = {}

    def note(rows):
        for dive_id, at in rows:
            at = at or since  # undated legacy likes count as old
            if at > touched.get(dive_id, datetime.min):
                touched[dive_id] = at

    recent = lambda col: or_(col.is_(None), col >= since)
    if has_tables(db, "dive_likes"):
        note(db.query(DiveLike.dive_id, DiveLike.created_at).filter(
            DiveLike.user_id == uid, recent(DiveLike.created_at)).order_by(
            DiveLike.created_at.desc().nullslast(), DiveLike.dive_id).limit(SOCIAL_ROWS).all())
    if has_tables(db, "dive_reactions"):
        note(db.query(DiveReaction.dive_id, DiveReaction.created_at).filter(
            DiveReaction.user_id == uid, DiveReaction.source == "app", DiveReaction.created_at >= since,
        ).order_by(DiveReaction.created_at.desc()).limit(SOCIAL_ROWS).all())
    if has_tables(db, "dive_comments"):
        note(db.query(DiveComment.dive_id, DiveComment.created_at).filter(
            DiveComment.user_id == uid, DiveComment.created_at >= since,
        ).order_by(DiveComment.created_at.desc()).limit(SOCIAL_ROWS).all())
    if has_tables(db, "session_votes"):
        note(db.query(SessionVote.dive_id, SessionVote.created_at).filter(
            SessionVote.user_id == uid, SessionVote.created_at >= since,
        ).order_by(SessionVote.created_at.desc()).limit(SOCIAL_ROWS).all())

    affinity: dict[int, float] = {}
    # Many reactions on one clip, or several clips of one session, are one
    # interaction with that diver: count distinct sessions per diver.
    per_diver_session: dict[tuple[int, int], datetime] = {}
    for chunk in _chunks(touched):
        for dive_id, diver_id, session_id in db.query(Dive.id, Dive.diver_id, Dive.session_id).filter(
                Dive.id.in_(chunk)).all():
            if diver_id is None:
                continue
            key, at = (diver_id, session_id), touched[dive_id]
            if at > per_diver_session.get(key, datetime.min):
                per_diver_session[key] = at
    for (diver_id, _sid), at in per_diver_session.items():
        _bump(affinity, diver_id, decay(now - at, 30), ctx.own_divers)

    if ctx.own_divers:
        _reciprocal(db, ctx, now, since, affinity)
        _shared_practice(db, ctx, affinity)
        _synchro_partners(db, ctx, now, affinity)
    if ctx.calendar_on:
        guarded(db, lambda: _group_overlap(db, ctx, now, affinity), None)
    ctx.affinity = affinity


def _reciprocal(db, ctx, now, since, affinity) -> None:
    """Members who liked or reacted (in the app) to the viewer's own dives.

    One member's many likes and reactions in one session are one tie: rows
    are merged per member and session (latest interaction wins) before the
    bound, so a prolific member cannot crowd out other members."""
    own = list(ctx.own_divers)
    parts = []
    if has_tables(db, "dive_likes"):
        parts.append(select(DiveLike.user_id.label("user_id"), Dive.session_id.label("session_id"),
                            DiveLike.created_at.label("at")).join(Dive, Dive.id == DiveLike.dive_id).where(
            Dive.diver_id.in_(own), DiveLike.user_id != ctx.user_id,
            or_(DiveLike.created_at.is_(None), DiveLike.created_at >= since)))
    if has_tables(db, "dive_reactions"):
        parts.append(select(DiveReaction.user_id, Dive.session_id, DiveReaction.created_at).join(
            Dive, Dive.id == DiveReaction.dive_id).where(
            Dive.diver_id.in_(own), DiveReaction.user_id != ctx.user_id, DiveReaction.source == "app",
            DiveReaction.created_at >= since))
    if not parts:
        return
    rows = union_all(*parts).subquery()
    # max() skips undated legacy likes; a tie with only those counts as old.
    latest = func.max(rows.c.at)
    seen: dict[tuple[int, int], datetime] = {
        (user_id, session_id): at or since
        for user_id, session_id, at in db.execute(
            select(rows.c.user_id, rows.c.session_id, latest).group_by(rows.c.user_id, rows.c.session_id)
            .order_by(latest.desc().nullslast(), rows.c.user_id, rows.c.session_id.nullsfirst())
            .limit(SOCIAL_ROWS)).all()
    }
    if not seen:
        return
    divers = _divers_for_users(db, {u for u, _ in seen})
    for (user_id, _sid), at in seen.items():
        for diver_id in divers.get(user_id, ()):
            _bump(affinity, diver_id, 0.5 * decay(now - at, 30), ctx.own_divers)


def _shared_practice(db, ctx, affinity) -> None:
    if not ctx.shared_sessions:
        return
    rows = db.query(Dive.session_id, Dive.diver_id).filter(
        Dive.session_id.in_(list(ctx.shared_sessions)), Dive.diver_id.isnot(None),
    ).distinct().limit(400).all()
    for session_id, diver_id in rows:
        _bump(affinity, diver_id, 0.4 * ctx.shared_sessions.get(session_id, 0.0), ctx.own_divers)


def _synchro_partners(db, ctx, now, affinity) -> None:
    if not has_tables(db, "dive_sync_pairs"):
        return
    own = list(ctx.own_divers)
    rows = db.query(DiveSyncPair.first_diver_id, DiveSyncPair.second_diver_id, Dive.session_id,
                    Dive.dive_datetime).join(Dive, Dive.id == DiveSyncPair.dive_id).filter(
        DiveSyncPair.source == "reviewed", DiveSyncPair.conflict.is_(False),
        or_(DiveSyncPair.first_diver_id.in_(own), DiveSyncPair.second_diver_id.in_(own)),
    ).order_by(Dive.dive_datetime.desc()).limit(200).all()
    sessions: set[tuple[int, int]] = set()
    for first, second, session_id, at in rows:
        partner = second if first in ctx.own_divers else first
        if partner is None or (partner, session_id) in sessions:
            continue
        sessions.add((partner, session_id))
        _bump(affinity, partner, 1.5 * decay(now - at, 45), ctx.own_divers)


def _group_overlap(db, ctx, now, affinity) -> None:
    """Weak start: current training-group mates (never their plans)."""
    if not has_tables(db, "training_group_memberships", "club_memberships"):
        return
    from app.models.calendar import ClubMembership, TrainingGroupMembership
    today = now.date()
    current = lambda: (TrainingGroupMembership.effective_from <= today,
                       or_(TrainingGroupMembership.effective_to.is_(None), TrainingGroupMembership.effective_to > today))
    groups = [g for (g,) in db.query(TrainingGroupMembership.group_id).join(
        ClubMembership, ClubMembership.id == TrainingGroupMembership.club_membership_id).filter(
        TrainingGroupMembership.user_id == ctx.user_id, ClubMembership.status == "active", ClubMembership.ended_at.is_(None), *current()).limit(5).all()]
    if not groups:
        return
    mates = [u for (u,) in db.query(TrainingGroupMembership.user_id).join(
        ClubMembership, ClubMembership.id == TrainingGroupMembership.club_membership_id).filter(
        TrainingGroupMembership.group_id.in_(groups), TrainingGroupMembership.user_id != ctx.user_id,
        ClubMembership.status == "active", ClubMembership.ended_at.is_(None), *current()).limit(200).all()]
    for divers in _divers_for_users(db, mates).values():
        for diver_id in divers:
            _bump(affinity, diver_id, 0.3, ctx.own_divers)


def _calendar_on(db: Session) -> bool:
    if not has_tables(db, "calendars", "calendar_events", "event_occurrences", "club_memberships"):
        return False

    def read():
        from app.services.calendar_launch import enabled
        return bool(enabled(db))
    return guarded(db, read, False)


def _declined(db, user_id: int, occurrence_ids: list[int]) -> set[int]:
    from app.models.calendar import EventInvitation, EventOccurrence, OccurrenceAbsenceReport, OccurrenceInterest
    out: set[int] = set()
    if not occurrence_ids:
        return out
    # Declining an invitation preserves read access, but cancels its cue.
    if has_tables(db, "event_invitations"):
        out.update(o for (o,) in db.query(EventOccurrence.id).join(
            EventInvitation, EventInvitation.event_id == EventOccurrence.event_id
        ).filter(EventOccurrence.id.in_(occurrence_ids), EventInvitation.invitee_user_id == user_id,
                 EventInvitation.status == "declined").all())
    if has_tables(db, "occurrence_interests"):
        out |= {o for (o,) in db.query(OccurrenceInterest.occurrence_id).filter(
            OccurrenceInterest.user_id == user_id, OccurrenceInterest.occurrence_id.in_(occurrence_ids),
            OccurrenceInterest.state == "declined").all()}
    if has_tables(db, "occurrence_absence_reports"):
        out |= {o for (o,) in db.query(OccurrenceAbsenceReport.occurrence_id).filter(
            OccurrenceAbsenceReport.user_id == user_id, OccurrenceAbsenceReport.occurrence_id.in_(occurrence_ids),
            OccurrenceAbsenceReport.withdrawn_at.is_(None)).all()}
    return out


def _interested(db, user_id: int, occurrence_ids: list[int]) -> set[int]:
    from app.models.calendar import OccurrenceInterest
    if not occurrence_ids or not has_tables(db, "occurrence_interests"):
        return set()
    return {o for (o,) in db.query(OccurrenceInterest.occurrence_id).filter(
        OccurrenceInterest.user_id == user_id, OccurrenceInterest.occurrence_id.in_(occurrence_ids),
        OccurrenceInterest.state == "interested").all()}


def _practice_calendar(db, ctx, user: AppUser, now: datetime) -> None:
    """Visible training occurrences around now. A possible practice is weak
    evidence; an explicit 'interested' makes it stronger. Never attendance."""
    from app.models.calendar import CalendarEvent, EventOccurrence
    from app.services.calendar_access import visible_occurrences
    rows = visible_occurrences(db, user, now.date()).filter(
        CalendarEvent.event_type == "training", CalendarEvent.status == "published",
        EventOccurrence.status == "scheduled", EventOccurrence.cancelled_at.is_(None),
        EventOccurrence.window_end >= now - PRACTICE_LOOKBACK,
        EventOccurrence.window_start <= now + PRACTICE_LOOKAHEAD,
    ).order_by(EventOccurrence.window_start).limit(20).all()
    ids = [occ.id for occ, _e, _c in rows]
    declined, interested = _declined(db, ctx.user_id, ids), _interested(db, ctx.user_id, ids)
    for occ, _event, _cal in rows:
        if occ.id in declined:
            continue
        evidence = 1.0 if occ.id in interested else 0.5
        if occ.window_start > now:
            hours = (occ.window_start - now).total_seconds() / 3600
            ctx.practice_before = max(ctx.practice_before, evidence * math.exp(-max(hours - 1.0, 0.0) / 6))
        elif occ.window_end <= now:
            hours = (now - occ.window_end).total_seconds() / 3600
            ctx.practice_after = max(ctx.practice_after, 0.6 * evidence * math.exp(-hours / 6))


def _meets(db, ctx, user: AppUser, now: datetime) -> None:
    """The viewer's own Series linked to a visible, published, upcoming meet."""
    if not has_tables(db, "dive_series"):
        return
    from app.models.calendar import CalendarEvent, EventOccurrence
    from app.models.dive_series import DiveSeries
    from app.services.calendar_access import visible_events
    series = db.query(DiveSeries.event_id, DiveSeries.height, DiveSeries.slots).filter(
        DiveSeries.owner_user_id == ctx.user_id, DiveSeries.event_id.isnot(None),
    ).order_by(DiveSeries.updated_at.desc()).limit(MAX_SERIES).all()
    event_ids = sorted({s.event_id for s in series})
    if not event_ids:
        return
    visible = {e for (e,) in visible_events(db, user, now.date()).filter(
        CalendarEvent.id.in_(event_ids), CalendarEvent.event_type == "competition", CalendarEvent.status == "published",
        CalendarEvent.cancelled_at.is_(None)).with_entities(CalendarEvent.id).all()}
    if not visible:
        return
    occs = db.query(EventOccurrence.id, EventOccurrence.event_id, EventOccurrence.window_start,
                    EventOccurrence.window_end).filter(
        EventOccurrence.event_id.in_(sorted(visible)), EventOccurrence.status == "scheduled",
        EventOccurrence.cancelled_at.is_(None), EventOccurrence.window_end > now,
        EventOccurrence.window_start <= now + timedelta(days=MEET_HORIZON_DAYS),
    ).order_by(EventOccurrence.window_start).limit(100).all()
    declined = _declined(db, ctx.user_id, [o.id for o in occs])
    proximity: dict[int, float] = {}
    for occ in occs:
        if occ.id in declined:
            continue
        days = (occ.window_start - now).total_seconds() / 86400
        value = 1.0 if days <= 0 else math.exp(-days / 10)
        proximity[occ.event_id] = max(proximity.get(occ.event_id, 0.0), value)
    if not proximity:
        return
    top = max(proximity.values())
    slots: dict[tuple[str, str], float] = {}
    for s in series:
        scale = proximity.get(s.event_id, 0.0) / top
        if scale <= 0:
            continue
        height = norm_height(s.height)
        for slot in s.slots if isinstance(s.slots, list) else []:
            if not isinstance(slot, dict):
                continue
            choices = [(slot.get("code"), 1.0)] + [
                (alt.get("code"), 0.5) for alt in slot.get("alternatives") or [] if isinstance(alt, dict)]
            for code, weight in choices:
                code = norm_code(code)
                if code:  # blank slots are draft placeholders
                    key = (code, height)
                    slots[key] = max(slots.get(key, 0.0), weight * scale)
    if slots:
        ctx.meet, ctx.meet_proximity = CodeMatcher(slots), top


def _meet_results(db, ctx, user, now: datetime) -> None:
    """After a meet: the codes and heights of the viewer's own linked result
    rows point to comparable practice. Points are never used."""
    if not has_tables(db, "meet_results", "meet_result_events", "meet_result_entries", "meet_result_dives"):
        return
    from app.models.meet_results import MeetResult, MeetResultDive, MeetResultEntry, MeetResultEvent
    from app.models.calendar import CalendarEvent
    from app.services.calendar_access import visible_events
    visible = visible_events(db, user, now.date()).filter(
        CalendarEvent.event_type == "competition", CalendarEvent.status == "published",
    ).with_entities(CalendarEvent.id)
    since = now - timedelta(days=MEET_RESULT_DAYS)
    rows = db.query(MeetResultDive.dive_code, MeetResultDive.height, MeetResult.meet_date, MeetResult.imported_at).join(
        MeetResultEntry, MeetResultEntry.id == MeetResultDive.entry_id).join(
        MeetResultEvent, MeetResultEvent.id == MeetResultEntry.event_id).join(
        MeetResult, MeetResult.id == MeetResultEvent.result_id).filter(
        MeetResultEntry.user_id == ctx.user_id, MeetResult.imported_at >= since,
        MeetResult.calendar_event_id.in_(visible),
    ).order_by(MeetResult.imported_at.desc(), MeetResultDive.id).limit(60).all()
    interest = ctx.training_raw
    top = max(interest.exact.values(), default=1.0)
    extra: dict[tuple[str, str], float] = {}
    for code, height, meet_date, imported_at in rows:
        when = datetime.combine(meet_date, datetime.min.time()) if meet_date else imported_at
        if when < since or when > now + timedelta(days=1):
            continue
        key = (norm_code(code), norm_height(height))
        extra[key] = max(extra.get(key, 0.0), 0.6 * top * decay(now - when, 10))
    if extra:
        interest.cap(extra)
        ctx.training = interest.normalized()


def load_context(db: Session, user: AppUser, now: datetime) -> ViewerContext:
    ctx = ViewerContext(user_id=user.id)
    ctx.own_divers = guarded(db, lambda: _own_divers(db, user.id), frozenset())
    ctx.calendar_on = _calendar_on(db)
    guarded(db, lambda: _own_history(db, ctx, now), None)
    guarded(db, lambda: _social(db, ctx, now), None)
    if ctx.calendar_on:
        guarded(db, lambda: _practice_calendar(db, ctx, user, now), None)
        guarded(db, lambda: _meets(db, ctx, user, now), None)
        guarded(db, lambda: _meet_results(db, ctx, user, now), None)
    return ctx
