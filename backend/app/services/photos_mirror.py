"""Copy the primary diver's app-only session clips back into Apple Photos.

The media Mac leases one dive at a time, re-cuts it from the original session
recording (HEVC/HDR, stream copy), imports it with PhotoKit and reports the new
Photos UUID. That UUID is stored so `/videos/sync` ignores the copy instead of
creating a second dive. Only published session clips of the primary diver
(as diver or synchro partner) whose session recording is still in B2 qualify;
dives that ever came from a Mac Photos library never do.
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from sqlalchemy import exists, or_, select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session

from app.models.dive import Dive
from app.models.diver import Diver
from app.models.photos_asset import PhotosAssetAgentIdentity
from app.models.photos_mirror import PhotosMirrorImport
from app.models.session_clip_triage import SessionClipCandidate
from app.models.session_video import SessionVideo
from app.services import session_videos as sv_service

LEASE_TTL = timedelta(minutes=30)
SOURCE_URL_TTL_SECONDS = 1800
MAX_ATTEMPTS = 3
MATERIALIZE_BATCH = 50
PREVIEW_LIMIT = 500
UUID_RE = re.compile(r"^[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
PARIS = ZoneInfo("Europe/Paris")
FILENAME_PREFIX = "diveanalyser-mirror-"
logger = logging.getLogger(__name__)


def primary_diver_id(db: Session) -> int:
    ids = list(db.execute(select(Diver.id).where(Diver.is_primary_user.is_(True), Diver.active.is_(True))).scalars())
    if len(ids) != 1:
        raise HTTPException(409, "primary_diver_ambiguous")
    return ids[0]


def _eligible(db: Session, keeper: int):
    in_photos_library = exists().where(PhotosAssetAgentIdentity.photos_asset_id == Dive.photos_asset_id)
    return (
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


def caption_for(dive: Dive) -> str:
    """Caption in the format the Mac agent parses, for the person browsing Photos."""
    if dive.phase1_performance and dive.phase2_performance:
        grade = f"{dive.phase1_performance}/{dive.phase2_performance}"
    else:
        grade = dive.performance
    parts = [dive.dive_code, grade, dive.height]
    if dive.is_sync:
        parts.append("SYNC")
    return " ".join(p for p in parts if p)


def creation_date_for(dive: Dive, video: SessionVideo) -> str:
    if video.recorded_at is not None:
        # recorded_at is UTC, so dive_datetime is too.
        return dive.dive_datetime.replace(tzinfo=timezone.utc).isoformat()
    return dive.dive_datetime.replace(tzinfo=PARIS).isoformat()


def preview(db: Session) -> dict[str, Any]:
    keeper = primary_diver_id(db)
    done = exists().where(PhotosMirrorImport.dive_id == Dive.id, PhotosMirrorImport.status == "imported")
    rows = db.execute(
        _eligible(db, keeper).where(~done).order_by(Dive.dive_datetime.asc(), Dive.id.asc()).limit(PREVIEW_LIMIT)
    ).all()
    items = [
        {
            "dive_id": dive.id,
            "date": dive.dive_datetime.date().isoformat(),
            "caption": caption_for(dive),
            "duration_s": round(cand.effective_end_s - cand.effective_start_s, 2),
            "is_sync": bool(dive.is_sync),
            "is_lineup": bool(dive.is_lineup),
        }
        for dive, cand, _video in rows
    ]
    return {"keeper_diver_id": keeper, "count": len(items), "truncated": len(items) == PREVIEW_LIMIT, "items": items}


def _materialize(db: Session, keeper: int) -> None:
    missing = ~exists().where(PhotosMirrorImport.dive_id == Dive.id)
    rows = db.execute(
        _eligible(db, keeper).where(missing).order_by(Dive.dive_datetime.asc(), Dive.id.asc()).limit(MATERIALIZE_BATCH)
    ).all()
    for dive, cand, _video in rows:
        db.add(PhotosMirrorImport(dive_id=dive.id, candidate_id=cand.id, status="queued"))
    if rows:
        db.flush()


def lease(db: Session, *, agent_id: str) -> Optional[dict[str, Any]]:
    keeper = primary_diver_id(db)
    _materialize(db, keeper)
    now = datetime.utcnow()
    query = (
        select(PhotosMirrorImport)
        .where(
            PhotosMirrorImport.attempts < MAX_ATTEMPTS,
            or_(
                PhotosMirrorImport.status == "queued",
                (PhotosMirrorImport.status == "leased") & (PhotosMirrorImport.claimed_until < now),
            ),
        )
        .order_by(PhotosMirrorImport.id.asc())
        .limit(1)
    )
    if db.get_bind().dialect.name == "postgresql":
        query = query.with_for_update(skip_locked=True)
    row = db.execute(query).scalar_one_or_none()
    if row is None:
        db.commit()
        return None

    # Recheck eligibility at lease time: the dive may have been synced from
    # Photos, unpublished or its recording deleted since the row was queued.
    found = db.execute(_eligible(db, keeper).where(Dive.id == row.dive_id)).first()
    if found is None:
        row.status = "failed"
        row.last_error = "no_longer_eligible"
        db.commit()
        return None
    dive, cand, video = found

    token = str(uuid.uuid4())
    row.status = "leased"
    row.lease_token = token
    row.agent_id = agent_id[:100]
    row.claimed_until = now + LEASE_TTL
    row.attempts += 1
    row.source_etag = video.etag
    row.candidate_id = cand.id
    job = {
        "job_id": row.id,
        "dive_id": dive.id,
        "lease_token": token,
        "start_s": cand.effective_start_s,
        "end_s": cand.effective_end_s,
        "source_etag": video.etag,
        "color_transfer": video.color_transfer,
        "video_codec": video.video_codec,
        "creation_date": creation_date_for(dive, video),
        "caption": caption_for(dive),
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
    if not consume_attempt and row.attempts > 0:
        row.attempts -= 1
    row.status = "failed" if row.attempts >= MAX_ATTEMPTS else "queued"
    row.lease_token = None
    row.claimed_until = None
    row.last_error = error[:240]
    db.commit()


def complete(db: Session, *, job_id: int, agent_id: str, token: str, local_uuid: str,
             sha256: str, size_bytes: int, caption_applied: Optional[bool]) -> dict[str, Any]:
    if not UUID_RE.fullmatch(local_uuid) or not SHA256_RE.fullmatch(sha256) or size_bytes <= 0:
        raise HTTPException(422, "invalid_import_receipt")
    # The asset already exists in Photos, so a matching token is enough even
    # after the lease time passed: recording it is what prevents a duplicate.
    row = _leased_row(db, job_id, agent_id, token)
    clash = db.execute(
        select(PhotosMirrorImport.id).where(PhotosMirrorImport.local_uuid == local_uuid, PhotosMirrorImport.id != row.id)
    ).first()
    if clash is not None:
        raise HTTPException(409, "local_uuid_already_mapped")
    row.status = "imported"
    row.local_uuid = local_uuid
    row.sha256 = sha256
    row.size_bytes = size_bytes
    row.caption_applied = caption_applied
    row.imported_at = datetime.utcnow()
    row.lease_token = None
    row.claimed_until = None
    row.last_error = None
    db.commit()
    return {"status": "imported", "dive_id": row.dive_id}


def fail(db: Session, *, job_id: int, agent_id: str, token: str, error: str, defer: bool) -> dict[str, Any]:
    _leased_row(db, job_id, agent_id, token)
    _release(db, job_id, token, error=error, consume_attempt=not defer)
    return {"status": "released"}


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
