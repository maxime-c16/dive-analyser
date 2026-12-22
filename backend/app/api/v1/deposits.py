"""Deposit batches: review, accept and magic-link claim ("Récupérer mes plongeons").

- Owners list their pending batches, review each clip (edit code / height /
  personal notes) and accept one by one or all at once.
- The depositor (mac-agent operator account or admin on behalf) keeps
  read/manage access to their own pending deposits; admins see every
  pending batch for triage.
- The batch email button carries a single-use claim token: the GET claim
  page only previews (email prefetchers must not burn the link), the POST
  consumes it and sets a normal session cookie.

Out-of-scope dives read as 404 (anti-oracle), like the rest of the member
surface. With USER_AUTH_ENABLED=false every route reads as 404.
"""

import logging
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import and_, false, func, or_, select
from sqlalchemy.orm import Session

from app.api.v1.auth import _origin_allowed, _set_session_cookie, get_current_user
from app.config import get_settings
from app.database import get_db
from app.models.deposit_batch import BatchEmailOutbox, EvaluatorNote
from app.models.dive import Dive
from app.models.diver import Diver
from app.services import claim_tokens, deposit_batches, email_service, sessions
from app.services.dive_access import unscoped_reads as _unscoped

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/deposits", tags=["deposits"])


def _require_claim_enabled() -> None:
    """Magic links only exist where accounts exist."""
    if not get_settings().user_auth_enabled:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Not found")


def _batch_permission(
    db: Session, user, batch_id: str, diver_id: Optional[int] = None
) -> list[Dive]:
    """Pending dives of one batch (and diver) visible to this user (else 404).

    A batch id can span several divers (agent-day batches) and the listing and
    the emails are per diver, so the review scopes to one diver. Without
    ``diver_id`` a batch that spans several visible divers is ambiguous (400)
    rather than silently merging their clips.
    """
    query = db.query(Dive).filter(Dive.batch_id == batch_id, Dive.accepted_at.is_(None))
    if diver_id is not None:
        query = query.filter(Dive.diver_id == diver_id)
    query = query.order_by(Dive.dive_datetime.desc(), Dive.id.desc()).limit(500)
    if user.is_admin:
        with _unscoped(db):
            dives = query.all()
        visible = dives
    else:
        visible = [d for d in query.all() if deposit_batches.user_can_review_dive(db, user, d)]
    if not visible:
        raise HTTPException(404, "Batch not found")
    if diver_id is None and len({d.diver_id for d in visible}) > 1:
        raise HTTPException(400, "diver_id is required for a batch with several divers")
    return visible


def _serialize_dive(
    db: Session, dive: Dive, notes_by_dive: Optional[dict[int, str]] = None
) -> dict:
    if notes_by_dive is None:
        note = db.query(EvaluatorNote).filter_by(dive_id=dive.id).one_or_none()
        note_comment = note.comment if note else None
    else:
        note_comment = notes_by_dive.get(dive.id)
    author = None
    if dive.deposited_by_user_id is not None:
        from app.models.user_auth import AppUser

        author = db.get(AppUser, dive.deposited_by_user_id)
    return {
        "id": dive.id,
        "batch_id": dive.batch_id,
        "diver_id": dive.diver_id,
        "dive_code": dive.dive_code,
        "height": dive.height,
        "performance": dive.performance,
        "phase1_performance": dive.phase1_performance,
        "phase2_performance": dive.phase2_performance,
        "dive_datetime": dive.dive_datetime.isoformat() if dive.dive_datetime else None,
        "video_uuid": dive.video_uuid,
        "notes": dive.notes,
        "visibility": dive.visibility,
        "share_on_accept": dive.share_on_accept,
        "accepted_at": dive.accepted_at.isoformat() if dive.accepted_at else None,
        "pending_acceptance": dive.accepted_at is None,
        "deposited_by": author.display_name if author else None,
        "evaluator_note": note_comment,
    }


