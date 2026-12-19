"""Which of a member's own clips still have to reach their Photos app.

Contract:
- On by default (opt-out). Only the member's own dives (stored under a diver they own, or a reviewed
  synchro dive with one) that reached the app after the setting was turned
  on, have a video, and are not deposits still awaiting acceptance.
- A clip is offered until the app or the Shortcut reports it saved.
- The Shortcut link carries a ``dph_`` secret (256 bits). Only its SHA-256 is
  stored; it reads this member's own pending clips and nothing else, and
  stops working when the link is replaced or removed or the account is
  deactivated.
- Missing tables (migration not applied yet) fail closed: the setting reads
  as unavailable and links never resolve.
"""
import hashlib
import logging
import re
import secrets
import weakref
from datetime import datetime
from typing import Optional

from sqlalchemy import func, inspect, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.models.dive import Dive
from app.models.photos_autosave import PhotosAutosaveSaved, PhotosAutosaveSettings
from app.models.user_auth import AppUser
from app.services.dive_access import involving, owned_diver_ids

TOKEN_PREFIX = "dph_"
TOKEN_BYTES = 32
MAX_RAW_TOKEN_LEN = 128
VIA = ("app", "shortcut")

_READY_ENGINES: weakref.WeakSet = weakref.WeakSet()
_LINK_IN_PATH = re.compile(r"(/photos-autosave/shortcut/)dph_[^/?\s\"]+")


def redact_link(text: str) -> str:
    return _LINK_IN_PATH.sub(r"\1dph_[redacted]", text)


