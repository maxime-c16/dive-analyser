"""Scoped personal API tokens for calendar automation (MCP / CLI / bots).

Contract:
- Raw tokens carry the ``dcal_`` prefix + 256 bits of CSPRNG entropy and are
  returned once at creation. Only their SHA-256 hex is persisted.
- Tokens are resolved ONLY by calendar route dependencies (never global
  ``get_current_user`` or admin routes), so a calendar token can never access
  dives, media, messages, auth administration or club admin endpoints.
- Scope is enforced per route class: ``calendar:read`` for reads,
  ``calendar:write`` for reads and writes. All user-level ``calendar_access``
  policies (club membership, publishing rights, visibility) apply identically
  to browser sessions.
- If ``calendar_api_tokens`` has not been migrated yet, resolution fails closed
  (returns ``None``) without raising an unhandled error; ``False`` is never
  cached so applying the additive SQL migration takes effect immediately across
  every uvicorn worker.
"""
import hashlib
import secrets
import weakref
from datetime import datetime
from typing import Optional, Tuple

from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.models.calendar import CALENDAR_TOKEN_SCOPES, CalendarApiToken
from app.models.user_auth import AppUser

TOKEN_PREFIX = "dcal_"
TOKEN_BYTES = 32  # 256 bits of CSPRNG entropy
PREFIX_LEN = 12
MAX_RAW_TOKEN_LEN = 256
LAST_USED_WRITE_SECONDS = 60

_TOKENS_READY_ENGINES: weakref.WeakSet = weakref.WeakSet()


def tokens_schema_ready(db: Session) -> bool:
    """True once ``calendar_api_tokens`` exists; never caches False.

    Inspects the session's active connection (never a separate pool checkout)
    so an in-progress transaction on a single-connection SQLite StaticPool is
    never rolled back by pool return.
    """
    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)
    try:
        if engine in _TOKENS_READY_ENGINES:
            return True
    except TypeError:
        engine = None
    ready = inspect(db.connection()).has_table("calendar_api_tokens")
    if ready and engine is not None:
        _TOKENS_READY_ENGINES.add(engine)
    return ready


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def generate_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)


def create_token(
    db: Session,
    *,
    user_id: int,
    name: str,
    scope: str = "calendar:write",
    expires_at: Optional[datetime] = None,
) -> Tuple[str, CalendarApiToken]:
    """Mint a fresh scoped calendar API token. Returns ``(raw_token, row)``."""
    clean_name = (name or "").strip()
    if not clean_name or len(clean_name) > 120:
        raise ValueError("Token name must be 1..120 characters")
    if scope not in CALENDAR_TOKEN_SCOPES:
        raise ValueError(f"Unsupported scope: {scope!r}")
    user = db.get(AppUser, user_id)
    if user is None or not user.is_active:
        raise ValueError("User not found or inactive")
    now = datetime.utcnow()
    if expires_at is not None and expires_at <= now:
        raise ValueError("expires_at must be in the future")
    raw = generate_token()
    row = CalendarApiToken(
        user_id=user.id,
        name=clean_name,
        token_prefix=raw[:PREFIX_LEN],
        token_hash=hash_token(raw),
        scope=scope,
        created_at=now,
        expires_at=expires_at,
        revoked_at=None,
        last_used_at=None,
    )
    db.add(row)
    db.flush()
    return raw, row


def resolve_token(
    db: Session, raw_token: Optional[str]
) -> Optional[Tuple[CalendarApiToken, AppUser]]:
    """Resolve a bearer token to an active ``(token_row, user)`` pair.

    Returns ``None`` when missing, malformed, unknown, expired, revoked,
    user-deactivated, or when the token table has not been migrated yet.
    Updates ``last_used_at`` at most once per ``LAST_USED_WRITE_SECONDS``.
    """
    if (
        not raw_token
        or len(raw_token) > MAX_RAW_TOKEN_LEN
        or not raw_token.startswith(TOKEN_PREFIX)
    ):
        return None
    if not tokens_schema_ready(db):
        return None
    row = (
        db.query(CalendarApiToken)
        .filter_by(token_hash=hash_token(raw_token))
        .one_or_none()
    )
    if row is None or row.revoked_at is not None:
        return None
    now = datetime.utcnow()
    if row.expires_at is not None and row.expires_at <= now:
        return None
    user = db.get(AppUser, row.user_id)
    if user is None or not user.is_active:
        return None
    if (
        row.last_used_at is None
        or (now - row.last_used_at).total_seconds() >= LAST_USED_WRITE_SECONDS
    ):
        row.last_used_at = now
        db.commit()
    return row, user


def has_write_scope(token: CalendarApiToken) -> bool:
    return token.scope == "calendar:write"


def revoke_token(db: Session, token_id: int) -> Optional[CalendarApiToken]:
    row = db.get(CalendarApiToken, token_id)
    if row is None:
        return None
    if row.revoked_at is None:
        row.revoked_at = datetime.utcnow()
        db.flush()
    return row


def revoke_user_tokens(db: Session, user_id: int) -> int:
    if not tokens_schema_ready(db):
        return 0
    now = datetime.utcnow()
    count = (
        db.query(CalendarApiToken)
        .filter(
            CalendarApiToken.user_id == user_id,
            CalendarApiToken.revoked_at.is_(None),
        )
        .update({"revoked_at": now}, synchronize_session=False)
    )
    db.flush()
    return count
