"""Support diagnostics and explicit, revision-checked repair operations."""
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
import json
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, Field
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.api.v1.admin_users import _check_origin, require_admin
from app.api.v1.auth import get_current_user
from app.api.v1.media import _media_error_code, _status_for_asset
from app.api.v1.session_clips import require_detection_enabled
from app.api.v1.session_videos import require_enabled
from app.config import get_settings
from app.database import get_db
from app.models.browser_upload import BrowserUploadJob
from app.models.dive import Dive
from app.models.diver import Diver, DiverAlias
from app.models.fediverse import DiveFediverseOptin
from app.models.matchmaking import ReviewExclusion
from app.models.media import MediaCacheEntry, MediaJob
from app.models.photos_asset import PhotosAsset
from app.models.security_audit_log import SecurityAuditEvent
from app.models.session_clip_triage import SessionClipCandidate, SessionDetectionJob
from app.models.session_video import SessionVideo
from app.models.user_auth import AppUser, UserDiverAccess
from app.services import session_clip_triage, session_detection, session_videos
from app.services.dive_access import can_manage_dive, is_pending, unscoped_reads, visible_dive_clause
from app.services.diver_identity import canonicalize_name, invalidate_analysis_cache
from app.services.media_cache import drain_reclaim_orphans, ready_entry_for_key
from app.services.media_jobs import ACTIVE_JOB_STATUSES, active_job_for_key, create_or_reuse_media_job
from app.services.media_keys import build_media_key
from app.services.user_access import can_user_access_video, opted_out_diver_ids, user_has_diver_access

SUPPORT_PREFIX = "/admin/support"
PREVIEW_RENDITION = "proxy_720p"