class RedactShortcutLinks(logging.Filter):
    """Keep the Shortcut secret out of the access log (it sits in the URL path)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(redact_link(a) if isinstance(a, str) else a for a in record.args)
        elif isinstance(record.msg, str):
            record.msg = redact_link(record.msg)
        return True


def schema_ready(db: Session) -> bool:
    """True once the migration ran; never caches False."""
    bind = db.get_bind()
    engine = getattr(bind, "engine", bind)
    try:
        if engine in _READY_ENGINES:
            return True
    except TypeError:
        engine = None
    inspector = inspect(db.connection())
    ready = inspector.has_table("photos_autosave_settings") and inspector.has_table("photos_autosave_saved")
    if ready and engine is not None:
        _READY_ENGINES.add(engine)
    return ready


def _insert(db: Session):
    return pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert


def hash_token(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def settings_for(db: Session, user_id: int) -> Optional[PhotosAutosaveSettings]:
    return db.get(PhotosAutosaveSettings, user_id)


def effective(db: Session, user_id: int) -> tuple[bool, Optional[datetime]]:
    """On unless the member turned it off (opt-out).

    Accounts that existed at launch got a row from the migration (clips from
    then on); a newer account without a row gets clips from its creation,
    never from before the launch even if the backfill missed it.
    """
    row = settings_for(db, user_id)
    if row is not None:
        return bool(row.enabled), row.since
    user = db.get(AppUser, user_id)
    if user is None:
        return False, None
    start = user.created_at or datetime.utcnow()
    launch = db.query(func.min(PhotosAutosaveSettings.since)).scalar()
    return True, max(start, launch) if launch else start


def ensure_row(db: Session, user_id: int) -> PhotosAutosaveSettings:
    row = settings_for(db, user_id)
    if row is None:
        enabled, since = effective(db, user_id)
        # Two first writes at once (two tabs): the second one keeps the first row.
        db.execute(
            _insert(db)(PhotosAutosaveSettings)
            .values(user_id=user_id, enabled=enabled, since=since or datetime.utcnow())
            .on_conflict_do_nothing(index_elements=["user_id"])
        )
        db.flush()
        row = settings_for(db, user_id)
    return row


def set_enabled(db: Session, user_id: int, enabled: bool) -> PhotosAutosaveSettings:
    row = ensure_row(db, user_id)
    now = datetime.utcnow()
    if enabled and not row.enabled:
        # Turning it on offers the clips that arrive from now on, not the
        # whole library (nor what arrived while it was off).
        row.since = now
    row.enabled = enabled
    row.updated_at = now
    db.flush()
    return row


def _pending_query(db: Session, user_id: int, since: datetime):
    ids = owned_diver_ids(db, user_id)
    saved = select(PhotosAutosaveSaved.dive_id).where(PhotosAutosaveSaved.user_id == user_id)
    arrived = func.coalesce(Dive.accepted_at, Dive.created_at)
    return (
        db.query(Dive)
        .filter(
            involving(ids),
            Dive.video_uuid.is_not(None),
            arrived >= since,
            # Deposits awaiting acceptance are not the member's clips yet.
            or_(Dive.accepted_at.is_not(None), Dive.batch_id.is_(None)),
            Dive.id.not_in(saved),
        )
        .order_by(arrived, Dive.id)
    )


def pending(db: Session, user_id: int, *, limit: int) -> tuple[list[Dive], int]:
    """Oldest first, so Photos receives them in the order they were filmed."""
    enabled, since = effective(db, user_id)
    if not enabled:
        return [], 0
    query = _pending_query(db, user_id, since)
    return (query.limit(limit).all() if limit else []), query.order_by(None).count()


def is_pending(db: Session, user_id: int, dive_id: int) -> bool:
    enabled, since = effective(db, user_id)
    if not enabled:
        return False
    return _pending_query(db, user_id, since).filter(Dive.id == dive_id).first() is not None


def mark_saved(db: Session, user_id: int, dive_ids: list[int], via: str) -> int:
    """Record the clips the device saved; ids that are not pending are ignored."""
    if via not in VIA:
        raise ValueError(f"Unknown source: {via!r}")
    enabled, since = effective(db, user_id)
    if not enabled or not dive_ids:
        return 0
    wanted = set(dive_ids)
    found = [d.id for d in _pending_query(db, user_id, since).filter(Dive.id.in_(wanted)).all()]
    if not found:
        return 0
    now = datetime.utcnow()
    # Another device may report the same clip at the same moment: skip that
    # row, keep the rest of the batch.
    result = db.execute(
        _insert(db)(PhotosAutosaveSaved)
        .values([{"user_id": user_id, "dive_id": d, "via": via, "saved_at": now} for d in found])
        .on_conflict_do_nothing(index_elements=["user_id", "dive_id"])
    )
    if via == "shortcut":
        # "Last used" means the Shortcut actually saved something; the app
        # stops asking only then.
        row = ensure_row(db, user_id)
        row.token_last_used_at = now
    db.flush()
    return result.rowcount


def create_link_token(db: Session, user_id: int) -> str:
    """Replace the account's Shortcut secret; the previous link stops working."""
    row = ensure_row(db, user_id)
    raw = TOKEN_PREFIX + secrets.token_urlsafe(TOKEN_BYTES)
    row.token_hash = hash_token(raw)
    row.token_created_at = datetime.utcnow()
    row.token_last_used_at = None
    db.flush()
    return raw


def revoke_link_token(db: Session, user_id: int) -> None:
    row = settings_for(db, user_id)
    if row is not None:
        row.token_hash = None
        row.token_created_at = None
        row.token_last_used_at = None
        db.flush()


def resolve_link_token(db: Session, raw: Optional[str]) -> Optional[tuple[PhotosAutosaveSettings, AppUser]]:
    if not raw or len(raw) > MAX_RAW_TOKEN_LEN or not raw.startswith(TOKEN_PREFIX):
        return None
    if not schema_ready(db):
        return None
    row = db.query(PhotosAutosaveSettings).filter(PhotosAutosaveSettings.token_hash == hash_token(raw)).first()
    if row is None:
        return None
    user = db.get(AppUser, row.user_id)
    if user is None or not user.is_active:
        return None
    return row, user
