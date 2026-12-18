"""The monthly recap for administrators: how the club used the app last month,
each figure next to the month before.

Sent on the 1st after 08:00 Paris time by scripts/send_admin_recap.py (cron),
recorded in sent_emails (kind "admin_recap", already mirrored) so it goes out
once a month. The Admin page shows the same figures (GET /admin/recap).
Test accounts (club_followups.TEST_EMAIL_SUFFIXES) never count.
"""
from collections import Counter, defaultdict
from datetime import date, datetime, time, timedelta
from email.message import EmailMessage
from statistics import median
from typing import Callable, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import and_, func, or_, select, union_all
from sqlalchemy.orm import Session

from app.models.dive import Dive
from app.models.dive_social import DiveComment, DiveLike, DiveReaction
from app.models.dive_sync_pair import DiveSyncPair
from app.models.direct_message import DirectMessage
from app.models.reels import ReelImpression, ReelVisit
from app.models.sent_email import SentEmail
from app.models.session_clip_triage import ClipTriageEvent
from app.models.user_auth import AppUser, UserSession
from app.services import club_emails
from app.services import email_art as art
from app.services.club_followups import TEST_EMAIL_SUFFIXES
from app.services.dive_access import unscoped_reads

PARIS = ZoneInfo("Europe/Paris")
SEND_AT = time(8, 0)
KIND = "admin_recap"
TRIES = 3  # failed sends to one administrator before giving up for the month
DORMANT = timedelta(days=30)
RETURN_WINDOW = timedelta(hours=48)
HIDE_BIT = 64  # reels.Signal.hide
MONTHS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet", "août", "septembre", "octobre",
          "novembre", "décembre")


def month_start(day: date) -> date:
    return day.replace(day=1)


def previous_month(start: date) -> date:
    return month_start(start - timedelta(days=1))


def next_month(start: date) -> date:
    return month_start(start + timedelta(days=32))


def _bounds(start: date) -> tuple[datetime, datetime]:
    """A Paris calendar month as naive UTC datetimes, the database's clock."""
    def utc(day: date) -> datetime:
        return datetime.combine(day, time(0), PARIS).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)
    return utc(start), utc(next_month(start))


def _members():
    return and_(*[~func.lower(AppUser.email).like(f"%{suffix}") for suffix in TEST_EMAIL_SUFFIXES])


def _activity(lo: datetime, hi: datetime):
    """(user_id, at): every sign of someone using the app."""
    sources = [
        select(UserSession.user_id, UserSession.created_at).where(UserSession.created_at >= lo, UserSession.created_at < hi),
        select(UserSession.user_id, UserSession.last_used_at).where(UserSession.last_used_at >= lo, UserSession.last_used_at < hi),
        select(ReelVisit.user_id, ReelVisit.created_at).where(ReelVisit.created_at >= lo, ReelVisit.created_at < hi),
        select(DiveLike.user_id, DiveLike.created_at).where(DiveLike.created_at >= lo, DiveLike.created_at < hi),
        select(DiveReaction.user_id, DiveReaction.created_at).where(DiveReaction.created_at >= lo, DiveReaction.created_at < hi),
        select(DiveComment.user_id, DiveComment.created_at).where(DiveComment.created_at >= lo, DiveComment.created_at < hi),
        select(DirectMessage.sender_id, DirectMessage.created_at).where(DirectMessage.created_at >= lo, DirectMessage.created_at < hi),
        select(ClipTriageEvent.user_id, ClipTriageEvent.occurred_at).where(
            ClipTriageEvent.occurred_at >= lo, ClipTriageEvent.occurred_at < hi),
    ]
    rows = union_all(*sources).subquery()
    user, at = rows.c[0], rows.c[1]
    return select(user, at).where(user.in_(select(AppUser.id).where(_members())))


def _actors(db: Session, model, user_column, lo: datetime, hi: datetime) -> dict:
    counts = Counter(dict(db.execute(select(user_column, func.count()).where(
        model.created_at >= lo, model.created_at < hi, user_column.in_(select(AppUser.id).where(_members())),
    ).group_by(user_column)).all()))
    total = sum(counts.values())
    top = counts.most_common(1)[0][1] if counts else 0
    return {"count": total, "people": len(counts), "top_share": round(top / total, 2) if total else 0.0}


