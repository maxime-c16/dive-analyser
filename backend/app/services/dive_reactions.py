"""One-tap reactions on a plongeon (the club's catalog), from the app or from an email link.

A reaction never changes the dive and never grants access: callers resolve
the dive through the member read scope (app) or ``visible_to`` (email link).
The owner is told once per (member, dive) a day, so a burst of taps is one
inbox row.
"""
import logging
import secrets
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.dive import Dive
from app.models.dive_share import DiveGuest
from app.models.dive_social import DiveComment, DiveLike, DiveReaction, EmailActionToken
from app.models.notification import Notification
from app.models.user_auth import AppUser, UserDiverAccess
from app.services import notification_service, reaction_catalog, sessions
from app.services.dive_access import owned_diver_ids, unscoped_reads, visible_dive_clause
from app.services.member_avatar import avatar_identity

logger = logging.getLogger(__name__)

LIKE = "like"
REACTION_KINDS = reaction_catalog.KINDS
# What an email link may record: the heart plus every reaction of the catalog.
EMAIL_KINDS = (LIKE, *REACTION_KINDS)
EMAIL_TOKEN_TTL = timedelta(days=14)
NOTIFY_WINDOW = timedelta(hours=24)
# Notifications and emails say these ("👏 Bravo", "✨ Propre").
LABELS = {LIKE: "👏 Bravo", **{kind: reaction_catalog.label(kind) for kind in REACTION_KINDS}}


def summary(db: Session, dive_id: int, user_id: Optional[int]) -> dict:
    """{kind: {count, mine}} for the reactions this plongeon has, in catalog order (no zeros)."""
    counts = dict(
        db.query(DiveReaction.kind, func.count())
        .filter(DiveReaction.dive_id == dive_id)
        .group_by(DiveReaction.kind)
        .all()
    )
    mine = set()
    if user_id is not None:
        mine = {
            kind for (kind,) in db.query(DiveReaction.kind).filter_by(dive_id=dive_id, user_id=user_id)
        }
    return {kind: {"count": int(counts.get(kind, 0)), "mine": kind in mine}
            for kind in REACTION_KINDS if counts.get(kind) or kind in mine}


RECENT_LIMIT = 5
PEOPLE_LIMIT = 200
NO_AVATAR = {"avatar_url": None, "avatar_hud": "reticle"}


def _member(user: AppUser) -> dict:
    return {"user_id": user.id, "name": user.display_name or "Membre", **avatar_identity(user)}


def _latest_reactors(db: Session, dive_id: int, limit: int):
    """The members who reacted last: one row per member, with their latest time."""
    return (
        db.query(DiveReaction.user_id, func.max(DiveReaction.created_at).label("at"))
        .filter(DiveReaction.dive_id == dive_id, DiveReaction.kind.in_(REACTION_KINDS))
        .group_by(DiveReaction.user_id)
        .order_by(func.max(DiveReaction.created_at).desc(), DiveReaction.user_id)
        .limit(limit)
        .subquery()
    )


def _latest_comment_ids(db: Session, dive_id: int, author, limit: int) -> list[int]:
    """Each author's latest top-level comment, newest authors first."""
    rows = (
        db.query(func.max(DiveComment.id))
        .filter(DiveComment.dive_id == dive_id, DiveComment.parent_id.is_(None), author.isnot(None))
        .group_by(author)
        .order_by(func.max(DiveComment.id).desc())
        .limit(limit)
        .all()
    )
    return [comment_id for (comment_id,) in rows]


def recent(db: Session, dive_id: int) -> list[dict]:
    """Who reacted or commented last, newest first (the viewer's bandeau).

    One item per person, their latest reaction or top-level comment, so one
    busy member never hides the others: each source is reduced to one row per
    person in SQL before the newest five are kept. Guests (shared-link
    comments) carry no photo.
    """
    latest = _latest_reactors(db, dive_id, RECENT_LIMIT)
    reactions = (
        db.query(DiveReaction, AppUser)
        .join(latest, (DiveReaction.user_id == latest.c.user_id) & (DiveReaction.created_at == latest.c.at))
        .join(AppUser, AppUser.id == DiveReaction.user_id)
        .filter(DiveReaction.dive_id == dive_id, DiveReaction.kind.in_(REACTION_KINDS))
        .all()
    )
    comment_ids = (_latest_comment_ids(db, dive_id, DiveComment.user_id, RECENT_LIMIT)
                   + _latest_comment_ids(db, dive_id, DiveComment.guest_id, RECENT_LIMIT))
    comments = (
        db.query(DiveComment, AppUser, DiveGuest.display_name)
        .outerjoin(AppUser, AppUser.id == DiveComment.user_id)
        .outerjoin(DiveGuest, DiveGuest.id == DiveComment.guest_id)
        .filter(DiveComment.id.in_(comment_ids))
        .all()
    ) if comment_ids else []
    # The person key stays internal: a guest's id tells apart two guests who
    # chose the same name, without sending the id to viewers.
    items = [
        (row.created_at, user.id, {"type": "reaction", "kind": row.kind, **_member(user)})
        for row, user in reactions
    ] + [
        (row.created_at, user.id if user is not None else ("guest", row.guest_id), {
            "type": "comment", "comment_id": row.id, "body": row.body[:140],
            **(_member(user) if user is not None else {"user_id": None, "name": guest or "Invité", **NO_AVATAR}),
        })
        for row, user, guest in comments
    ]
    items.sort(key=lambda item: item[0], reverse=True)
    latest_items: list[tuple] = []
    seen: set = set()
    for at, person, item in items:
        if person in seen:
            continue
        seen.add(person)
        latest_items.append((at, item))
        if len(latest_items) == RECENT_LIMIT:
            break
    return [dict(item, at=at.isoformat() + "Z") for at, item in latest_items]


