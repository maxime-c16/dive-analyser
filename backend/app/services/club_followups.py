"""When each club email is due, and for whom.

The delivery email (scripts/send_batch_emails.py) logs the sessions it
covered. Everything here follows from that log and from what people did since:

- week: your week, on Monday morning: your plongeons, your firsts, who
  reacted (one line per person), views in For You, next to the week before;
- result: the plongeon du jour, a day after the vote went out;
- vote: pick the plongeon du jour, a day after delivery;
- next_session: the next training on the calendar, a day or two ahead;
- then_now: the same plongeon some months apart, when it got better.

One club email per person per ``THROTTLE``, in that order of priority, and
(user, kind, ref) is sent once (club_email_log). Every plongeon shown to a
recipient is one they may already see in the app.
"""
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import and_, case, extract, func, literal, or_, select, union_all
from sqlalchemy.orm import Session, aliased

from app.models.calendar import CalendarEvent, EventOccurrence, OccurrenceInterest
from app.models.dive import Dive
from app.models.diver import Diver
from app.models.dive_social import ClubEmailLog, DiveComment, DiveLike, DiveReaction, SessionVote
from app.models.session import Session as TrainingSession
from app.models.reels import ReelImpression, ReelVisit
from app.models.user_auth import AppUser, UserDiverAccess
from app.services import (calendar_access, calendar_launch, club_emails, dive_moments, dive_reactions, email_service,
                          session_email)
from app.services.dive_access import involving, owned_diver_ids, unscoped_reads, visible_dive_clause

logger = logging.getLogger(__name__)

THROTTLE = timedelta(hours=20)
REACTIONS_WINDOW = timedelta(days=3)
WEEK_FROM_HOUR, WEEK_UNTIL_DAY = 8, 2  # Monday 08:00 Paris; still sent until Wednesday if missed
WEEK_PEOPLE = 6                       # one line per person who reacted
PARIS = ZoneInfo("Europe/Paris")
VOTE_AFTER, VOTE_UNTIL = timedelta(hours=20), timedelta(days=4)
RESULT_AFTER, RESULT_UNTIL = timedelta(hours=20), timedelta(days=5)
MIN_VOTES = 2
NEXT_ACTIVE = timedelta(days=21)      # only people filmed recently
NEXT_EVERY = timedelta(days=6)
NEXT_FROM, NEXT_TO = timedelta(hours=20), timedelta(hours=60)
THEN_AFTER, THEN_UNTIL = timedelta(days=3), timedelta(days=10)
THEN_EVERY = timedelta(days=30)
THEN_GAP_MIN, THEN_GAP_MAX = 60, 400  # days between the two plongeons
WORDS = {"P": "Parfait", "G": "Bon", "M": "Moyen", "B": "Non satisfaisant", "F": "Manqué"}
_RANK = {letter: index for index, letter in enumerate("FBMGP")}
_MONTHS = ("janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc.")
_DAYS = ("lun.", "mar.", "mer.", "jeu.", "ven.", "sam.", "dim.")


@dataclass
class Due:
    kind: str
    ref: str
    message: EmailMessage


def log(db: Session, user_id: int, kind: str, ref: str, now: Optional[datetime] = None) -> None:
    """Record a send. Idempotent on (user, kind, ref)."""
    exists = db.query(ClubEmailLog.id).filter_by(user_id=user_id, kind=kind, ref=str(ref)).first()
    if exists is None:
        db.add(ClubEmailLog(user_id=user_id, kind=kind, ref=str(ref), sent_at=now or datetime.utcnow()))
    db.commit()


def _last(db: Session, user_id: int, kind: Optional[str] = None) -> Optional[datetime]:
    query = db.query(func.max(ClubEmailLog.sent_at)).filter(ClubEmailLog.user_id == user_id)
    # The delivery email is not throttled against: it answers a deposit.
    query = query.filter(ClubEmailLog.kind == kind) if kind else query.filter(ClubEmailLog.kind != "session")
    return query.scalar()


