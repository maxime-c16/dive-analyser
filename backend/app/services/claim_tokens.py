"""Magic-link claim tokens for the "Récupérer mes plongeons" email button.

Security contract (mirrors user_sessions):
- The raw token is CSPRNG 256-bit, URL-safe, returned exactly once (inside
  the email link). The DB stores ONLY its SHA-256 hex.
- One token = one user + one diver, single-use (used_at), short expiry
  (CLAIM_TOKEN_TTL_SECONDS, default 7 days). The batch email groups every
  session of a diver, so its token covers that diver's pending clips in the
  batches emailed to this recipient, deposited up to the moment the link was
  made (``batch_id == ALL_BATCHES``); held or skipped batches never count.
  Older links name a single batch and keep working.
- Redeeming mints a NORMAL user session (no admin power is ever embedded);
  it never revokes the account's existing sessions, and it accepts the
  covered clips when the recipient owns the diver (clicking the link is the
  claim). The GET claim page only displays; consumption happens on the POST
  (email prefetchers must not burn the link).
"""

import logging
import secrets
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.deposit_batch import BatchEmailOutbox, ClaimToken
from app.models.dive import Dive
from app.models.user_auth import AppUser, UserDiverAccess
from app.services import sessions
from app.services.dive_access import unscoped_reads

logger = logging.getLogger(__name__)

CLAIM_TOKEN_BYTES = 32
# Token scope marker: every pending clip of the token's diver, not one batch.
ALL_BATCHES = "*"
# Acceptance and download manifests work in pages of this many clips.
CLAIM_PAGE_SIZE = 500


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
) -> str:
    """Create a single-use claim token. Returns the raw token (email link)."""
    ttl = ttl_seconds if ttl_seconds and ttl_seconds > 0 else get_settings().claim_token_ttl_seconds
    raw_token = generate_claim_token()
    db.add(
        ClaimToken(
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


def pending_dives_query(db: Session, row: ClaimToken):
    """Pending clips a claim token covers (callers add ordering/limits)."""
    query = db.query(Dive).filter(Dive.accepted_at.is_(None), Dive.batch_id.is_not(None))
    if row.batch_id == ALL_BATCHES:
        # Only batches actually emailed to this recipient: a session still
        # held for admin confirmation (or skipped by an admin) never rides
        # along. Clips deposited after the email get their own email.
        emailed = db.query(BatchEmailOutbox.batch_id).filter(
            BatchEmailOutbox.user_id == row.user_id,
            BatchEmailOutbox.diver_id == row.diver_id,
            BatchEmailOutbox.status == BatchEmailOutbox.STATUS_SENT,
            BatchEmailOutbox.error.is_(None),
        )
        return query.filter(
            Dive.diver_id == row.diver_id,
            Dive.created_at <= row.created_at,
            Dive.batch_id.in_(emailed),
        )
    query = query.filter(Dive.batch_id == row.batch_id)
    if row.diver_id is not None:
        query = query.filter(Dive.diver_id == row.diver_id)
    return query


def _accept_claimed_dives(db: Session, user: AppUser, row: ClaimToken) -> list[int]:
    """Accept the covered clips of divers this user owns (never anyone else's)."""
    owned = {
        diver_id
        for (diver_id,) in db.query(UserDiverAccess.diver_id).filter(
            UserDiverAccess.user_id == user.id, UserDiverAccess.access_kind == "OWNER"
        )
    }
    if not owned:
        return []
    with unscoped_reads(db):
        ids = [
            dive_id
            for (dive_id,) in pending_dives_query(db, row)
            .filter(Dive.diver_id.in_(owned))
            .with_entities(Dive.id)
            .order_by(Dive.id)
        ]
    # Every covered clip is accepted (no cap), in bounded UPDATE pages.
    now = datetime.utcnow()
    for start in range(0, len(ids), CLAIM_PAGE_SIZE):
        db.query(Dive).filter(Dive.id.in_(ids[start:start + CLAIM_PAGE_SIZE])).update(
            {Dive.accepted_at: now}, synchronize_session=False
        )
    return ids


def redeem_claim_token(
    db: Session, raw_token: Optional[str]
) -> Optional[tuple[str, AppUser, ClaimToken, list[int]]]:
    """Consume a token, mint a session and accept the covered clips.

    Returns (raw_session, user, claim, accepted_dive_ids). Acceptance commits
    with the consume, so a link either claims everything or nothing.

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
    accepted = _accept_claimed_dives(db, user, row)
    raw_session, _ = sessions.create_session(
        db,
        user_id=user.id,
        ttl_seconds=get_settings().auth_session_ttl_seconds,
        revoke_existing=False,
    )
    db.commit()
    db.refresh(row)
    return raw_session, user, row, accepted