def people(db: Session, dive_id: int) -> list[dict]:
    """Who reacted and with what: one row per member, newest first, kinds in tap order.

    The members are chosen in SQL (at most PEOPLE_LIMIT, more than a club
    has), then every reaction of theirs is read, so none is cut off.
    """
    latest = _latest_reactors(db, dive_id, PEOPLE_LIMIT)
    rows = (
        db.query(DiveReaction, AppUser, latest.c.at)
        .join(latest, DiveReaction.user_id == latest.c.user_id)
        .join(AppUser, AppUser.id == DiveReaction.user_id)
        .filter(DiveReaction.dive_id == dive_id, DiveReaction.kind.in_(REACTION_KINDS))
        .order_by(latest.c.at.desc(), DiveReaction.user_id, DiveReaction.created_at)
        .all()
    )
    by_user: dict[int, dict] = {}
    for row, user, at in rows:
        person = by_user.get(user.id)
        if person is None:
            person = by_user[user.id] = {**_member(user), "kinds": [], "at": at.isoformat() + "Z"}
        person["kinds"].append(row.kind)
    return list(by_user.values())


def set_reaction(
    db: Session, *, user: AppUser, dive: Dive, kind: str, on: bool = True, source: str = "app"
) -> list[Notification]:
    """Idempotently add or remove one reaction.

    Returns the owner notifications a new reaction created (push deferred:
    request callers hand them to notification_service.schedule_push).
    """
    model = DiveLike if kind == LIKE else DiveReaction
    if kind != LIKE and kind not in REACTION_KINDS:
        raise ValueError(f"Unknown reaction: {kind}")
    key = dict(dive_id=dive.id, user_id=user.id) if kind == LIKE else dict(dive_id=dive.id, user_id=user.id, kind=kind)
    existing = db.query(model).filter_by(**key).first()
    if on == (existing is not None):
        return []
    if not on:
        db.delete(existing)
        db.commit()
        return []
    db.add(model(**key) if kind == LIKE else model(**key, source=source))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()  # A concurrent identical tap already stored it.
        return []
    return notify_owner(db, actor=user, dive=dive, kind=kind)


def notify_owner(db: Session, *, actor: AppUser, dive: Dive, kind: str) -> list[Notification]:
    """Tell the plongeur's accounts, at most once per (actor, dive) a day."""
    if dive.diver_id is None:
        return []
    try:
        name = actor.display_name or actor.email.split("@")[0]
        title = f"{name} a réagi à ton {dive.dive_code}"
        recent = (
            db.query(Notification.id)
            .filter(
                Notification.type == "dive_reaction",
                Notification.dive_id == dive.id,
                Notification.title == title,
                Notification.created_at >= datetime.utcnow() - NOTIFY_WINDOW,
            )
            .first()
        )
        if recent is not None:
            return []
        return notification_service.notify_owners_for_diver(
            db,
            diver_id=dive.diver_id,
            exclude_user_id=actor.id,
            type="dive_reaction",
            title=title,
            body=LABELS[kind],
            dive_id=dive.id,
            defer_push=True,
        )
    except Exception:
        logger.exception("reaction notification failed for dive %s", dive.id)
        try:
            db.rollback()
        except Exception:
            pass
        return []


def visible_to(db: Session, user: AppUser, dive_id: int) -> Optional[Dive]:
    """The dive if this member may see it, resolved without a browser session."""
    with unscoped_reads(db):
        clause = visible_dive_clause(owned_diver_ids(db, user.id), bool(user.is_admin), user.id)
        return db.query(Dive).filter(Dive.id == dive_id, clause).first()


def is_own(db: Session, user: AppUser, dive: Dive | None) -> bool:
    if dive is None or dive.diver_id is None:
        return False
    return db.query(UserDiverAccess.id).filter_by(user_id=user.id, diver_id=dive.diver_id).first() is not None


def mint_email_token(db: Session, user_id: int) -> str:
    """Raw token for one email's reaction links (returned once, hash stored).

    Flushed, not committed: the sender commits it with the send (a dry run
    rolls it back).
    """
    raw = secrets.token_urlsafe(32)
    db.add(EmailActionToken(
        user_id=user_id,
        token_hash=sessions.hash_session_token(raw),
        expires_at=datetime.utcnow() + EMAIL_TOKEN_TTL,
    ))
    db.flush()
    return raw


def user_for_email_token(db: Session, raw: Optional[str]) -> Optional[AppUser]:
    if not raw or len(raw) > 512:
        return None
    row = db.query(EmailActionToken).filter_by(token_hash=sessions.hash_session_token(raw)).one_or_none()
    if row is None or row.expires_at <= datetime.utcnow():
        return None
    user = db.get(AppUser, row.user_id)
    return user if user is not None and user.is_active else None