def _sent(db: Session, user_id: int, kind: str, ref) -> bool:
    return db.query(ClubEmailLog.id).filter_by(user_id=user_id, kind=kind, ref=str(ref)).first() is not None


def _name(user: AppUser) -> str:
    return user.display_name or user.email.split("@")[0]


def _photos(db: Session, dives: list[Dive]) -> dict[int, bytes]:
    return {int(cid.rpartition("-")[2]): data
            for cid, data, _subtype in email_service.posters_for_dives(db, dives, limit=len(dives))}


def _visible(db: Session, user: AppUser):
    return visible_dive_clause(owned_diver_ids(db, user.id), bool(user.is_admin), user.id)


def _delivered_sessions(db: Session, user_id: int, since: datetime, until: datetime) -> list[int]:
    rows = db.query(ClubEmailLog.ref).filter(
        ClubEmailLog.user_id == user_id, ClubEmailLog.kind == "session",
        ClubEmailLog.sent_at >= since, ClubEmailLog.sent_at <= until).order_by(ClubEmailLog.sent_at.desc())
    return [int(ref) for (ref,) in rows if ref.isdigit()]


def _session_label(db: Session, session_id: int) -> str:
    day = db.query(TrainingSession.date).filter(TrainingSession.id == session_id).scalar()
    return session_email.french_date(day) if day else ""


# --- reactions ---------------------------------------------------------------

# The E2E suite signs in as e2e-regression@local (docs/audits/UI-U8…). Its
# taps are tests: they never make anyone "react", and it gets no email.
TEST_EMAIL_SUFFIXES = ("@local",)


def _test_accounts():
    return select(AppUser.id).where(or_(*[func.lower(AppUser.email).like(f"%{suffix}")
                                          for suffix in TEST_EMAIL_SUFFIXES]))


def is_test_account(user: AppUser) -> bool:
    return (user.email or "").lower().endswith(TEST_EMAIL_SUFFIXES)


def _taps(owned, user_id: int, since: datetime, until: datetime):
    """Likes and reactions on ``owned`` plongeons by other people in [since, until): at, dive_id, actor, kind."""
    likes = select(DiveLike.created_at.label("at"), DiveLike.dive_id.label("dive_id"),
                   DiveLike.user_id.label("actor"), literal(dive_reactions.LIKE).label("kind")).join(
        Dive, Dive.id == DiveLike.dive_id).where(
        involving(owned), DiveLike.user_id != user_id, DiveLike.created_at >= since, DiveLike.created_at < until,
        DiveLike.user_id.notin_(_test_accounts()))
    reacts = select(DiveReaction.created_at, DiveReaction.dive_id, DiveReaction.user_id, DiveReaction.kind).join(
        Dive, Dive.id == DiveReaction.dive_id).where(
        involving(owned), DiveReaction.user_id != user_id, DiveReaction.created_at >= since,
        DiveReaction.created_at < until,
        DiveReaction.user_id.notin_(_test_accounts()))
    return union_all(likes, reacts).subquery("taps")

# --- your week -----------------------------------------------------------------

@dataclass
class _Week:
    dives: list
    moments: dict
    taps: dict        # actor -> (taps, plongeons tapped)
    tapped: dict      # dive_id -> taps
    comments: dict    # actor -> comments
    views: int
    viewers: int

    @property
    def reactions(self) -> int:
        return sum(count for count, _spread in self.taps.values())

    def idle(self) -> bool:
        return not (self.dives or self.taps or self.comments or self.views)