def figures(db: Session, start: date) -> dict:
    """Everything the recap says about the Paris month starting at ``start``."""
    from app.services.dive_moments import moments

    lo, hi = _bounds(start)
    with unscoped_reads(db):
        members = _members()
        accounts = db.execute(select(func.count()).where(AppUser.is_active.is_(True), members)).scalar()
        new = db.execute(select(func.count()).where(members, AppUser.created_at >= lo, AppUser.created_at < hi)).scalar()
        activity = db.execute(_activity(lo, hi + RETURN_WINDOW)).all()
        in_month = [(user, at) for user, at in activity if user is not None and at < hi]
        weeks: dict[int, set] = defaultdict(set)
        for user, at in in_month:
            weeks[(at - lo).days // 7].add(user)
        dormant = db.execute(select(AppUser.display_name, AppUser.email).where(
            AppUser.is_active.is_(True), members,
            or_(AppUser.last_connected_at.is_(None), AppUser.last_connected_at < hi - DORMANT),
        ).order_by(AppUser.display_name)).all()

        clips = db.execute(select(func.count()).where(Dive.created_at >= lo, Dive.created_at < hi,
                                                     Dive.video_uuid.is_not(None))).scalar()
        decision = ClipTriageEvent.data["action"].as_string()
        triaged = db.execute(select(func.count()).where(
            ClipTriageEvent.occurred_at >= lo, ClipTriageEvent.occurred_at < hi, ClipTriageEvent.event == "decision",
            decision.in_(("publish", "assign", "reject")))).scalar()
        pairs = db.execute(select(func.count()).where(
            DiveSyncPair.source == "reviewed", DiveSyncPair.updated_at >= lo, DiveSyncPair.updated_at < hi)).scalar()
        month_dives = db.query(Dive).filter(Dive.dive_datetime >= lo, Dive.dive_datetime < hi).all()
        firsts = Counter(m["kind"] for m in moments(db, month_dives).values())

        sent = db.execute(select(SentEmail.kind, SentEmail.ok, SentEmail.user_id, SentEmail.sent_at).where(
            SentEmail.sent_at >= lo, SentEmail.sent_at < hi, SentEmail.kind != KIND)).all()
        seen = defaultdict(list)
        for user, at in activity:
            seen[user].append(at)
        by_kind: dict[str, dict] = {}
        returned = reached = 0
        for kind, ok, user, at in sent:
            entry = by_kind.setdefault(kind.split(":")[0], {"sent": 0, "failed": 0})
            entry["sent" if ok else "failed"] += 1
            if ok and user is not None:
                reached += 1
                returned += any(at < when <= at + RETURN_WINDOW for when in seen.get(user, ()))

        visits = select(ReelVisit.id).where(ReelVisit.created_at >= lo, ReelVisit.created_at < hi,
                                            ReelVisit.user_id.in_(select(AppUser.id).where(members)))
        visit_count = db.execute(select(func.count()).select_from(visits.subquery())).scalar()
        # Clips watched per visit; visits with none are the zeros of the median.
        watched = db.execute(select(func.count()).where(
            ReelImpression.visit_id.in_(visits), ReelImpression.first_view.is_not(None),
        ).group_by(ReelImpression.visit_id)).scalars().all()
        watched = list(watched) + [0] * (visit_count - len(watched))
        hides = db.execute(select(func.count()).where(
            ReelImpression.visit_id.in_(visits), ReelImpression.signals.op("&")(HIDE_BIT) != 0)).scalar()

    return {
        "month": start.isoformat(),
        "members": {"accounts": accounts, "new": new, "active": len({user for user, _ in in_month}),
                    "weekly_active": [len(weeks.get(week, ())) for week in range(((hi - lo).days + 6) // 7)],
                    "dormant": [name or (email or "?").split("@")[0] for name, email in dormant]},
        "content": {"clips": clips, "triaged": triaged, "synchro_reviewed": pairs,
                    "moments": sum(firsts.values()), "moment_kinds": dict(firsts)},
        "social": {"reactions": _actors(db, DiveReaction, DiveReaction.user_id, lo, hi),
                   "likes": _actors(db, DiveLike, DiveLike.user_id, lo, hi),
                   "comments": _actors(db, DiveComment, DiveComment.user_id, lo, hi),
                   "messages": _actors(db, DirectMessage, DirectMessage.sender_id, lo, hi)},
        "emails": {"by_kind": by_kind, "returned_48h": round(returned / reached, 2) if reached else None},
        "for_you": {"visits": visit_count, "watched_per_visit": median(watched) if watched else 0,
                    "hides": hides},
    }


def recap(db: Session, start: date) -> dict:
    """The month and the one before, for the change on each figure."""
    return {"current": figures(db, start), "previous": figures(db, previous_month(start))}


# --- Email ---------------------------------------------------------------------

def _month_label(start: date) -> str:
    return f"{MONTHS[start.month - 1]} {start.year}"


def _change(now, before) -> str:
    if not isinstance(now, (int, float)) or not isinstance(before, (int, float)):
        return ""
    delta = now - before
    if not delta:
        return " (=)"
    shown = f"{delta:+.0%}" if isinstance(now, float) and now <= 1 and isinstance(before, float) else f"{delta:+g}"
    return f" ({shown})"


def _bars(values: list[int], labels: list[str]) -> Optional[bytes]:
    """Weekly active members as a bar chart, drawn like the club emails' art."""
    try:
        from PIL import Image, ImageDraw
        style = art.STYLE
        width, height, pad = 1120, 420, 60
        image = Image.new("RGB", (width, height), style.bottom)
        draw = ImageDraw.Draw(image)
        top = max(values or [0]) or 1
        slot = (width - 2 * pad) / max(len(values), 1)
        for index, value in enumerate(values):
            x0 = pad + index * slot + slot * 0.18
            x1 = pad + (index + 1) * slot - slot * 0.18
            y1 = height - pad - 30
            y0 = y1 - (height - 2 * pad - 60) * value / top
            draw.rounded_rectangle((x0, y0, x1, y1), radius=14, fill=style.accent)
            draw.text(((x0 + x1) / 2, y0 - 12), str(value), font=art._font(34), fill=style.ink, anchor="ms")
            draw.text(((x0 + x1) / 2, height - pad + 10), labels[index], font=art._font(26), fill=style.soft, anchor="ms")
        return art._png(image)
    except Exception:  # a missing font must not stop the recap
        return None


def render(data: dict, app_url: str) -> EmailMessage:
    now, before = data["current"], data["previous"]
    start = date.fromisoformat(now["month"])
    link = f"{app_url}/admin?tab=recap&month={start.isoformat()[:7]}"
    mail = club_emails._Mail(club_emails.STYLE, f"Le club sur Dive Analyser en {_month_label(start)}.")
    m, b = now["members"], before["members"]
    mail.say("Membres")
    mail.lines([
        ("Comptes actifs", f"{m['accounts']}{_change(m['accounts'], b['accounts'])}"),
        ("Nouveaux comptes", f"{m['new']}{_change(m['new'], b['new'])}"),
        ("Venus au moins une fois", f"{m['active']}{_change(m['active'], b['active'])}"),
    ])
    weekly = m["weekly_active"]
    chart = _bars(weekly, [f"S{i + 1}" for i in range(len(weekly))])
    mail.picture("weekly", chart, "Membres actifs par semaine : " + ", ".join(str(v) for v in weekly), link)
    if m["dormant"]:
        mail.say(f"Pas venus depuis 30 jours ({len(m['dormant'])}) : " + ", ".join(m["dormant"]))
    c, cb = now["content"], before["content"]
    mail.say("Plongeons")
    mail.lines([
        ("Clips ajoutés", f"{c['clips']}{_change(c['clips'], cb['clips'])}"),
        ("Clips triés", f"{c['triaged']}{_change(c['triaged'], cb['triaged'])}"),
        ("Synchros vérifiés", f"{c['synchro_reviewed']}{_change(c['synchro_reviewed'], cb['synchro_reviewed'])}"),
        ("Premières fois", f"{c['moments']}{_change(c['moments'], cb['moments'])}"),
    ])
    s, sb = now["social"], before["social"]
    names = {"reactions": "Réactions", "likes": "Bravos", "comments": "Commentaires", "messages": "Messages"}
    mail.say("Vie du club")
    mail.lines([(names[key], f"{s[key]['count']}{_change(s[key]['count'], sb[key]['count'])} · "
                 f"{s[key]['people']} personne(s)"
                 + (f", la plus active : {s[key]['top_share']:.0%}" if s[key]["people"] > 1 or s[key]["count"] else ""))
                for key in names])
    e = now["emails"]
    if e["by_kind"]:
        mail.say("Mails aux membres")
        mail.lines([(kind, f"{v['sent']} envoyés" + (f", {v['failed']} échecs" if v["failed"] else ""))
                    for kind, v in sorted(e["by_kind"].items())])
        if e["returned_48h"] is not None:
            mail.say(f"Revenus dans les 48 h : {e['returned_48h']:.0%}")
    f, fb = now["for_you"], before["for_you"]
    mail.say("Pour vous")
    mail.lines([
        ("Visites", f"{f['visits']}{_change(f['visits'], fb['visits'])}"),
        ("Clips regardés par visite (médiane)", f"{f['watched_per_visit']:g}"),
        ("Clips masqués", f"{f['hides']}{_change(f['hides'], fb['hides'])}"),
    ])
    mail.button("Voir dans Admin", link)
    return mail.build(f"Le mois de {_month_label(start)}", "Bonjour", f"{app_url}/account")


# --- Sending -------------------------------------------------------------------

def _waiting(db: Session, since: datetime) -> list[AppUser]:
    """Active administrators still owed this month's recap: no successful
    send since `since`, and fewer than TRIES failed ones (a dead address
    does not retry forever)."""
    with unscoped_reads(db):
        admins = db.query(AppUser).filter(AppUser.is_admin.is_(True), AppUser.is_active.is_(True),
                                          AppUser.email.is_not(None)).order_by(AppUser.id).all()
        rows = db.execute(select(SentEmail.user_id, SentEmail.ok).where(
            SentEmail.kind == KIND, SentEmail.sent_at >= since)).all()
    done = {user_id for user_id, ok in rows if ok}
    failed = Counter(user_id for user_id, ok in rows if not ok)
    return [a for a in admins if a.id not in done and failed[a.id] < TRIES
            and not (a.email or "").lower().endswith(TEST_EMAIL_SUFFIXES)]


def due_month(db: Session, now_utc: datetime) -> Optional[date]:
    """The month to recap, once it is the 1st (or later) after 08:00 Paris
    time and an administrator is still owed it; None otherwise."""
    paris = now_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(PARIS)
    this_month = month_start(paris.date())
    if paris.date() == this_month and paris.time() < SEND_AT:
        return None
    since, _ = _bounds(this_month)
    return previous_month(this_month) if _waiting(db, since) else None


def send(db: Session, now_utc: datetime, app_url: str, deliver: Callable[[EmailMessage, str], tuple[bool, str]],
         month: Optional[date] = None) -> int:
    """Send the recap to every administrator still owed it; the number sent."""
    start = month or due_month(db, now_utc)
    if start is None:
        return 0
    paris = now_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(PARIS)
    since, _ = _bounds(month_start(paris.date()))
    admins = _waiting(db, since)
    if not admins:
        return 0
    message = render(recap(db, start), app_url)
    sent = 0
    for admin in admins:
        ok, error = deliver(message, admin.email)
        db.add(SentEmail(kind=KIND, user_id=admin.id, to_name=admin.display_name or "", subject=message["Subject"],
                         ok=ok, error=(error or "")[:120] or None, raw=None, mirrored_at=now_utc))
        sent += bool(ok)
    db.commit()
    return sent
