"""Magic-link claim tokens for the "Récupérer mes plongeons" email button.

Security contract (mirrors user_sessions):
- The raw token is CSPRNG 256-bit, URL-safe, returned exactly once (inside
  the email link). The DB stores ONLY its SHA-256 hex.
- One token = one user + one diver, signs in once (used_at), short expiry
  (CLAIM_TOKEN_TTL_SECONDS, default 7 days). The batch email groups every
  session of a diver, so its token covers that diver's pending clips in
  exactly the batches of that email (``batch_id == ALL_BATCHES``, matched by
  the outbox rows' ``sent_at`` stamp), deposited up to the email.
  Older links name a single batch and keep working.
- Redeeming mints a NORMAL user session (no admin power is ever embedded);
  it never revokes the account's existing sessions, and it accepts the
  covered clips when the recipient owns the diver (clicking the link is the
  claim). The GET claim page only displays; consumption happens on the POST
  (email prefetchers must not burn the link).
- Every link of an email carries the same token, so a used one still opens
  its clips until it expires, but only for its own member, already signed in
  (``reopen_claim_token``): it never signs anyone in twice.
"""

import logging
import secrets
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.deposit_batch import BatchEmailOutbox, ClaimToken
from app.models.dive import Dive
from app.models.user_auth import AppUser, UserDiverAccess
from app.services import deposit_batches, sessions
from app.services.dive_access import unscoped_reads

logger = logging.getLogger(__name__)

CLAIM_TOKEN_BYTES = 32
# Token scope marker: every pending clip of the token's diver, not one batch.
ALL_BATCHES = "*"


def generate_claim_token() -> str:
    return secrets.token_urlsafe(CLAIM_TOKEN_BYTES)


def mint_claim_token(
    db: Session,
    *,
    user_id: int,
    batch_id: str,
    created_by_user_id: Optional[int],
    diver_id: Optional[int] = None,
    ttl_seconds: Optional[int] = None,
    created_at: Optional[datetime] = None,
) -> str:
    """Create a single-use claim token. Returns the raw token (email link).

    A diver-wide token (``ALL_BATCHES``) gets ``created_at`` equal to the
    ``sent_at`` stamp the sender put on the outbox rows of that one email:
    that stamp is what scopes the link to exactly those sessions.
    """
    ttl = ttl_seconds if ttl_seconds and ttl_seconds > 0 else get_settings().claim_token_ttl_seconds
    raw_token = generate_claim_token()
    db.add(
        ClaimToken(
            created_at=created_at or datetime.utcnow(),
            user_id=user_id,
            batch_id=batch_id,
            diver_id=diver_id,
            token_hash=sessions.hash_session_token(raw_token),
            created_by_user_id=created_by_user_id,
            expires_at=datetime.utcnow() + timedelta(seconds=ttl),
        )
    )
    db.commit()
    return raw_token


def peek_claim_token(db: Session, raw_token: Optional[str]) -> Optional[ClaimToken]:
    """Read-only lookup for the GET claim page (never consumes)."""
    if not raw_token or len(raw_token) > 512:
        return None
    return (
        db.query(ClaimToken)
        .filter_by(token_hash=sessions.hash_session_token(raw_token))
        .one_or_none()
    )


def _emailed_batches(db: Session, row: ClaimToken):
    """The batches of the email that carried this ``ALL_BATCHES`` token."""
    # Exactly the sessions of this email: the sender stamps their outbox
    # rows' sent_at with the token's created_at before delivery. 'pending'
    # counts so a link opened between SMTP delivery and the sender's
    # commit still claims its clips. Held, skipped, failed and
    # not-yet-due sessions carry no such stamp; clips deposited after the
    # email get their own email.
    return db.query(BatchEmailOutbox.batch_id).filter(
        BatchEmailOutbox.user_id == row.user_id,
        BatchEmailOutbox.diver_id == row.diver_id,
        BatchEmailOutbox.sent_at == row.created_at,
        BatchEmailOutbox.status.in_(
            (BatchEmailOutbox.STATUS_PENDING, BatchEmailOutbox.STATUS_SENT)
        ),
        BatchEmailOutbox.error.is_(None),
    )