def week_bounds(now: datetime) -> Optional[tuple[datetime, datetime, str]]:
    """Last Monday to Sunday (Paris) as naive Paris times, and its ISO week; None
    before Monday 08:00 or after Wednesday. ``now`` is naive UTC."""
    local = now.replace(tzinfo=timezone.utc).astimezone(PARIS)
    if local.weekday() > WEEK_UNTIL_DAY or (local.weekday() == 0 and local.hour < WEEK_FROM_HOUR):
        return None
    monday = (local - timedelta(days=local.weekday())).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None)
    start = monday - timedelta(days=7)
    year, number, _day = start.isocalendar()
    return start, monday, f"{year}-W{number:02d}"


def _utc(local: datetime) -> datetime:
    return local.replace(tzinfo=PARIS).astimezone(timezone.utc).replace(tzinfo=None)


def _week(db: Session, owned, user_id: int, start: datetime, end: datetime) -> _Week:
    """What happened on ``owned`` plongeons from ``start`` to ``end`` (naive Paris
    times); every stored instant, dive_datetime included, is naive UTC."""
    since, until = _utc(start), _utc(end)
    dives = db.query(Dive).filter(involving(owned), Dive.is_lineup.is_(False), Dive.dive_datetime >= since,
                                  Dive.dive_datetime < until).order_by(Dive.dive_datetime, Dive.id).all()
    taps = _taps(owned, user_id, since, until)
    by_actor = {actor: (count, spread) for actor, count, spread in db.query(
        taps.c.actor, func.count(), func.count(func.distinct(taps.c.dive_id))).group_by(taps.c.actor)}
    by_dive = dict(db.query(taps.c.dive_id, func.count()).group_by(taps.c.dive_id).all())
    comments = dict(db.query(DiveComment.user_id, func.count()).join(Dive, Dive.id == DiveComment.dive_id).filter(
        involving(owned), DiveComment.user_id.isnot(None), DiveComment.user_id != user_id,
        DiveComment.user_id.notin_(_test_accounts()), DiveComment.created_at >= since,
        DiveComment.created_at < until).group_by(DiveComment.user_id).all())
    seen = db.query(ReelVisit.user_id.label("viewer"), ReelImpression.dive_id).join(
        ReelVisit, ReelVisit.id == ReelImpression.visit_id).join(Dive, Dive.id == ReelImpression.dive_id).filter(
        involving(owned), ReelVisit.user_id != user_id, ReelVisit.user_id.notin_(_test_accounts()),
        ReelImpression.first_view >= since, ReelImpression.first_view < until).distinct().subquery()
    views, viewers = db.query(func.count(), func.count(func.distinct(seen.c.viewer))).select_from(seen).one()
    return _Week(dives, dive_moments.moments(db, dives) if dives else {}, by_actor, by_dive, comments,
                 views or 0, viewers or 0)


def _plural(count: int, word: str, plural: str = "") -> str:
    return f"{count} {word if count == 1 else (plural or word + 's')}"