def support_actor(request: Request, response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "private, no-store"
    authorization = request.headers.get("authorization")
    if authorization is None:
        if request.method == "POST":
            _check_origin(request)
        return require_admin(get_current_user(request, db))
    settings = get_settings()
    scheme, _, supplied = authorization.partition(" ")
    token = (settings.support_repair_api_token if request.method == "POST"
             else settings.support_read_api_token).get_secret_value()
    if (not settings.user_auth_enabled or scheme.lower() != "bearer" or len(token) < 32
            or not compare_digest(supplied.encode(), token.encode())):
        raise HTTPException(401, "Invalid support credential")
    actor = db.get(AppUser, settings.support_api_actor_id)
    if not actor or not actor.is_active or not actor.is_admin:
        raise HTTPException(403, "Administrator access required")
    return actor


router = APIRouter(prefix=SUPPORT_PREFIX, dependencies=[Depends(support_actor)])


def page(rows, limit, serialize):
    return {"items": [serialize(row) for row in rows[:limit]],
            "next_before": rows[limit - 1].id if len(rows) > limit else None}


def descending(query, id_column, before, limit):
    if before is not None:
        query = query.filter(id_column < before)
    return query.order_by(id_column.desc()).limit(limit + 1).all()


def account(db, user_id):
    user = db.get(AppUser, user_id)
    if user is None:
        raise HTTPException(404, "Account not found")
    return user


@router.get("/accounts")
def accounts(q: str = Query(min_length=1, max_length=120), before: int | None = Query(None, gt=0),
             limit: int = Query(20, ge=1, le=50), db: Session = Depends(get_db)):
    needle = q.strip().lower()
    if not needle:
        raise HTTPException(422, "Enter a name or email")
    canonical = canonicalize_name(needle)
    with unscoped_reads(db):
        matching_alias = db.query(DiverAlias.id).filter(DiverAlias.diver_id == Diver.id,
            DiverAlias.canonical_alias.contains(canonical, autoescape=True)).exists()
        profile = db.query(UserDiverAccess.user_id).join(Diver).filter(
            UserDiverAccess.user_id == AppUser.id, UserDiverAccess.access_kind == "OWNER",
            bool(canonical), or_(Diver.canonical_name.contains(canonical, autoescape=True), matching_alias)).exists()
        query = db.query(AppUser).filter(or_(AppUser.email.icontains(needle, autoescape=True),
            AppUser.display_name.icontains(needle, autoescape=True), AppUser.handle.icontains(needle, autoescape=True), profile))
        return page(descending(query, AppUser.id, before, limit), limit,
                    lambda u: {"user_id": u.id, "display_name": u.display_name, "active": u.is_active})


@router.get("/accounts/{user_id}/profiles")
def profiles(user_id: int, before: int | None = Query(None, gt=0), limit: int = Query(20, ge=1, le=50),
             db: Session = Depends(get_db)):
    account(db, user_id)
    with unscoped_reads(db):
        query = db.query(Diver).join(UserDiverAccess).filter(
            UserDiverAccess.user_id == user_id, UserDiverAccess.access_kind == "OWNER")
        return page(descending(query, Diver.id, before, limit), limit,
                    lambda diver: {"diver_id": diver.id, "display_name": diver.display_name})


@router.get("/dives")
def dives(code: str = Query(min_length=1, max_length=16), diver_id: int = Query(gt=0),
          before: int | None = Query(None, gt=0), limit: int = Query(20, ge=1, le=50),
          db: Session = Depends(get_db)):
    with unscoped_reads(db):
        query = db.query(Dive).filter(Dive.diver_id == diver_id, Dive.dive_code == code.strip().upper())
        return page(descending(query, Dive.id, before, limit), limit,
                    lambda d: {"dive_id": d.id, "code": d.dive_code, "height": d.height,
                               "recorded_at": d.dive_datetime, "visibility": d.visibility})


def playback_readiness(url, cached_paths, cache_root):
    if not url:
        return "unavailable"
    resource = url.partition("?")[0]
    if resource not in cached_paths:
        return "remote_advertised"
    stored_path = cached_paths[resource]
    if not stored_path:
        return "local_cache_missing"
    try:
        path = Path(stored_path).resolve()
        if path.is_relative_to(cache_root) and path.is_file() and path.stat().st_size > 0:
            return "local_ready"
    except (OSError, RuntimeError):
        pass
    return "local_cache_missing"


def job_state(job):
    return {"id": job.id, "status": job.status, "progress": job.progress, "rendition": job.rendition,
            "updated_at": job.updated_at, "error_code": _media_error_code(job.last_error)}


def media_state(db, dive):
    asset = db.query(PhotosAsset).filter_by(video_uuid=dive.video_uuid).one_or_none() if dive.video_uuid else None
    if not asset:
        return None, {"status": "asset_missing", "playback_ready": False, "preview_ready": False, "job": None}
    state = _status_for_asset(db, asset)
    resources = {url.partition("?")[0] for url in (state.playback_url, state.preview_url) if url}
    selected = {entry.id: entry.playback_url.partition("?")[0] for entry in state.cache_entries
                if entry.playback_url.partition("?")[0] in resources}
    cached_paths = dict.fromkeys(selected.values())
    if selected:
        cached_paths.update({selected[entry_id]: path for entry_id, path in db.query(
            MediaCacheEntry.id, MediaCacheEntry.storage_path).filter(MediaCacheEntry.id.in_(selected))})
    cache_root = Path(get_settings().media_cache_root).resolve()
    playback = playback_readiness(state.playback_url, cached_paths, cache_root)
    preview = playback_readiness(state.preview_url, cached_paths, cache_root)
    return asset, {"status": state.status if playback != "local_cache_missing" else playback,
                   "playback_ready": playback in {"local_ready", "remote_advertised"},
                   "preview_ready": preview in {"local_ready", "remote_advertised"},
                   "playback_source": playback, "preview_source": preview,
                   "job": job_state(state.job) if state.job else None}


def diagnose_dive(db, user, dive):
    owns = dive.diver_id is not None and user_has_diver_access(db, user.id, dive.diver_id)
    scoped = visible_dive_clause((dive.diver_id,) if owns else (), user.is_admin, user.id)
    authorized = bool(user.is_active and db.query(Dive.id).filter(Dive.id == dive.id, scoped).first())
    manage = can_manage_dive(db, user, dive)
    playback = can_user_access_video(db, user, dive.video_uuid).allowed if dive.video_uuid else False
    if not user.is_active:
        reason = "account_disabled"
    elif not authorized:
        if is_pending(dive):
            reason = "awaiting_owner_acceptance"
        elif dive.diver_id is None:
            reason = "diver_unassigned"
        elif dive.visibility == "private":
            reason = "dive_private"
        elif opted_out_diver_ids(db, [dive.diver_id]):
            reason = "owner_sharing_disabled"
        else:
            reason = "access_denied"
    elif dive.is_lineup:
        reason = "lineup_excluded_from_library"
    else:
        reason = "allowed"
    _, media = media_state(db, dive)
    next_action = {
        "account_disabled": "resolve_sign_in",
        "awaiting_owner_acceptance": "ask_owner_to_accept",
        "diver_unassigned": "check_diver_assignment",
        "dive_private": "review_club_sharing",
        "owner_sharing_disabled": "ask_owner_about_sharing",
        "lineup_excluded_from_library": "open_lineup",
    }.get(reason)
    if next_action is None and playback and not media["playback_ready"]:
        status = media["status"]
        if status in ACTIVE_JOB_STATUSES:
            next_action = "follow_media_job"
        elif status == "local_cache_missing":
            next_action = "check_media_cache"
        elif status == "asset_missing":
            next_action = "check_source_import"
        else:
            next_action = "review_preview_retry"
    return {"user_id": user.id, "dive_id": dive.id, "diver_id": dive.diver_id, "visibility": dive.visibility,
            "reason": reason, "next_action": next_action, "in_unfiltered_library": authorized and not dive.is_lineup,
            "in_my_dives": authorized and owns and not dive.is_lineup,
            "can_view": authorized, "can_manage": manage, "playback_authorized": playback,
            "can_play": playback and media["playback_ready"], "media": media}


def find_dive(db, dive_id, *, lock=False):
    query = db.query(Dive).filter_by(id=dive_id)
    dive = (query.populate_existing().with_for_update() if lock else query).one_or_none()
    if dive is None:
        raise HTTPException(404, "Dive not found")
    return dive


@router.get("/accounts/{user_id}/dives/{dive_id}")
def dive_check(user_id: int, dive_id: int, db: Session = Depends(get_db)):
    with unscoped_reads(db):
        return diagnose_dive(db, account(db, user_id), find_dive(db, dive_id))


@router.get("/dives/{dive_id}/media-jobs")
def media_jobs(dive_id: int, before: int | None = Query(None, gt=0),
               limit: int = Query(20, ge=1, le=50), db: Session = Depends(get_db)):
    with unscoped_reads(db):
        dive = find_dive(db, dive_id)
        if not dive.video_uuid:
            return {"items": [], "next_before": None}
        query = db.query(MediaJob).join(PhotosAsset).filter(PhotosAsset.video_uuid == dive.video_uuid)
        return page(descending(query, MediaJob.id, before, limit), limit, job_state)


class Repair(BaseModel):
    # Omit the revision to preview. Return it to apply this exact decision.
    revision: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


class DiveRepair(Repair):
    action: Literal["share_with_club", "retry_preview"]


def repair_plan(payload, target, state, reason, *, done=False):
    revision = sha256(json.dumps([target, state], default=str, sort_keys=True).encode()).hexdigest()
    result = {"revision": revision, "state": jsonable_encoder(state),
              "outcome": "already_applied" if done else "blocked" if reason else "ready",
              "reason": reason}
    if payload.revision is None or done:
        return result
    if payload.revision != revision or reason:
        raise HTTPException(409, detail=result)
    return None


def audit(db, actor, action, *, user_id=None, diver_id=None, **target):
    db.add(SecurityAuditEvent(event_type="support_repair", actor_context="support-api",
        actor_note=str(actor.id), target_user_id=user_id, target_diver_id=diver_id,
        metadata_json=json.dumps({"action": action, **target})))


def owner_rows(db, diver_id):
    query = db.query(AppUser).join(UserDiverAccess).filter(
        UserDiverAccess.diver_id == diver_id, UserDiverAccess.access_kind == "OWNER").order_by(AppUser.id)
    # Choose only one blocking and one active account. The join is qualified
    # before the limit, so additional joint owners cannot hide an opt-out.
    return (query.filter(AppUser.library_sharing_enabled.is_(False)).first(),
            query.filter(AppUser.is_active.is_(True)).first())


def share_plan(db, user, dive, payload, lock):
    # Lock all owners while applying so a concurrent privacy toggle cannot
    # change the decisive owner preferences during publication.
    if lock:
        owners = db.query(AppUser.id).join(UserDiverAccess).filter(
            UserDiverAccess.diver_id == dive.diver_id, UserDiverAccess.access_kind == "OWNER")
        statement = owners.order_by(AppUser.id).with_for_update(of=AppUser).statement
        # Every joint owner's preference participates in the decision.
        with db.execute(statement.execution_options(yield_per=50)) as locked:
            for _ in locked.partitions(50):
                pass
    opted_out, active_owner = owner_rows(db, dive.diver_id)
    federation = db.get(DiveFediverseOptin, dive.id)
    reason = None
    if not user.is_active:
        reason = "account_disabled"
    elif is_pending(dive):
        reason = "awaiting_owner_acceptance"
    elif not dive.diver_id or not active_owner:
        reason = "no_active_owner"
    elif opted_out:
        reason = "owner_sharing_disabled"
    elif federation and federation.enabled:
        reason = "federation_enabled"
    elif dive.is_lineup or not dive.video_uuid:
        reason = "not_a_shareable_dive"
    done = not reason and dive.visibility == "public" and dive.club_members_only
    state = {"visibility": dive.visibility, "club_members_only": dive.club_members_only,
             "dive_revision": dive.updated_at, "diver_id": dive.diver_id}
    return repair_plan(payload, [payload.action, user.id, dive.id], state, reason, done=done)


def preview_plan(db, user, dive, payload):
    asset, media = media_state(db, dive)
    allowed = dive.video_uuid and can_user_access_video(db, user, dive.video_uuid).allowed
    reason = "playback_not_authorized" if not allowed else "asset_missing" if not asset else None
    key = build_media_key(dive.video_uuid, PREVIEW_RENDITION) if asset else None
    running = active_job_for_key(db, key) if key else None
    if not reason and media.get("preview_source") == "local_cache_missing" and ready_entry_for_key(db, key):
        reason = "cache_entry_needs_recovery"
    done = not reason and (media["preview_ready"] or running is not None)
    if running:
        media["preview_job_id"] = running.id
    plan = repair_plan(payload, [payload.action, user.id, dive.id, asset.id if asset else None],
                       media, reason, done=done)
    return asset, plan


@router.post("/accounts/{user_id}/dives/{dive_id}/repair")
def dive_repair(user_id: int, dive_id: int, payload: DiveRepair,
                actor=Depends(support_actor), db: Session = Depends(get_db)):
    with unscoped_reads(db):
        user = account(db, user_id)
        dive = find_dive(db, dive_id)
        applying = payload.revision is not None
        if applying:
            # Follow the same lock order as ownership writers and sharing backfill.
            diver_id = dive.diver_id
            if diver_id is not None:
                db.get(Diver, diver_id, with_for_update=True)
            dive = find_dive(db, dive_id, lock=True)
            if dive.diver_id != diver_id:
                raise HTTPException(409, "Dive ownership changed")
        if payload.action == "share_with_club":
            plan = share_plan(db, user, dive, payload, applying)
            if plan is not None:
                return plan
            dive.visibility, dive.club_members_only, dive.updated_at = "public", True, datetime.utcnow()
            exclusion = db.get(ReviewExclusion, dive.id)
            if exclusion is None:
                db.add(ReviewExclusion(dive_id=dive.id, excluded=True))
            else:
                exclusion.excluded = True
            invalidate_analysis_cache(db)
        else:
            asset, plan = preview_plan(db, user, dive, payload)
            if plan is not None:
                return plan
            create_or_reuse_media_job(db, asset, PREVIEW_RENDITION, "support_retry")
        audit(db, actor, payload.action, user_id=user.id, diver_id=dive.diver_id, dive_id=dive.id)
        db.commit()
        if payload.action == "retry_preview":
            drain_reclaim_orphans(db)
        return {"outcome": "applied", "verification": diagnose_dive(db, user, dive)}


def browser_state(row):
    failure = {
        "Upload interrupted; please retry": "upload_interrupted",
        "Video processing interrupted repeatedly; please retry": "processing_interrupted",
        "Upload account is no longer active": "account_disabled",
        "Choose a diver you own": "diver_assignment_changed",
        "Diver not found": "diver_missing",
    }.get(row.last_error, "processing_failed") if row.status == "failed" else None
    return {"id": row.id, "upload_id": row.upload_id, "status": row.status,
            "attempts": row.attempts, "dive_id": row.result_id, "updated_at": row.updated_at,
            "error_code": failure,
            "next_action": ("fix_account_or_assignment" if failure in {"account_disabled", "diver_assignment_changed", "diver_missing"}
                            else "upload_again" if failure else None)}


@router.get("/accounts/{user_id}/imports")
def browser_imports(user_id: int, before: int | None = Query(None, gt=0),
                    status: Literal["receiving", "uploading", "queued", "processing", "ready", "failed"] | None = None,
                    limit: int = Query(20, ge=1, le=50), db: Session = Depends(get_db)):
    account(db, user_id)
    query = db.query(BrowserUploadJob).filter_by(user_id=user_id)
    if status is not None:
        query = query.filter_by(status=status)
    return page(descending(query, BrowserUploadJob.id, before, limit), limit, browser_state)


@router.get("/accounts/{user_id}/imports/{import_id}")
def browser_import(user_id: int, import_id: int, db: Session = Depends(get_db)):
    row = db.query(BrowserUploadJob).filter_by(user_id=user_id, id=import_id).one_or_none()
    if row is None:
        raise HTTPException(404, "Import not found")
    return browser_state(row)


def recording_state(row, detection=None):
    if row.status == "failed":
        next_action = "retry_ingest" if row.attempts >= session_videos.MAX_ATTEMPTS else "waiting_for_retry"
    else:
        next_action = None
    return {"id": row.id, "session_id": row.session_id, "owner_user_id": row.owner_user_id,
            "status": row.status, "attempts": row.attempts, "updated_at": row.updated_at,
            "next_action": next_action, "detection": detection,
            "error_code": ("no_video_stream" if row.last_error == "no video stream" else "probe_failed") if row.status == "failed" else None}


def recording(db, video_id, lock=False):
    query = db.query(SessionVideo).filter_by(id=video_id, deleted_at=None)
    row = (query.populate_existing().with_for_update() if lock else query).one_or_none()
    if row is None:
        raise HTTPException(404, "Recording not found")
    return row


@router.get("/recordings", dependencies=[Depends(require_enabled)])
def recordings(session_id: int | None = Query(None, gt=0), owner_user_id: int | None = Query(None, gt=0),
               status: Literal["pending", "probing", "ready", "failed"] | None = None,
               before: int | None = Query(None, gt=0), limit: int = Query(20, ge=1, le=50),
               db: Session = Depends(get_db)):
    query = db.query(SessionVideo).filter_by(deleted_at=None)
    if session_id is not None:
        query = query.filter_by(session_id=session_id)
    if owner_user_id is not None:
        query = query.filter_by(owner_user_id=owner_user_id)
    if status is not None:
        query = query.filter_by(status=status)
    rows = descending(query, SessionVideo.id, before, limit)
    if not rows or not get_settings().session_detection_enabled:
        return page(rows, limit, recording_state)
    jobs = {job.session_video_id: job for job in db.query(SessionDetectionJob)
            .filter(SessionDetectionJob.session_video_id.in_([row.id for row in rows[:limit]]))}
    return page(rows, limit, lambda row: recording_state(row, detection_state(row, jobs.get(row.id))))


def detection_state(row, job):
    return session_detection.public_status(job if job and job.source_etag == row.etag else None, row)


@router.get("/recordings/{video_id}", dependencies=[Depends(require_enabled)])
def recording_detail(video_id: int, db: Session = Depends(get_db)):
    row = recording(db, video_id)
    detection = None
    if get_settings().session_detection_enabled:
        detection = detection_state(row, db.get(SessionDetectionJob, video_id))
    return recording_state(row, detection)


def clip_state(row):
    return {"id": row.id, "triage_status": row.triage_status, "status": row.extraction_status,
            "attempts": row.extraction_attempts, "dive_id": row.dive_id,
            "updated_at": row.updated_at,
            "error_code": "extraction_failed" if row.extraction_status == "failed" else None}


def clip(db, video_id, candidate_id, lock=False):
    query = db.query(SessionClipCandidate).filter_by(id=candidate_id, session_video_id=video_id)
    row = (query.populate_existing().with_for_update() if lock else query).one_or_none()
    if row is None:
        raise HTTPException(404, "Clip not found")
    return row


@router.get("/recordings/{video_id}/clips", dependencies=[Depends(require_enabled)])
def recording_clips(video_id: int, before: int | None = Query(None, gt=0),
                    limit: int = Query(20, ge=1, le=50), db: Session = Depends(get_db)):
    recording(db, video_id)
    query = db.query(SessionClipCandidate).filter_by(session_video_id=video_id)
    return page(descending(query, SessionClipCandidate.id, before, limit), limit, clip_state)


@router.get("/recordings/{video_id}/clips/{candidate_id}", dependencies=[Depends(require_enabled)])
def clip_detail(video_id: int, candidate_id: int, db: Session = Depends(get_db)):
    recording(db, video_id)
    return clip_state(clip(db, video_id, candidate_id))


@router.post("/recordings/{video_id}/retry-ingest", dependencies=[Depends(require_enabled)])
def retry_ingest(video_id: int, payload: Repair, actor=Depends(support_actor), db: Session = Depends(get_db)):
    row = recording(db, video_id, lock=payload.revision is not None)
    state = recording_state(row)
    eligible = state["next_action"] == "retry_ingest"
    done = row.status in {"pending", "probing", "ready"}
    plan = repair_plan(payload, ["retry_ingest", video_id], state,
                       None if eligible or done else "automatic_retry_pending", done=done)
    if plan is not None:
        return plan
    row.status, row.attempts, row.last_error, row.claimed_at = "pending", 0, None, None
    row.updated_at = datetime.utcnow()
    audit(db, actor, "retry_ingest", user_id=row.owner_user_id, video_id=row.id)
    db.commit()
    return {"outcome": "applied", "verification": recording_state(row)}


@router.post("/recordings/{video_id}/retry-detection",
             dependencies=[Depends(require_enabled), Depends(require_detection_enabled)])
def retry_detection(video_id: int, payload: Repair, actor=Depends(support_actor), db: Session = Depends(get_db)):
    row = recording(db, video_id)
    applying = payload.revision is not None
    if applying:
        session_id = row.session_id
        session_detection.lock_training_session(db, session_id)
        row = recording(db, video_id, lock=True)
        if row.session_id != session_id:
            raise HTTPException(409, "Recording moved")
    job = db.get(SessionDetectionJob, video_id, with_for_update=applying)
    current = job if job and job.source_etag == row.etag else None
    status = session_detection.public_status(current, row)
    # Progress and ETA move while a lease is running. Use the job revision
    # and state, not the live estimate, when comparing repair snapshots.
    state = {"status": status["status"], "attempt": current.attempts if current else None,
             "queued_at": current.queued_at if current else None, "recording_revision": row.updated_at}
    eligible = row.status == "ready" and session_detection.eligible(row)
    reason = "recording_unavailable" if not eligible else None
    done = eligible and status["status"] in {"queued", "running", "complete"}
    plan = repair_plan(payload, ["retry_detection", video_id], state, reason, done=done)
    if plan is not None:
        return plan
    audit(db, actor, "retry_detection", user_id=row.owner_user_id, video_id=row.id)
    return {"outcome": "applied", "verification": session_detection.queue(db, video_id, actor)}


@router.post("/recordings/{video_id}/clips/{candidate_id}/retry-extraction", dependencies=[Depends(require_enabled)])
def retry_extraction(video_id: int, candidate_id: int, payload: Repair,
                     actor=Depends(support_actor), db: Session = Depends(get_db)):
    applying = payload.revision is not None
    row = recording(db, video_id, lock=applying)
    candidate = clip(db, video_id, candidate_id, lock=applying)
    eligible = row.status == "ready" and candidate.triage_status == "kept" and candidate.dive_id is None
    done = candidate.triage_status == "kept" and (candidate.dive_id is not None or
                                                 candidate.extraction_status in {"queued", "claimed", "extracting", "ready", "published"})
    reason = "clip_not_retryable" if not eligible or candidate.extraction_status != "failed" else None
    state = {**clip_state(candidate), "cut_revision": candidate.cut_revision, "recording_revision": row.updated_at}
    plan = repair_plan(payload, ["retry_extraction", video_id, candidate_id], state, reason, done=done)
    if plan is not None:
        return plan
    audit(db, actor, "retry_extraction", user_id=row.owner_user_id, video_id=row.id, candidate_id=candidate_id)
    session_clip_triage.retry_candidate_extraction(db, actor, candidate_id)
    return {"outcome": "applied", "verification": clip_state(candidate)}