def pending_dives_query(db: Session, row: ClaimToken):
    """Pending clips a claim token covers (callers add ordering/limits)."""
    query = db.query(Dive).filter(Dive.accepted_at.is_(None), Dive.batch_id.is_not(None))
    if row.batch_id == ALL_BATCHES:
        return query.filter(
            Dive.diver_id == row.diver_id,
            Dive.created_at <= row.created_at,
            Dive.batch_id.in_(_emailed_batches(db, row)),
        )
    query = query.filter(
        Dive.batch_id == row.batch_id,
        (~Dive.share_on_accept) | (Dive.created_at <= row.created_at),
    )
    if row.diver_id is not None:
        query = query.filter(Dive.diver_id == row.diver_id)
    return query


def _accept_claimed_dives(db: Session, user: AppUser, row: ClaimToken) -> tuple[datetime, int]:
    """Accept every covered clip of divers this user owns (never anyone else's).

    One set-based UPDATE (no cap, nothing materialized). All clips share the
    returned ``accepted_at`` stamp, which pages the download manifest.
    """
    now = datetime.utcnow()
    owned = select(UserDiverAccess.diver_id).where(
        UserDiverAccess.user_id == user.id, UserDiverAccess.access_kind == "OWNER"
    )
    with unscoped_reads(db):
        covered = (
            pending_dives_query(db, row)
            .filter(Dive.diver_id.in_(owned))
            .with_entities(Dive.id)
            .scalar_subquery()
        )
        accepted = deposit_batches.accept_pending(db.query(Dive).filter(Dive.id.in_(covered)), now)
    return now, int(accepted or 0)


def redeem_claim_token(
    db: Session, raw_token: Optional[str]
) -> Optional[tuple[str, AppUser, ClaimToken, datetime, int]]:
    """Consume a token, mint a session and accept the covered clips.

    Returns (raw_session, user, claim, accepted_at, accepted_count).
    Acceptance commits with the consume, so a link claims everything or nothing.

    Single-use and expiry enforced; every failure path returns None (the API
    maps misses to 404, no oracle for valid-but-used vs unknown). The consume
    is a conditional UPDATE (`used_at IS NULL`): concurrent redemptions
    serialize on the row and exactly one wins — the loser reads rowcount 0
    and gets None before any session exists.
    """
    row = peek_claim_token(db, raw_token)
    if row is None or row.used_at is not None or row.expires_at <= datetime.utcnow():
        return None
    user = db.get(AppUser, row.user_id)
    if user is None or not user.is_active:
        return None
    consumed = (
        db.query(ClaimToken)
        .filter(ClaimToken.id == row.id, ClaimToken.used_at.is_(None))
        .update({"used_at": datetime.utcnow()}, synchronize_session=False)
    )
    if consumed != 1:
        db.rollback()
        return None
    # Accepted in the same transaction as the consume: create_session commits.
    accepted_at, accepted = _accept_claimed_dives(db, user, row)
    raw_session, _ = sessions.create_session(
        db,
        user_id=user.id,
        ttl_seconds=get_settings().auth_session_remember_ttl_seconds,
        revoke_existing=False,
    )
    db.commit()
    db.refresh(row)
    return raw_session, user, row, accepted_at, accepted


# The clips are stamped in the transaction that consumes the token, right after it.
CLAIM_STAMP_WINDOW = timedelta(seconds=5)


def is_reopenable(row: Optional[ClaimToken], user_id: Optional[int]) -> bool:
    """A used, unexpired link in the hands of its own signed-in member."""
    return (
        row is not None and user_id is not None and row.user_id == user_id
        and row.used_at is not None and row.expires_at > datetime.utcnow()
    )


def reopen_claim_token(db: Session, row: ClaimToken) -> tuple[Optional[datetime], int]:
    """The ``accepted_at`` stamp and number of the clips this link claimed.

    ``(None, 0)`` when it claimed none, or none is left.
    """
    owned = select(UserDiverAccess.diver_id).where(
        UserDiverAccess.user_id == row.user_id, UserDiverAccess.access_kind == "OWNER"
    )
    batches = _emailed_batches(db, row) if row.batch_id == ALL_BATCHES else [row.batch_id]
    with unscoped_reads(db):
        found = (
            db.query(Dive.accepted_at, func.count(Dive.id))
            .filter(
                Dive.diver_id.in_(owned),
                Dive.batch_id.in_(batches),
                Dive.accepted_at >= row.used_at,
                Dive.accepted_at < row.used_at + CLAIM_STAMP_WINDOW,
                *([Dive.diver_id == row.diver_id] if row.diver_id is not None else []),
            )
            .group_by(Dive.accepted_at)
            .order_by(Dive.accepted_at)
            .first()
        )
    return (found[0], int(found[1])) if found else (None, 0)