def week(db: Session, user: AppUser, now: datetime, app_url: str) -> Optional[Due]:
    bounds = week_bounds(now)
    if bounds is None:
        return None
    start, end, ref = bounds
    if _sent(db, user.id, "week", ref):
        return None
    owned = owned_diver_ids(db, user.id)
    if not owned:
        return None
    this = _week(db, owned, user.id, start, end)
    if this.idle():
        return None
    before = _week(db, owned, user.id, start - timedelta(days=7), start)

    # One line per person, most involved first.
    people = sorted(set(this.taps) | set(this.comments), key=lambda actor: (
        -(this.taps.get(actor, (0, 0))[0] + this.comments.get(actor, 0)), actor))
    names = {u.id: _name(u) for u in db.query(AppUser).filter(AppUser.id.in_(people or [-1]))}
    lines = []
    for actor in people[:WEEK_PEOPLE]:
        count, spread = this.taps.get(actor, (0, 0))
        parts = []
        if count:
            parts.append(_plural(count, "réaction") + (f" sur {_plural(spread, 'plongeon')}" if spread > 1 else ""))
        if this.comments.get(actor):
            parts.append(_plural(this.comments[actor], "commentaire"))
        lines.append((names.get(actor, "Quelqu’un"), " · ".join(parts)))

    by_id = {dive.id: dive for dive in this.dives}
    firsts = [{"id": dive_id, "kind": m["kind"], "dive_code": m["dive_code"], "height": m["height"]}
              for dive_id, m in this.moments.items()]
    firsts.sort(key=lambda m: (dive_moments.KINDS.index(m["kind"]), by_id[m["id"]].dive_datetime))
    shown_dives = [d for d in this.dives if dive_moments.countable_code(d.dive_code)] or this.dives
    best = sorted(shown_dives, key=lambda d: (
        d.id in this.moments and this.moments[d.id]["kind"] != "first_dive", this.tapped.get(d.id, 0),
        _RANK.get(d.performance, -1), d.dive_datetime))[-3:]
    shown = best + [by_id[m["id"]] for m in firsts[:1]]
    photos = _photos(db, list({d.id: d for d in shown}.values()))
    message = club_emails.render_week_email(
        recipient_name=_name(user), week_label=_week_label(start),
        this={"dives": len(this.dives), "firsts": len(firsts), "reactions": this.reactions + sum(this.comments.values()),
              "views": this.views, "viewers": this.viewers},
        before={"dives": len(before.dives), "reactions": before.reactions + sum(before.comments.values()),
                "views": before.views},
        best=[{"id": d.id, "dive_code": d.dive_code, "performance": d.performance} for d in best],
        firsts=firsts, people=lines, people_total=len(people),
        week_url=f"{app_url}/dives", settings_url=f"{app_url}/account", photos=photos)
    return Due("week", ref, message)


def _week_label(start: datetime) -> str:
    end = start + timedelta(days=6)
    if start.month == end.month:
        return f"{start.day} au {end.day} {_MONTHS[end.month - 1]}"
    return f"{start.day} {_MONTHS[start.month - 1]} au {end.day} {_MONTHS[end.month - 1]}"


# --- plongeon du jour ----------------------------------------------------------

def candidates(db: Session, user: AppUser, session_id: int, limit: int = 3) -> list[tuple[Dive, str]]:
    """The best plongeon of each other plongeur of the session that ``user`` may see."""
    owned = owned_diver_ids(db, user.id)
    return session_email.best_per_diver(
        db, [Dive.session_id == session_id, Dive.diver_id.notin_(owned or (-1,)), _visible(db, user)], limit)


def vote(db: Session, user: AppUser, now: datetime, app_url: str) -> Optional[Due]:
    for session_id in _delivered_sessions(db, user.id, now - VOTE_UNTIL, now - VOTE_AFTER):
        if _sent(db, user.id, "vote", session_id):
            continue
        found = [(dive, name) for dive, name in candidates(db, user, session_id)]
        photos = _photos(db, [dive for dive, _name_ in found])
        found = [(dive, name) for dive, name in found if dive.id in photos]
        if len(found) < 2:
            continue
        message = club_emails.render_vote_email(
            recipient_name=_name(user), session_label=_session_label(db, session_id),
            candidates=[{"id": d.id, "dive_code": d.dive_code, "diver_name": name} for d, name in found],
            vote_url=f"{app_url}/react#t={dive_reactions.mint_email_token(db, user.id)}",
            session_url=f"{app_url}/dives?clip={found[0][0].id}&scope=all",
            settings_url=f"{app_url}/account", photos=photos)
        return Due("vote", str(session_id), message)
    return None


def can_vote(db: Session, user: AppUser, dive: Dive, now: Optional[datetime] = None) -> bool:
    """A vote answers that session's vote email: one of its plongeons, before the result can go out."""
    if not _sent(db, user.id, "vote", dive.session_id):
        return False
    opened = db.query(func.min(ClubEmailLog.sent_at)).filter_by(kind="vote", ref=str(dive.session_id)).scalar()
    if opened is None or (now or datetime.utcnow()) > opened + RESULT_AFTER:
        return False
    return any(candidate.id == dive.id for candidate, _name_ in candidates(db, user, dive.session_id))


