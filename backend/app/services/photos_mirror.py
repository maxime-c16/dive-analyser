"""Copy app-only session clips back into Apple Photos.

The media Mac leases one dive at a time, re-cuts it from the original session
recording (HEVC/HDR, stream copy), imports it with PhotoKit and reports the new
Photos UUID. That UUID is stored so `/videos/sync` ignores the copy instead of
creating a second dive. Only published session clips of the target's diver
(as diver or synchro partner) whose session recording is still in B2 qualify;
dives that ever came from a Mac Photos library never do.

Targets:
- `library`: the primary diver's clips, imported into the Mac's own library.
  Corrections in the app and caption edits on the iPhone flow both ways.
- `shared:<diver_id>`: another diver's public clips, posted once to an iCloud
  shared album (through a Shortcut on the Mac: no API can write there). A
  shared album item cannot be edited afterwards, so there are no update jobs.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import exists, func, or_, select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.models.dive import Dive
from app.models.diver import Diver
from app.models.photos_asset import PhotosAssetAgentIdentity
from app.models.photos_mirror import PhotosMirrorImport
from app.models.session_clip_triage import SessionClipCandidate
from app.models.session_video import SessionVideo
from app.services import photos_mirror_metadata as mirror_metadata
from app.services import session_videos as sv_service

LEASE_TTL = timedelta(minutes=30)
SOURCE_URL_TTL_SECONDS = 1800
MAX_ATTEMPTS = 3
MATERIALIZE_BATCH = 50
UPDATE_SCAN = 50
UPDATE_RETRY = timedelta(hours=1)
PREVIEW_LIMIT = 500
UUID_RE = re.compile(r"^[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PARIS = ZoneInfo("Europe/Paris")
FILENAME_PREFIX = "diveanalyser-mirror-"
LIBRARY = "library"
TARGET_RE = re.compile(r"^(library|shared:[1-9][0-9]{0,8})$")
logger = logging.getLogger(__name__)


def primary_diver_id(db: Session) -> int:
    ids = list(db.execute(select(Diver.id).where(Diver.is_primary_user.is_(True), Diver.active.is_(True))).scalars())
    if len(ids) != 1:
        raise HTTPException(409, "primary_diver_ambiguous")
    return ids[0]


def target_keeper(db: Session, target: str) -> int:
    """The diver whose clips this target receives."""
    if not TARGET_RE.fullmatch(target or ""):
        raise HTTPException(422, "invalid_target")
    if target == LIBRARY:
        return primary_diver_id(db)
    diver_id = int(target.split(":", 1)[1])
    diver = db.get(Diver, diver_id)
    if diver is None or not diver.active:
        raise HTTPException(409, "target_diver_unknown")
    return diver_id


def _eligible(db: Session, keeper: int, target: str = LIBRARY):
    in_photos_library = exists().where(PhotosAssetAgentIdentity.photos_asset_id == Dive.photos_asset_id)
    query = (
        select(Dive, SessionClipCandidate, SessionVideo)
        .join(SessionClipCandidate, SessionClipCandidate.dive_id == Dive.id)
        .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
        .where(
            or_(Dive.diver_id == keeper, SessionClipCandidate.sync_partner_id == keeper),
            Dive.synced_at.is_(None),
            ~in_photos_library,
            SessionVideo.status == "ready",
            SessionVideo.deleted_at.is_(None),
            SessionVideo.etag.is_not(None),
            SessionVideo.etag != "",
        )
    )
    if target != LIBRARY:
        # A shared album is seen by other people: never a dive its diver made private.
        query = query.where(Dive.visibility == "public")
    return query


def _done(target: str):
    return exists().where(PhotosMirrorImport.dive_id == Dive.id, PhotosMirrorImport.target == target)


def creation_date_for(dive: Dive, video: SessionVideo) -> str:
    if video.recorded_at is not None:
        # recorded_at is UTC, so dive_datetime is too.
        return dive.dive_datetime.replace(tzinfo=timezone.utc).isoformat()
    return dive.dive_datetime.replace(tzinfo=PARIS).isoformat()


def _metadata(db: Session, dive: Dive, cand: SessionClipCandidate, keeper: int,
              first_success: Optional[bool] = None) -> dict[str, Any]:
    return mirror_metadata.build(db, dive, keeper=keeper, sync_partner_id=cand.sync_partner_id,
                                 first_success=first_success)


def preview(db: Session, *, offset: int = 0, target: str = LIBRARY) -> dict[str, Any]:
    keeper = target_keeper(db, target)
    done = exists().where(PhotosMirrorImport.dive_id == Dive.id, PhotosMirrorImport.target == target,
                          PhotosMirrorImport.status == "imported")
    pending = _eligible(db, keeper, target).where(~done)
    total = db.execute(select(func.count()).select_from(pending.subquery())).scalar_one()
    rows = db.execute(
        pending.order_by(Dive.dive_datetime.asc(), Dive.id.asc()).offset(offset).limit(PREVIEW_LIMIT)
    ).all()
    firsts = mirror_metadata.first_successes(db, [dive for dive, _c, _v in rows], keeper)
    items = []
    for dive, cand, _video in rows:
        meta = _metadata(db, dive, cand, keeper, first_success=dive.id in firsts)
        items.append({
            "dive_id": dive.id,
            "date": dive.dive_datetime.date().isoformat(),
            "title": meta["title"],
            "caption": meta["caption"],
            "keywords": meta["keywords"],
            "favorite": meta["favorite"],
            "duration_s": round(cand.effective_end_s - cand.effective_start_s, 2),
        })
    next_offset = offset + len(items) if offset + len(items) < total else None
    return {"target": target, "keeper_diver_id": keeper, "total": total, "offset": offset, "count": len(items),
            "truncated": next_offset is not None, "next_offset": next_offset, "items": items}


def _materialize(db: Session, keeper: int, target: str = LIBRARY) -> None:
    rows = db.execute(
        _eligible(db, keeper, target).where(~_done(target))
        .order_by(Dive.dive_datetime.asc(), Dive.id.asc()).limit(MATERIALIZE_BATCH)
    ).all()
    for dive, cand, _video in rows:
        db.add(PhotosMirrorImport(dive_id=dive.id, candidate_id=cand.id, target=target, status="queued"))
    if rows:
        db.flush()


def _lock(query, db: Session):
    return query.with_for_update(skip_locked=True) if db.get_bind().dialect.name == "postgresql" else query


def lease(db: Session, *, agent_id: str, updates_only: bool = False,
          dive_ids: Optional[list[int]] = None, target: str = LIBRARY) -> Optional[dict[str, Any]]:
    """Next import job, else next metadata update of an imported copy, else None.

    `dive_ids` restricts imports to those dives (the worker finishing
    interrupted imports after reaching its lot cap). A shared album target
    has imports only: its posts cannot be edited.
    """
    keeper = target_keeper(db, target)
    if not updates_only:
        job = _lease_import(db, keeper, agent_id, dive_ids, target)
        if job is not None:
            return job
    if target != LIBRARY:
        return None
    return _lease_update(db, keeper, agent_id)


def _lease_import(db: Session, keeper: int, agent_id: str,
                  dive_ids: Optional[list[int]] = None, target: str = LIBRARY) -> Optional[dict[str, Any]]:
    _materialize(db, keeper, target)
    now = datetime.utcnow()
    only = PhotosMirrorImport.dive_id.in_(dive_ids) if dive_ids is not None else True
    while True:
        row = db.execute(_lock(
            select(PhotosMirrorImport)
            .where(
                only,
                PhotosMirrorImport.target == target,
                PhotosMirrorImport.attempts < MAX_ATTEMPTS,
                or_(
                    PhotosMirrorImport.status == "queued",
                    (PhotosMirrorImport.status == "leased") & (PhotosMirrorImport.claimed_until < now),
                ),
            )
            .order_by(PhotosMirrorImport.id.asc())
            .limit(1), db)).scalar_one_or_none()
        if row is None:
            db.commit()
            return None
        # Recheck at lease time: the dive may have been synced from Photos,
        # unpublished or its recording deleted since the row was queued.
        found = db.execute(_eligible(db, keeper, target).where(Dive.id == row.dive_id)).first()
        if found is not None:
            break
        row.status = "failed"
        row.last_error = "no_longer_eligible"
        db.flush()
    dive, cand, video = found
    meta = _metadata(db, dive, cand, keeper)

    token = str(uuid.uuid4())
    row.status = "leased"
    row.lease_token = token
    row.agent_id = agent_id[:100]
    row.claimed_until = now + LEASE_TTL
    row.attempts += 1
    row.source_etag = video.etag
    row.candidate_id = cand.id
    job = {
        "kind": "import",
        "target": target,
        "job_id": row.id,
        "dive_id": dive.id,
        "lease_token": token,
        "start_s": cand.effective_start_s,
        "end_s": cand.effective_end_s,
        "source_etag": video.etag,
        "color_transfer": video.color_transfer,
        "video_codec": video.video_codec,
        "creation_date": creation_date_for(dive, video),
        "metadata": meta,
        "filename_stem": f"{FILENAME_PREFIX}{dive.id}",
    }
    bucket, key = video.bucket, video.object_key
    db.commit()
    try:
        job["source_url"] = sv_service.presign_get(bucket, key, SOURCE_URL_TTL_SECONDS, if_match=video.etag)
    except sv_service.SessionsStorageUnavailable:
        _release(db, row.id, token, error="storage_unavailable", consume_attempt=False)
        return None
    return job


def _lease_update(db: Session, keeper: int, agent_id: str) -> Optional[dict[str, Any]]:
    """Imported copies whose title, caption, keywords or favorite no longer match the app."""
    now = datetime.utcnow()
    rows = db.execute(_lock(
        select(PhotosMirrorImport, Dive, SessionClipCandidate)
        .join(Dive, Dive.id == PhotosMirrorImport.dive_id)
        .join(SessionClipCandidate, SessionClipCandidate.dive_id == Dive.id)
        .where(
            PhotosMirrorImport.target == LIBRARY,
            PhotosMirrorImport.status == "imported",
            PhotosMirrorImport.local_uuid.is_not(None),
            or_(PhotosMirrorImport.metadata_retry_at.is_(None), PhotosMirrorImport.metadata_retry_at < now),
            or_(PhotosMirrorImport.lease_token.is_(None), PhotosMirrorImport.claimed_until < now),
            or_(
                PhotosMirrorImport.metadata_sha256.is_(None),
                PhotosMirrorImport.metadata_checked_at.is_(None),
                Dive.updated_at > PhotosMirrorImport.metadata_checked_at,
            ),
        )
        .order_by(PhotosMirrorImport.id.asc())
        .limit(UPDATE_SCAN), db)).all()
    firsts = mirror_metadata.first_successes(db, [dive for _row, dive, _cand in rows], keeper)
    for row, dive, cand in rows:
        meta = _metadata(db, dive, cand, keeper, first_success=dive.id in firsts)
        if meta["sha256"] == row.metadata_sha256:
            row.metadata_checked_at = now
            continue
        token = str(uuid.uuid4())
        row.lease_token = token
        row.agent_id = agent_id[:100]
        row.claimed_until = now + LEASE_TTL
        job = {"kind": "update", "job_id": row.id, "dive_id": dive.id, "lease_token": token,
               "local_uuid": row.local_uuid, "metadata": meta}
        db.commit()
        return job
    db.commit()
    return None


def _leased_row(db: Session, job_id: int, agent_id: str, token: str) -> PhotosMirrorImport:
    row = db.get(PhotosMirrorImport, job_id, with_for_update=True)
    if row is None or row.lease_token != token or row.agent_id != agent_id[:100]:
        raise HTTPException(409, "lease_lost")
    return row


def _release(db: Session, job_id: int, token: str, *, error: str, consume_attempt: bool) -> None:
    row = db.get(PhotosMirrorImport, job_id, with_for_update=True)
    if row is None or row.lease_token != token:
        db.rollback()
        return
    row.lease_token = None
    row.claimed_until = None
    row.last_error = error[:240]
    if row.status == "imported":
        # A failed metadata update never touches the import itself.
        row.metadata_retry_at = datetime.utcnow() + UPDATE_RETRY
    else:
        if not consume_attempt and row.attempts > 0:
            row.attempts -= 1
        row.status = "failed" if row.attempts >= MAX_ATTEMPTS else "queued"
    db.commit()


def _checked_at(db: Session, row: PhotosMirrorImport, applied_sha256: Optional[str], now: datetime) -> Optional[datetime]:
    """When the copy's text was last known current, or None to rescan it.

    The dive may have been edited while the worker was applying an older
    snapshot; acknowledging that snapshot as current would hide the edit.
    """
    if applied_sha256 is None:
        return now
    found = db.execute(
        select(Dive, SessionClipCandidate)
        .join(SessionClipCandidate, SessionClipCandidate.dive_id == Dive.id)
        .where(Dive.id == row.dive_id)
    ).first()
    if found is None:
        return now
    try:
        keeper = target_keeper(db, row.target or LIBRARY)
    except HTTPException:
        return now
    current = _metadata(db, found[0], found[1], keeper)["sha256"]
    return now if current == applied_sha256 else None


def complete(db: Session, *, job_id: int, agent_id: str, token: str, local_uuid: Optional[str],
             sha256: str, size_bytes: int, metadata_sha256: Optional[str]) -> dict[str, Any]:
    if ((local_uuid is not None and not UUID_RE.fullmatch(local_uuid)) or not SHA256_RE.fullmatch(sha256)
            or size_bytes <= 0 or (metadata_sha256 is not None and not SHA256_RE.fullmatch(metadata_sha256))):
        raise HTTPException(422, "invalid_import_receipt")
    # The asset already exists in Photos, so a matching token is enough even
    # after the lease time passed: recording it is what prevents a duplicate.
    row = _leased_row(db, job_id, agent_id, token)
    if local_uuid is None and row.target == LIBRARY:
        # A shared album post may not be found in the Mac's library yet; a library import always is.
        raise HTTPException(422, "invalid_import_receipt")
    if local_uuid is not None:
        clash = db.execute(
            select(PhotosMirrorImport.id)
            .where(PhotosMirrorImport.local_uuid == local_uuid, PhotosMirrorImport.id != row.id)
        ).first()
        if clash is not None:
            raise HTTPException(409, "local_uuid_already_mapped")
    now = datetime.utcnow()
    row.status = "imported"
    row.local_uuid = local_uuid
    row.sha256 = sha256
    row.size_bytes = size_bytes
    # Null when Photos did not take the text: an update job will retry it.
    row.metadata_sha256 = metadata_sha256
    row.metadata_checked_at = _checked_at(db, row, metadata_sha256, now)
    row.imported_at = now
    row.lease_token = None
    row.claimed_until = None
    row.last_error = None
    db.commit()
    return {"status": "imported", "dive_id": row.dive_id}


def metadata_applied(db: Session, *, job_id: int, agent_id: str, token: str, metadata_sha256: str) -> dict[str, Any]:
    if not SHA256_RE.fullmatch(metadata_sha256):
        raise HTTPException(422, "invalid_metadata_receipt")
    row = _leased_row(db, job_id, agent_id, token)
    if row.status != "imported":
        raise HTTPException(409, "not_imported")
    row.metadata_sha256 = metadata_sha256
    row.metadata_checked_at = _checked_at(db, row, metadata_sha256, datetime.utcnow())
    row.metadata_retry_at = None
    row.lease_token = None
    row.claimed_until = None
    row.last_error = None
    db.commit()
    return {"status": "updated", "dive_id": row.dive_id}


def fail(db: Session, *, job_id: int, agent_id: str, token: str, error: str, defer: bool) -> dict[str, Any]:
    _leased_row(db, job_id, agent_id, token)
    _release(db, job_id, token, error=error, consume_attempt=not defer)
    return {"status": "released"}


def mirrored_uuids(db: Session, local_uuids) -> set[str]:
    """The subset of these Photos UUIDs that are our own copies (one query)."""
    wanted = {u for u in local_uuids if u}
    if not wanted:
        return set()
    try:
        with db.begin_nested():
            return set(db.execute(
                select(PhotosMirrorImport.local_uuid).where(PhotosMirrorImport.local_uuid.in_(wanted))
            ).scalars())
    except (OperationalError, ProgrammingError):
        logger.warning("photos_mirror_imports table missing; apply add_photos_mirror_imports.sql")
        return set()


def mirrored_dive_id(db: Session, local_uuid: str) -> Optional[int]:
    """Dive whose Photos copy has this UUID, so sync can ignore the copy.

    Video sync must keep working if this backend runs before its migration:
    without the table no copy can exist, so a missing table means "none".
    """
    try:
        with db.begin_nested():
            return db.execute(
                select(PhotosMirrorImport.dive_id).where(PhotosMirrorImport.local_uuid == local_uuid)
            ).scalar_one_or_none()
    except (OperationalError, ProgrammingError):
        logger.warning("photos_mirror_imports table missing; apply add_photos_mirror_imports.sql")
        return None