@router.get("/pending")
def list_pending_batches(
    limit: int = Query(default=deposit_batches.PENDING_BATCH_LIMIT, ge=1, le=deposit_batches.PENDING_BATCH_LIMIT),
    offset: int = Query(default=0, ge=0),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    if user.is_admin:
        with _unscoped(db):
            return {"batches": deposit_batches.pending_batches_for_user(db, user, limit, offset)}
    return {"batches": deposit_batches.pending_batches_for_user(db, user, limit, offset)}


@router.get("/batches/{batch_id}")
def get_batch(
    batch_id: str,
    diver_id: Optional[int] = Query(default=None),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    dives = _batch_permission(db, user, batch_id, diver_id)
    diver = db.get(Diver, dives[0].diver_id) if dives[0].diver_id else None
    notes_by_dive = {
        note.dive_id: note.comment
        for note in db.query(EvaluatorNote)
        .filter(EvaluatorNote.dive_id.in_([d.id for d in dives]))
        .all()
    }
    return {
        "batch_id": batch_id,
        "diver_id": dives[0].diver_id,
        "diver_name": diver.display_name if diver else None,
        "dives": [_serialize_dive(db, d, notes_by_dive) for d in dives],
    }


class AcceptInput(BaseModel):
    dive_ids: Optional[list[int]] = Field(default=None, max_length=500)


@router.post("/batches/{batch_id}/accept")
def accept_batch(
    batch_id: str, payload: AcceptInput,
    diver_id: Optional[int] = Query(default=None),
    user=Depends(get_current_user), db: Session = Depends(get_db),
):
    """Accept pending clips (owner only — never the depositor or an admin).

    No dive_ids = accept the whole batch; otherwise accept the subset.
    New triage deposits follow the club sharing default on acceptance.
    """
    dives = _batch_permission(db, user, batch_id, diver_id)
    wanted = set(payload.dive_ids or [])
    accepted = []
    for dive in dives:
        if wanted and dive.id not in wanted:
            continue
        if not deposit_batches.user_can_accept_dive(db, user, dive):
            raise HTTPException(403, "Only the dive owner can accept")
        accepted.append(dive.id)
    if not accepted:
        raise HTTPException(404, "Batch not found")
    deposit_batches.accept_pending(db.query(Dive).filter(Dive.id.in_(accepted)), datetime.utcnow())
    db.commit()
    return {"batch_id": batch_id, "accepted": accepted}


@router.post("/batches/{batch_id}/save-download")
def save_download_batch(
    batch_id: str,
    diver_id: int = Query(...),
    offset: int = Query(default=0, ge=0),
    user=Depends(get_current_user), db: Session = Depends(get_db),
):
    """Owner-only, idempotent acceptance plus a paginated download manifest.

    Already accepted clips remain available for retries. Each batch/diver is
    explicit so an agent-day batch can never accept another diver's videos.
    """
    from app.services.user_access import user_has_diver_access

    if not user_has_diver_access(db, user.id, diver_id):
        raise HTTPException(404, "Batch not found")
    query = db.query(Dive).filter(Dive.batch_id == batch_id, Dive.diver_id == diver_id)
    if query.limit(1).first() is None:
        raise HTTPException(404, "Batch not found")
    deposit_batches.accept_pending(query, datetime.utcnow())
    db.commit()
    # All clips are accepted together; download manifests are bounded pages.
    dives = query.filter(Dive.video_uuid.is_not(None)).order_by(Dive.id).offset(offset).limit(501).all()
    return {
        "batch_id": batch_id,
        "diver_id": diver_id,
        "clips": _download_clips(db, dives[:500]),
        "next_offset": offset + 500 if len(dives) > 500 else None,
    }


def _download_clips(db: Session, dives: list[Dive]) -> list[dict]:
    from app.api.v1.clip_downloads import download_filename

    light_uuids: set[str] = set()
    if dives and get_settings().b2_playback_canary_enabled:
        from app.services.derivative_read import ready_light_video_uuids

        light_uuids = ready_light_video_uuids(db, [d.video_uuid for d in dives if d.video_uuid])
    return [
        {
            "id": d.id,
            "name": download_filename(d),
            "url": f"/api/v1/dives/{d.id}/download",
            **(
                {"light_url": f"/api/v1/dives/{d.id}/download?quality=light"}
                if d.video_uuid in light_uuids
                else {}
            ),
        }
        for d in dives
    ]


CLAIM_MANIFEST_PAGE = 500


@router.post("/claimed-download")
def claimed_download(
    diver_id: int = Query(...),
    claimed_at: datetime = Query(...),
    offset: int = Query(default=0, ge=0),
    user=Depends(get_current_user), db: Session = Depends(get_db),
):
    """Paginated download links for the clips one claim link accepted (owner only)."""
    from app.services.user_access import user_has_diver_access

    if not user_has_diver_access(db, user.id, diver_id):
        raise HTTPException(404, "Batch not found")
    dives = (
        db.query(Dive)
        .filter(
            Dive.diver_id == diver_id,
            Dive.accepted_at == claimed_at,
            Dive.video_uuid.is_not(None),
        )
        .order_by(Dive.id)
        .offset(offset)
        .limit(CLAIM_MANIFEST_PAGE + 1)
        .all()
    )
    return {
        "clips": _download_clips(db, dives[:CLAIM_MANIFEST_PAGE]),
        "next_offset": offset + CLAIM_MANIFEST_PAGE if len(dives) > CLAIM_MANIFEST_PAGE else None,
    }


class ReviewEditInput(BaseModel):
    dive_code: Optional[str] = Field(default=None, pattern=r"^(?:[1-5][0-9]{2,3}|6[0-9]{2})[ABCDabcd]$")
    height: Optional[str] = Field(default=None, pattern=r"^(1|3|5|7\.5|10)[mM]$")
    notes: Optional[str] = Field(default=None, max_length=2000)


@router.patch("/dives/{dive_id}")
def edit_pending_dive(
    dive_id: int, payload: ReviewEditInput,
    user=Depends(get_current_user), db: Session = Depends(get_db),
):
    """Correct a pending clip (owner, depositor until accepted, or admin).

    Dive reassignment stays operator-only and visibility stays private
    until acceptance: only code / height / personal notes are editable
    here. Publishing afterwards uses the normal dive update.
    """
    if user.is_admin:
        with _unscoped(db):
            dive = db.get(Dive, dive_id)
    else:
        dive = db.get(Dive, dive_id)
    if dive is None or dive.accepted_at is not None or dive.batch_id is None:
        raise HTTPException(404, "Dive not found")
    if not deposit_batches.user_can_review_dive(db, user, dive):
        raise HTTPException(404, "Dive not found")
    data = payload.model_dump(exclude_unset=True)
    if not data:
        raise HTTPException(422, "Nothing to update")
    if "dive_code" in data:
        code = data["dive_code"].upper()
        dive.dive_code = code
        dive.position = code[-1]
        dive.dive_number = code[:-1]
    if "height" in data:
        dive.height = data["height"].lower()
    if "notes" in data:
        dive.notes = data["notes"] or None
    dive.updated_at = datetime.utcnow()
    try:
        db.commit()
    except Exception:
        db.rollback()
        raise HTTPException(500, "Update unavailable")
    db.refresh(dive)
    return _serialize_dive(db, dive)


class ClaimTokenInput(BaseModel):
    token: str = Field(min_length=16, max_length=512)


def _signed_in_user_id(request: Request, db: Session) -> Optional[int]:
    resolved = sessions.resolve_session(db, request.cookies.get(get_settings().auth_cookie_name))
    return resolved[1].id if resolved else None


@router.post("/claim/peek")
def peek_claim(payload: ClaimTokenInput, request: Request, db: Session = Depends(get_db)):
    """Preview a magic link without consuming it (safe for prefetchers).

    The token travels in the POST body and lives in the email URL fragment
    (`/claim#t=…`): it never appears in a request path, so nginx access logs
    and the slow-request logger cannot record this bearer credential.
    """
    _require_claim_enabled()
    row = claim_tokens.peek_claim_token(db, payload.token)
    if row is None or row.expires_at <= datetime.utcnow():
        raise HTTPException(404, "Link not found")
    # A used link opens again for its own signed-in member; for anyone else it
    # is indistinguishable from an unknown one.
    if row.used_at is not None and not claim_tokens.is_reopenable(row, _signed_in_user_id(request, db)):
        raise HTTPException(404, "Link not found")
    with _unscoped(db):
        pending = claim_tokens.pending_dives_query(db, row).count()
    diver = db.get(Diver, row.diver_id) if row.diver_id is not None else None
    return {
        "valid": True,
        "batch_id": row.batch_id,
        "diver_id": row.diver_id,
        "diver_name": diver.display_name if diver else None,
        "pending": pending,
    }


@router.post("/claim/redeem")
def redeem_claim(
    payload: ClaimTokenInput, request: Request, response: Response,
    db: Session = Depends(get_db),
):
    """Consume a magic link, sign the recipient in and accept the clips it covers."""
    _require_claim_enabled()
    if not _origin_allowed(request):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Origin not allowed")
    row = claim_tokens.peek_claim_token(db, payload.token)
    if row is not None and row.used_at is not None and claim_tokens.is_reopenable(row, _signed_in_user_id(request, db)):
        # Second link of the same email: same clips, and the session in place.
        claimed_at, count = claim_tokens.reopen_claim_token(db, row)
        return {
            "batch_id": row.batch_id,
            "diver_id": row.diver_id,
            "accepted": count,
            "claimed_at": claimed_at.isoformat() if claimed_at else None,
            "reopened": True,
        }
    redeemed = claim_tokens.redeem_claim_token(db, payload.token)
    if redeemed is None:
        raise HTTPException(404, "Link not found")
    raw_session, _user, claim, accepted_at, accepted = redeemed
    _set_session_cookie(response, raw_session, ttl_seconds=int(get_settings().auth_session_remember_ttl_seconds))
    return {
        "batch_id": claim.batch_id,
        "diver_id": claim.diver_id,
        "accepted": accepted,
        # Pages the download manifest of exactly these clips.
        "claimed_at": accepted_at.isoformat(),
    }


def _require_admin(user) -> None:
    if not user.is_admin:
        raise HTTPException(403, "Administrative access required")


# Most groups or ids one Send/Skip request may name.
MAX_HELD_ACTION_ITEMS = 200


HELD_GROUP_PAGE = 50


@router.get("/outbox/held")
def list_held_emails(
    offset: int = Query(default=0, ge=0),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Emails waiting for admin confirmation (auto-ingested clips), one per diver + recipient.

    Each session queues its own outbox row, but the sender mails a diver once
    for all their sessions, so the listing aggregates rows per (diver,
    recipient) in SQL: a card always counts every held session and clip.
    Groups come in pages of HELD_GROUP_PAGE (``next_offset``); ``total``
    counts every held group. Send/Skip act on a whole group, whatever page
    it is on, and "Send all" on every held row.
    """
    _require_admin(user)
    held = BatchEmailOutbox.status == BatchEmailOutbox.STATUS_HELD
    grouped = (
        db.query(
            BatchEmailOutbox.diver_id,
            BatchEmailOutbox.user_id,
            func.count(BatchEmailOutbox.id),
            func.min(BatchEmailOutbox.created_at),
        )
        .filter(held)
        .group_by(BatchEmailOutbox.diver_id, BatchEmailOutbox.user_id)
    )
    total = grouped.order_by(None).subquery()
    total_groups = db.query(func.count()).select_from(total).scalar() or 0
    page = (
        grouped.order_by(
            func.min(BatchEmailOutbox.created_at).asc(),
            BatchEmailOutbox.diver_id,
            BatchEmailOutbox.user_id,
        )
        .offset(offset)
        .limit(HELD_GROUP_PAGE + 1)
        .all()
    )
    groups = page[:HELD_GROUP_PAGE]
    next_offset = offset + HELD_GROUP_PAGE if len(page) > HELD_GROUP_PAGE else None
    # Only the first page carries them: short lists above and below the cards.
    no_account, no_account_total = _divers_without_account(db) if offset == 0 else ([], 0)
    scheduled, scheduled_total = _scheduled_groups(db) if offset == 0 else ([], 0)
    return {
        "groups": _describe_groups(db, held, [
            (diver_id, user_id, sessions, first_queued) for diver_id, user_id, sessions, first_queued in groups
        ]),
        "total": total_groups,
        "next_offset": next_offset,
        "no_account": no_account,
        "no_account_total": no_account_total,
        "scheduled": scheduled,
        "scheduled_total": scheduled_total,
    }


def _describe_groups(db: Session, rows_filter, groups: list[tuple]) -> list[dict]:
    """Cards for (diver, recipient, sessions, when) groups of the rows matching ``rows_filter``."""
    from app.models.user_auth import AppUser

    if not groups:
        return []
    pairs = [(diver_id, user_id) for diver_id, user_id, _, _ in groups]
    diver_ids = {diver_id for diver_id, _ in pairs}
    with _unscoped(db):
        clip_counts = {
            (diver_id, user_id): int(count)
            for diver_id, user_id, count in db.query(
                BatchEmailOutbox.diver_id, BatchEmailOutbox.user_id, func.count(Dive.id)
            )
            .join(
                Dive,
                (Dive.batch_id == BatchEmailOutbox.batch_id)
                & (Dive.diver_id == BatchEmailOutbox.diver_id)
                & Dive.accepted_at.is_(None),
            )
            .filter(
                rows_filter,
                or_(*[
                    and_(BatchEmailOutbox.diver_id == diver_id, BatchEmailOutbox.user_id == user_id)
                    for diver_id, user_id in pairs
                ]),
            )
            .group_by(BatchEmailOutbox.diver_id, BatchEmailOutbox.user_id)
            .all()
        }
        diver_names = dict(db.query(Diver.id, Diver.display_name).filter(Diver.id.in_(diver_ids)).all())
    recipients = {
        row.id: row
        for row in db.query(AppUser).filter(AppUser.id.in_({user_id for _, user_id in pairs})).all()
    }
    return [
        {
            "diver_id": diver_id,
            "diver_name": diver_names.get(diver_id),
            "user_id": user_id,
            "recipient_name": recipients[user_id].display_name if user_id in recipients else None,
            "recipient_email": recipients[user_id].email if user_id in recipients else None,
            "sessions": int(sessions),
            "clips": clip_counts.get((diver_id, user_id), 0),
            "queued_at": when.isoformat() if when else None,
        }
        for diver_id, user_id, sessions, when in groups
    ]


# Scheduled emails and divers without an account come in pages of this size.
SIDE_LIST_PAGE = 50


def _scheduled_filter(now: datetime):
    return and_(
        BatchEmailOutbox.status == BatchEmailOutbox.STATUS_PENDING,
        BatchEmailOutbox.scheduled_for > now,
    )


def _scheduled_groups(db: Session, offset: int = 0) -> tuple[list[dict], int]:
    """Confirmed emails that wait for a later time (one page, and how many there are).

    ``send_at`` is when the sender picks them up.
    """
    scheduled = _scheduled_filter(datetime.utcnow())
    grouped = (
        db.query(
            BatchEmailOutbox.diver_id,
            BatchEmailOutbox.user_id,
            func.count(BatchEmailOutbox.id),
            func.min(BatchEmailOutbox.scheduled_for),
        )
        .filter(scheduled)
        .group_by(BatchEmailOutbox.diver_id, BatchEmailOutbox.user_id)
    )
    total = db.query(func.count()).select_from(grouped.order_by(None).subquery()).scalar() or 0
    rows = (
        grouped.order_by(func.min(BatchEmailOutbox.scheduled_for), BatchEmailOutbox.diver_id, BatchEmailOutbox.user_id)
        .offset(offset)
        .limit(SIDE_LIST_PAGE)
        .all()
    )
    cards = _describe_groups(db, scheduled, rows)
    for card in cards:
        card["send_at"] = card.pop("queued_at")
    return cards, total


def _divers_without_account(db: Session, offset: int = 0) -> tuple[list[dict], int]:
    """Divers filmed in a session whose email has not gone out, who have no account.

    No email can reach them. Binding an account (or an invitation link they
    redeem) before the session's email goes out puts them in the list with
    everyone else (deposit_batches.queue_open_batches_for_new_owner).
    One page, and how many there are.
    """
    from app.models.user_auth import UserDiverAccess
    from app.services import diver_invites
    from app.services.deposit_batches import open_email_batches

    owned = select(UserDiverAccess.diver_id).where(UserDiverAccess.access_kind == "OWNER")
    with _unscoped(db):
        grouped = (
            db.query(Dive.diver_id, Diver.display_name, func.count(Dive.id))
            .join(Diver, Diver.id == Dive.diver_id)
            .filter(Dive.batch_id.in_(open_email_batches()), Dive.diver_id.notin_(owned))
            .group_by(Dive.diver_id, Diver.display_name)
        )
        total = db.query(func.count()).select_from(grouped.order_by(None).subquery()).scalar() or 0
        rows = grouped.order_by(Diver.display_name, Dive.diver_id).offset(offset).limit(SIDE_LIST_PAGE).all()
    invited = diver_invites.live_invite_diver_ids(db, [diver_id for diver_id, _, _ in rows])
    return [
        {"diver_id": diver_id, "diver_name": name, "clips": int(clips), "invited": diver_id in invited}
        for diver_id, name, clips in rows
    ], total


def _side_page(items: list[dict], total: int, offset: int) -> dict:
    following = offset + SIDE_LIST_PAGE
    return {"items": items, "total": total, "next_offset": following if following < total else None}


@router.get("/outbox/scheduled")
def list_scheduled_emails(
    offset: int = Query(default=0, ge=0),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Scheduled emails past the first page of the held listing."""
    _require_admin(user)
    items, total = _scheduled_groups(db, offset)
    return _side_page(items, total, offset)


@router.get("/outbox/no-account")
def list_divers_without_account(
    offset: int = Query(default=0, ge=0),
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Divers without an account past the first page of the held listing."""
    _require_admin(user)
    items, total = _divers_without_account(db, offset)
    return _side_page(items, total, offset)


class HeldEmailGroup(BaseModel):
    diver_id: int
    user_id: int


class HeldEmailAction(BaseModel):
    # Neither = every held email. Groups act on every held session of a
    # (diver, recipient) pair, however many; ids target single outbox rows.
    groups: Optional[list[HeldEmailGroup]] = Field(default=None, max_length=MAX_HELD_ACTION_ITEMS)
    ids: Optional[list[int]] = Field(default=None, max_length=MAX_HELD_ACTION_ITEMS)
    # Release only: when the sender may pick them up (default now). At most a
    # week ahead; a time already past means now.
    send_at: Optional[datetime] = None


# Furthest a confirmed email can be scheduled.
MAX_SEND_DELAY = timedelta(days=7)


def _send_time(send_at: Optional[datetime]) -> datetime:
    now = datetime.utcnow()
    if send_at is None:
        return now
    if send_at.tzinfo is not None:
        send_at = send_at.astimezone(timezone.utc).replace(tzinfo=None)
    if send_at > now + MAX_SEND_DELAY:
        raise HTTPException(422, "send_at must be within 7 days")
    return max(now, send_at)


def _held_query(db: Session, payload: HeldEmailAction, status_filter=None):
    query = db.query(BatchEmailOutbox).filter(
        BatchEmailOutbox.status == BatchEmailOutbox.STATUS_HELD
        if status_filter is None
        else status_filter
    )
    if payload.groups is not None:
        query = query.filter(
            or_(
                *[
                    and_(BatchEmailOutbox.diver_id == group.diver_id, BatchEmailOutbox.user_id == group.user_id)
                    for group in payload.groups
                ]
            )
            if payload.groups
            else false()
        )
    if payload.ids is not None:
        query = query.filter(BatchEmailOutbox.id.in_(payload.ids))
    return query


@router.post("/outbox/release")
def release_held_emails(
    payload: HeldEmailAction, user=Depends(get_current_user), db: Session = Depends(get_db)
):
    """One-click confirm: schedule the held emails (the cron sends them, now or at ``send_at``)."""
    _require_admin(user)
    send_at = _send_time(payload.send_at)
    released = _held_query(db, payload).update(
        {
            BatchEmailOutbox.status: BatchEmailOutbox.STATUS_PENDING,
            BatchEmailOutbox.scheduled_for: send_at,
            # A row re-held mid-delivery keeps a lease stamp: clear it.
            BatchEmailOutbox.sent_at: None,
        },
        synchronize_session=False,
    )
    db.commit()
    return {"released": released, "send_at": send_at.isoformat()}


@router.post("/outbox/unschedule")
def unschedule_emails(
    payload: HeldEmailAction, user=Depends(get_current_user), db: Session = Depends(get_db)
):
    """Take confirmed emails that have not gone out yet back to the held list."""
    _require_admin(user)
    held_again = _held_query(db, payload, _scheduled_filter(datetime.utcnow())).update(
        {BatchEmailOutbox.status: BatchEmailOutbox.STATUS_HELD, BatchEmailOutbox.sent_at: None},
        synchronize_session=False,
    )
    db.commit()
    return {"held": held_again}


@router.post("/outbox/discard")
def discard_held_emails(
    payload: HeldEmailAction, user=Depends(get_current_user), db: Session = Depends(get_db)
):
    """Skip held emails for good (terminal, same shape as the sender's skips)."""
    _require_admin(user)
    discarded = _held_query(db, payload).update(
        {
            BatchEmailOutbox.status: BatchEmailOutbox.STATUS_SENT,
            BatchEmailOutbox.sent_at: datetime.utcnow(),
            BatchEmailOutbox.error: "skipped: discarded by admin",
        },
        synchronize_session=False,
    )
    db.commit()
    return {"discarded": discarded}


@router.get("/email-pref")
def get_email_pref(user=Depends(get_current_user), db: Session = Depends(get_db)):
    return {"enabled": email_service.email_enabled(db, user.id)}


class EmailPrefInput(BaseModel):
    enabled: bool


@router.put("/email-pref")
def put_email_pref(
    payload: EmailPrefInput, user=Depends(get_current_user), db: Session = Depends(get_db)
):
    return {"enabled": email_service.set_email_enabled(db, user.id, payload.enabled)}