def cast_vote(db: Session, user: AppUser, dive: Dive) -> None:
    """One vote per member and session; voting again moves it."""
    row = db.get(SessionVote, (dive.session_id, user.id))
    if row is None:
        db.add(SessionVote(session_id=dive.session_id, user_id=user.id, dive_id=dive.id))
    else:
        row.dive_id, row.created_at = dive.id, datetime.utcnow()
    db.commit()


def winner(db: Session, session_id: int) -> Optional[tuple[Dive, int]]:
    """The plongeon du jour and its votes, once enough people voted. Ties go to the better plongeon."""
    in_session = SessionVote.session_id == session_id
    if (db.query(func.count()).select_from(SessionVote).filter(in_session).scalar() or 0) < MIN_VOTES:
        return None
    votes = func.count(SessionVote.user_id)
    row = db.query(Dive, votes).join(SessionVote, SessionVote.dive_id == Dive.id).filter(in_session).group_by(
        Dive.id).order_by(votes.desc(), Dive.performance_numeric.desc(), Dive.id).first()
    return (row[0], int(row[1])) if row else None


def result(db: Session, user: AppUser, now: datetime, app_url: str) -> Optional[Due]:
    for session_id in _delivered_sessions(db, user.id, now - RESULT_UNTIL - VOTE_UNTIL, now):
        if _sent(db, user.id, "result", session_id):
            continue
        opened = db.query(func.min(ClubEmailLog.sent_at)).filter_by(kind="vote", ref=str(session_id)).scalar()
        if opened is None or not (now - RESULT_UNTIL <= opened <= now - RESULT_AFTER):
            continue
        best = winner(db, session_id)
        if best is None:
            continue
        dive, votes = best
        mine = dive_reactions.is_own(db, user, dive)
        if not mine and dive_reactions.visible_to(db, user, dive.id) is None:
            continue
        name = db.query(Diver.display_name).filter(Diver.id == dive.diver_id).scalar() or ""
        message = club_emails.render_result_email(
            recipient_name=_name(user), session_label=_session_label(db, session_id),
            winner={"id": dive.id, "dive_code": dive.dive_code, "diver_name": name, "votes": votes}, is_winner=mine,
            dive_url=f"{app_url}/dives?clip={dive.id}&scope=all",
            react_url=f"{app_url}/react#t={dive_reactions.mint_email_token(db, user.id)}",
            settings_url=f"{app_url}/account", photos=_photos(db, [dive]))
        return Due("result", str(session_id), message)
    return None


# --- next session --------------------------------------------------------------

def next_session(db: Session, user: AppUser, now: datetime, app_url: str) -> Optional[Due]:
    if not calendar_launch.enabled(db):
        return None
    if not _delivered_sessions(db, user.id, now - NEXT_ACTIVE, now):
        return None
    last = _last(db, user.id, "next_session")
    if last is not None and last > now - NEXT_EVERY:
        return None
    row = calendar_access.visible_occurrences(db, user).filter(
        CalendarEvent.event_type == "training", CalendarEvent.status == "published",
        EventOccurrence.status == "scheduled", EventOccurrence.is_all_day.is_(False),
        EventOccurrence.starts_at >= now + NEXT_FROM, EventOccurrence.starts_at <= now + NEXT_TO,
    ).order_by(EventOccurrence.starts_at, EventOccurrence.id).first()
    if row is None:
        return None
    occurrence, event, _calendar = row
    if _sent(db, user.id, "next_session", occurrence.id) or db.get(OccurrenceInterest, (occurrence.id, user.id)):
        return None
    try:
        local = occurrence.starts_at.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(event.timezone))
    except Exception:
        local = occurrence.starts_at
    day = f"{_DAYS[local.weekday()]} {local.day} {_MONTHS[local.month - 1]}"
    hour = f"{local.hour} h" + (f" {local.minute:02d}" if local.minute else "")
    place = occurrence.venue_name or event.venue_name or event.title
    going = [_name(u) for u in db.query(AppUser).join(OccurrenceInterest, OccurrenceInterest.user_id == AppUser.id).filter(
        OccurrenceInterest.occurrence_id == occurrence.id, OccurrenceInterest.state == "interested",
        AppUser.id != user.id, AppUser.is_active.is_(True)).order_by(OccurrenceInterest.updated_at).limit(5)]
    owned = owned_diver_ids(db, user.id)
    recent = db.query(Dive).filter(Dive.diver_id.in_(owned or (-1,))).order_by(
        Dive.performance_numeric.desc(), Dive.dive_datetime.desc()).filter(
        Dive.dive_datetime >= now - NEXT_ACTIVE - timedelta(days=14)).limit(5).all()
    photos = _photos(db, recent)
    last_dive = next((d for d in recent if d.id in photos), None)
    answer = f"{app_url}/react#t={dive_reactions.mint_email_token(db, user.id)}&o={occurrence.id}"
    message = club_emails.render_next_session_email(
        recipient_name=_name(user), day_label=day, place_label=f"{hour} · {place}", going=going,
        last_dive={"id": last_dive.id, "dive_code": last_dive.dive_code} if last_dive else None,
        yes_url=f"{answer}&k=interested", no_url=f"{answer}&k=declined",
        calendar_url=f"{app_url}/calendar/o/{occurrence.id}", settings_url=f"{app_url}/account", photos=photos)
    return Due("next_session", str(occurrence.id), message)


def answer_occurrence(db: Session, user: AppUser, occurrence_id: int, state: str) -> Optional[dict]:
    """Record "j'y serai" / "pas cette fois" from an email link. None when it cannot apply."""
    from fastapi import HTTPException
    from app.services import calendar_events

    try:
        calendar_events.set_interest(db, user, occurrence_id, state)
        occurrence, event, _calendar = calendar_events.visible_occurrence(db, user, occurrence_id)
        db.commit()
    except HTTPException:
        db.rollback()
        return None
    return {"state": state, "title": event.title,
            "starts_at": occurrence.starts_at.isoformat() + "Z" if occurrence.starts_at else None}


# --- then and now --------------------------------------------------------------

def then_now(db: Session, user: AppUser, now: datetime, app_url: str) -> Optional[Due]:
    last = _last(db, user.id, "then_now")
    if last is not None and last > now - THEN_EVERY:
        return None
    sessions = _delivered_sessions(db, user.id, now - THEN_UNTIL, now - THEN_AFTER)
    owned = owned_diver_ids(db, user.id)
    if not sessions or not owned:
        return None
    ranked = list(_RANK)
    now_try, then_try = aliased(Dive), aliased(Dive)

    def rank(dive):
        return case(*[(dive.performance == letter, index) for letter, index in _RANK.items()])

    gain = rank(now_try) - rank(then_try)
    if db.get_bind().dialect.name == "postgresql":
        days = extract("epoch", now_try.dive_datetime - then_try.dive_datetime) / 86400
    else:
        days = func.julianday(now_try.dive_datetime) - func.julianday(then_try.dive_datetime)
    pair = and_(
        then_try.diver_id == now_try.diver_id, then_try.dive_code == now_try.dive_code,
        then_try.height == now_try.height, then_try.performance.in_(ranked),
        days >= THEN_GAP_MIN, days <= THEN_GAP_MAX)
    # Each recent plongeon's weakest earlier try (one row per recent plongeon), then the biggest gain.
    weakest = func.min(rank(then_try))
    found = db.query(now_try.id, (rank(now_try) - weakest).label("gain")).join(then_try, pair).filter(
        now_try.session_id.in_(sessions), now_try.diver_id.in_(owned), now_try.performance.in_(ranked),
    ).group_by(now_try.id, now_try.performance).having(rank(now_try) - weakest > 0).order_by(
        (rank(now_try) - weakest).desc(), rank(now_try).desc(), now_try.id.desc()).first()
    if found is None:
        return None
    current_id, gain = found
    before_id = db.query(then_try.id).join(now_try, pair).filter(
        now_try.id == current_id, rank(now_try) - rank(then_try) == gain).order_by(then_try.id).limit(1).scalar()
    before, current = db.get(Dive, before_id), db.get(Dive, current_id)
    photos = _photos(db, [before, current])
    if len(photos) < 2:
        return None
    months = max(2, round((current.dive_datetime - before.dive_datetime).days / 30))
    gap = f"{months} mois" if months < 12 else ("1 an" if months < 18 else f"{round(months / 12)} ans")

    def side(dive: Dive) -> dict:
        return {"id": dive.id, "when": _MONTHS[dive.dive_datetime.month - 1], "word": WORDS[dive.performance]}

    message = club_emails.render_then_now_email(
        recipient_name=_name(user), dive_code=current.dive_code, gap_label=gap, then=side(before), now=side(current),
        compare_url=f"{app_url}/compare?a={before.id}&b={current.id}", settings_url=f"{app_url}/account", photos=photos)
    return Due("then_now", str(current.id), message)


BUILDERS: tuple[Callable[[Session, AppUser, datetime, str], Optional[Due]], ...] = (
    week, result, vote, next_session, then_now)


def recipients(db: Session, now: datetime) -> list[int]:
    """People a follow-up could concern: delivered to lately, filmed lately, or reacted to lately."""
    delivered = {user_id for (user_id,) in db.query(ClubEmailLog.user_id).filter(
        ClubEmailLog.kind == "session", ClubEmailLog.sent_at >= now - NEXT_ACTIVE).distinct()}
    since = now - REACTIONS_WINDOW
    divers = {diver_id for model in (DiveLike, DiveReaction) for (diver_id,) in db.query(Dive.diver_id).join(
        model, model.dive_id == Dive.id).filter(model.created_at > since, Dive.diver_id.isnot(None)).distinct()}
    # Filmed in the last two weeks: their week is worth a look.
    divers |= {diver_id for (diver_id,) in db.query(Dive.diver_id).filter(
        Dive.dive_datetime > now - timedelta(days=14), Dive.diver_id.isnot(None)).distinct()}
    owners = {user_id for (user_id,) in db.query(UserDiverAccess.user_id).filter(
        UserDiverAccess.diver_id.in_(divers or (-1,)), UserDiverAccess.access_kind == "OWNER")}
    return sorted(delivered | owners)


def enabled_kinds(settings) -> Optional[tuple[str, ...]]:
    """Which follow-ups may go out: all of them, only the weekly one, or none."""
    if settings.session_email_enabled:
        return tuple(build.__name__ for build in BUILDERS)
    if settings.weekly_email_enabled:
        return ("week",)
    return None


def due_for(db: Session, user: AppUser, now: datetime, app_url: str,
            kinds: Optional[tuple[str, ...]] = None) -> Optional[Due]:
    """The one email this person should get now, if any (among ``kinds``; default all)."""
    if not user.is_active or not user.email or is_test_account(user) or not email_service.email_enabled(db, user.id):
        return None
    last = _last(db, user.id)
    if last is not None and last > now - THROTTLE:
        return None
    with unscoped_reads(db):
        for build in BUILDERS:
            if kinds is not None and build.__name__ not in kinds:
                continue
            try:
                due = build(db, user, now, app_url)
            except Exception:
                logger.exception("club email %s failed for user %s", build.__name__, user.id)
                db.rollback()
                continue
            if due is not None:
                return due
    return None
