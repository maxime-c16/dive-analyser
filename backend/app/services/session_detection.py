"""Lease whole-session scans and publish their entry proposals atomically."""

from bisect import bisect_left
from datetime import datetime, timedelta
import logging
import math
import re
from statistics import median
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, case, extract, func, or_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.notification import Notification
from app.models.session import Session as TrainingSession
from app.models.session_clip_triage import SessionClipCandidate, SessionClipRun, SessionClipRunMatch, SessionDetectionJob
from app.models.session_video import SessionVideo
from app.models.user_auth import AppUser
from app.services import notification_service, session_clip_triage as triage, session_videos

logger = logging.getLogger(__name__)

DETECTOR_VERSION = "crossing-v1"
LEASE = timedelta(minutes=5)
MAX_ATTEMPTS = 3
MAX_EVENTS = 10_000
EVENT_MATCH_MS = 600  # Inclusive; whole milliseconds so +600 ms never misses on float error.


def eligible(video: SessionVideo) -> bool:
    return bool(
        video.size_bytes and video.size_bytes > 0
        and video.duration_seconds and math.isfinite(video.duration_seconds)
        and video.duration_seconds >= triage.MIN_CLIP_SPAN_S
        and re.fullmatch(r"[a-zA-Z0-9-]{1,80}", video.etag or "")
    )


# Seconds of wall time per second of footage (download + scan) before any
# job has finished with timings; replaced by the measured median.
DEFAULT_SECONDS_PER_FOOTAGE_S = 0.45
RATE_SAMPLE = 20
# Below this reported fraction the extrapolation is noise; use the rate.
MIN_PROGRESS_FOR_EXTRAPOLATION = 0.08
ETA_FRESHNESS = timedelta(seconds=75)


def seconds_per_footage_second(db: Session) -> float:
    """Median processing speed of the most recent finished scans (bounded)."""
    rows = (
        db.query(SessionDetectionJob.started_at, SessionDetectionJob.finished_at, SessionVideo.duration_seconds)
        .join(SessionVideo, SessionVideo.id == SessionDetectionJob.session_video_id)
        .filter(
            SessionDetectionJob.status == "complete",
            SessionDetectionJob.started_at.is_not(None),
            SessionDetectionJob.finished_at.is_not(None),
            SessionVideo.duration_seconds > 0,
            SessionVideo.etag == SessionDetectionJob.source_etag,
        )
        .order_by(SessionDetectionJob.finished_at.desc(), SessionDetectionJob.session_video_id.asc())
        .limit(RATE_SAMPLE)
        .all()
    )
    rates = [
        (finished - started).total_seconds() / duration
        for started, finished, duration in rows
        if finished > started and math.isfinite(duration)
    ]
    if not rates:
        return DEFAULT_SECONDS_PER_FOOTAGE_S
    return median(rates)


def public_status(
    job: SessionDetectionJob | None,
    video: SessionVideo | None = None,
    *,
    rate: float | None = None,
    now: datetime | None = None,
) -> dict:
    """Viewer-safe state; `progress` (0..1) and `eta_seconds` drive the progress bar."""
    if job is None:
        return {"status": "idle", "count": None, "progress": None, "eta_seconds": None}
    now = now or datetime.utcnow()
    status = job.status
    if status == "running" and (job.claim_until is None or job.claim_until <= now):
        status = "failed" if job.attempts >= MAX_ATTEMPTS else "queued"
    progress = None
    eta = None
    if status == "running":
        # None until the worker reports (older Mac agents never do): an
        # indeterminate bar, never a bar stuck at 0 %.
        progress = None if job.progress is None else max(0.0, min(1.0, float(job.progress)))
        elapsed = (now - job.started_at).total_seconds() if job.started_at else 0.0
        last_report = job.claim_until - LEASE
        if last_report >= now - ETA_FRESHNESS:
            if progress is not None and progress >= MIN_PROGRESS_FOR_EXTRAPOLATION and job.started_at:
                # The reported fraction belongs to the last heartbeat, not this poll.
                elapsed_at_report = max(0.0, (last_report - job.started_at).total_seconds())
                eta = elapsed_at_report / progress - elapsed
            elif video is not None and video.duration_seconds and rate:
                eta = video.duration_seconds * rate - elapsed
        if eta is not None and eta <= 0:
            eta = None  # overran the estimate: say nothing rather than "5 s" forever
    return {
        "status": status,
        "count": job.proposal_count,
        "progress": None if progress is None else round(progress, 3),
        "eta_seconds": None if eta is None else max(5, int(round(eta))),
    }


def _reset_attempt(job: SessionDetectionJob) -> None:
    job.claim_until = job.claim_token = job.agent_id = job.run_id = job.proposal_count = None
    job.started_at = job.finished_at = job.progress = job.next_settlement_at = None


def lock_training_session(db: Session, session_id: int | None) -> TrainingSession | None:
    """Serialize batch membership (queue/auto_queue) and settlement notifications in one lock order."""
    if session_id is None:
        return None
    return (
        db.query(TrainingSession)
        .filter(TrainingSession.id == session_id)
        .with_for_update()
        .first()
    )


def queue(db: Session, video_id: int, user) -> dict:
    # Lock order: TrainingSession -> SessionVideo -> SessionDetectionJob.
    sess_row = db.query(SessionVideo.session_id).filter(SessionVideo.id == video_id).first()
    if sess_row is not None:
        lock_training_session(db, sess_row[0])
    video = _video(db, video_id, lock=True)
    if not triage.can_manage_video(user, video):
        raise HTTPException(404, "Session video not found")
    if sess_row is not None and video.session_id != sess_row[0]:
        raise HTTPException(409, "Recording moved")
    if not eligible(video):
        raise HTTPException(409, "Original identity unavailable")
    job = db.get(SessionDetectionJob, video_id, with_for_update=True)
    if job is None:
        job = SessionDetectionJob(session_video_id=video.id)
        db.add(job)
    elif job.source_etag == video.etag and public_status(job)["status"] not in ("failed", "unsupported"):
        # An unrecognized camera view is retryable: detector updates add views.
        rate = seconds_per_footage_second(db) if job.status == "running" else None
        return public_status(job, video, rate=rate)
    job.requested_by = user.id
    job.source_etag = video.etag
    job.status, job.attempts = "queued", 0
    job.queued_at = datetime.utcnow()
    _reset_attempt(job)
    status = public_status(job)
    db.commit()
    return status


def _auto_start_enabled() -> bool:
    settings = get_settings()
    return bool(settings.session_detection_enabled and settings.session_detection_auto_start)


def enqueue_in_transaction(db: Session, video: SessionVideo) -> dict | None:
    """Queue detection for `video` within the caller's open transaction (no commit).

    Called atomically alongside the `status="ready"` transition in `session_videos.ingest_object`
    so a ready video never misses its detection job.
    """
    if not _auto_start_enabled():
        return None
    if video is None or video.status != "ready" or video.deleted_at is not None or not eligible(video):
        return None
    lock_training_session(db, video.session_id)
    job = db.get(SessionDetectionJob, video.id, with_for_update=True)
    if job is not None and job.source_etag == video.etag:
        # Already tracked for this exact original (including failed/unsupported):
        # never auto-retry in a loop; manual retry stays available in the UI.
        return None
    if job is None:
        job = SessionDetectionJob(session_video_id=video.id)
        db.add(job)
    job.requested_by = video.owner_user_id
    job.source_etag = video.etag
    job.status, job.attempts = "queued", 0
    job.queued_at = datetime.utcnow()
    _reset_attempt(job)
    # The job now exists: any retry marker from a transient enqueue failure is
    # satisfied atomically with this queueing.
    video.detection_retry_at = None
    db.flush()
    return public_status(job)


def auto_queue(db: Session, video_id: int) -> dict | None:
    """Idempotently queue detection for a ready session video without retrying prior attempts."""
    if not _auto_start_enabled():
        return None
    sess_row = db.query(SessionVideo.session_id).filter(SessionVideo.id == video_id).first()
    if sess_row is not None:
        lock_training_session(db, sess_row[0])
    video = (
        db.query(SessionVideo)
        .filter(
            SessionVideo.id == video_id,
            SessionVideo.status == "ready",
            SessionVideo.deleted_at.is_(None),
        )
        .populate_existing()
        .with_for_update()
        .first()
    )
    if video is not None and sess_row is not None and video.session_id != sess_row[0]:
        return None
    status = enqueue_in_transaction(db, video) if video is not None else None
    if status is None:
        return None
    db.commit()
    return status


# Retry for transient auto-enqueue failures: ingestion commits `ready` and
# persists `detection_retry_at`, and this pass recovers the missing job.
ENQUEUE_RETRY_DELAY = timedelta(minutes=5)
ENQUEUE_RETRY_BATCH = 10


def retry_pending_auto_starts(
    db: Session,
    *,
    limit: int = ENQUEUE_RETRY_BATCH,
    notifications: list | None = None,
    now: datetime | None = None,
) -> int:
    """Queue auto-detection for ready videos whose initial enqueue failed.

    Bounded: at most `limit` due markers per pass, ordered by retry time. A
    retry that still fails is pushed back by `ENQUEUE_RETRY_DELAY` so one
    poison video cannot starve later ones. Recovery funnels through
    `auto_queue`, so it is idempotent (never retries a tracked/failed job),
    needs no B2 listing or re-probe, and sends no arrival notification. When
    auto-start is off the markers are left alone (the settlement hold below
    ignores them) so re-enabling recovers the missed videos.
    """
    now = now or datetime.utcnow()
    if not _auto_start_enabled():
        return 0
    due_ids = [
        row[0]
        for row in db.query(SessionVideo.id)
        .filter(
            SessionVideo.status == "ready",
            SessionVideo.deleted_at.is_(None),
            SessionVideo.detection_retry_at.is_not(None),
            SessionVideo.detection_retry_at <= now,
        )
        .order_by(SessionVideo.detection_retry_at, SessionVideo.id)
        .limit(limit)
        .with_for_update(skip_locked=True)
        .all()
    ]
    db.rollback()
    if not due_ids:
        return 0
    recovered = 0
    settled: dict[tuple[int, int], object] = {}
    for vid in due_ids:
        try:
            queued = auto_queue(db, vid)
        except Exception as exc:
            db.rollback()
            logger.warning(
                "shared sessions: detection retry deferred for video %s (%s)",
                vid, type(exc).__name__,
            )
            db.query(SessionVideo).filter_by(id=vid).update(
                {SessionVideo.detection_retry_at: now + ENQUEUE_RETRY_DELAY},
                synchronize_session=False,
            )
            db.commit()
            continue
        if queued is not None:
            recovered += 1
            continue
        # Terminal: ineligible, moved, or already tracked for this original
        # (including a deliberately failed job, which is never auto-retried).
        # Release the hold; the session settles if nothing else is active.
        video = db.get(SessionVideo, vid)
        if video is not None:
            video.detection_retry_at = None
            if video.session_id is not None and video.owner_user_id is not None:
                settled.setdefault((video.session_id, video.owner_user_id), video.recorded_date)
        db.commit()
    for (session_id, owner_user_id), recorded_date in settled.items():
        rows = notify_session_ready_if_settled(
            db, session_id=session_id, owner_user_id=owner_user_id, recorded_date=recorded_date,
        )
        if rows:
            if notifications is not None:
                notifications.extend(rows)
            else:
                from app.services import notification_service
                notification_service.fanout_in_background([row.id for row in rows])
    return recovered


def _video(db: Session, video_id: int, *, lock: bool = False) -> SessionVideo:
    query = db.query(SessionVideo).filter(
        SessionVideo.id == video_id,
        SessionVideo.status == "ready",
        SessionVideo.deleted_at.is_(None),
    )
    video = (query.populate_existing().with_for_update() if lock else query).first()
    if video is None:
        raise HTTPException(404, "Session video not found")
    return video


def video_status(db: Session, video_id: int, user) -> dict:
    video = _video(db, video_id)
    if not triage.can_manage_video(user, video):
        raise HTTPException(404, "Session video not found")
    job = db.get(SessionDetectionJob, video_id)
    if job is None or job.source_etag != video.etag:
        return public_status(None)
    rate = seconds_per_footage_second(db) if job.status == "running" else None
    return public_status(job, video, rate=rate)


# An upload stuck in probing longer than this no longer holds back alerts.
PROBING_HOLD = timedelta(hours=2)
# Postponed targets yield to other sessions when ingestion or a scan is active.
SETTLEMENT_RETRY = timedelta(minutes=5)
SETTLEMENT_SWEEP_LIMIT = 10


def sweep_settlements(db: Session, *, notifications: list | None = None, now: datetime | None = None) -> int:
    """Reserve due checks briefly so a crash leaves retryable work in the database."""
    now = now or datetime.utcnow()
    due = (
        db.query(SessionDetectionJob, SessionVideo)
        .join(SessionVideo, SessionVideo.id == SessionDetectionJob.session_video_id)
        .filter(SessionDetectionJob.next_settlement_at <= now)
        .order_by(SessionDetectionJob.next_settlement_at, SessionDetectionJob.session_video_id)
        .limit(SETTLEMENT_SWEEP_LIMIT)
        .with_for_update(of=SessionDetectionJob, skip_locked=True)
        .all()
    )
    if not due:
        return 0
    targets = {}
    for job, video in due:
        if (video.session_id is None or video.owner_user_id is None or video.deleted_at is not None
                or video.status != "ready" or video.etag != job.source_etag):
            job.next_settlement_at = None
        else:
            job.next_settlement_at = now + SETTLEMENT_RETRY
            targets.setdefault((video.session_id, video.owner_user_id), video.recorded_date)
    db.commit()
    delivered = 0
    for (session_id, owner_user_id), recorded_date in targets.items():
        rows = notify_session_ready_if_settled(
            db, session_id=session_id, owner_user_id=owner_user_id, recorded_date=recorded_date,
        )
        delivered += len(rows)
        if notifications is not None:
            notifications.extend(rows)
    return delivered


def reconcile_expired_leases(
    db: Session,
    *,
    limit: int = 20,
    notifications: list | None = None,
) -> int:
    """Finalize running jobs whose final attempt expired so their sessions still settle and notify."""
    now = datetime.utcnow()
    expired_ids = [
        vid
        for (vid,) in db.query(SessionDetectionJob.session_video_id)
        .filter(
            SessionDetectionJob.status == "running",
            SessionDetectionJob.claim_until <= now,
            SessionDetectionJob.attempts >= MAX_ATTEMPTS,
        )
        .order_by(SessionDetectionJob.claim_until.asc(), SessionDetectionJob.session_video_id.asc())
        .limit(limit)
        .all()
    ]
    if not expired_ids:
        return 0
    settled_targets: dict[tuple[int, int], object] = {}
    finalized = 0
    for vid in expired_ids:
        video = (
            db.query(SessionVideo)
            .filter(SessionVideo.id == vid)
            .with_for_update()
            .first()
        )
        job = db.get(SessionDetectionJob, vid, with_for_update=True)
        if (
            job is None
            or job.status != "running"
            or job.claim_until is None
            or job.claim_until > now
            or job.attempts < MAX_ATTEMPTS
        ):
            continue
        job.status = "failed"
        job.claim_until = None
        job.claim_token = None
        job.finished_at = now
        finalized += 1
        if (
            video is not None
            and video.status == "ready"
            and video.deleted_at is None
            and video.etag == job.source_etag
            and video.session_id is not None
            and video.owner_user_id is not None
        ):
            job.next_settlement_at = now
            settled_targets.setdefault((video.session_id, video.owner_user_id), video.recorded_date)
    if finalized:
        db.commit()
        for (session_id, owner_user_id), recorded_date in settled_targets.items():
            rows = notify_session_ready_if_settled(
                db,
                session_id=session_id,
                owner_user_id=owner_user_id,
                recorded_date=recorded_date,
            )
            if notifications is not None:
                notifications.extend(rows)
    return finalized


def lease(db: Session, agent_id: str, *, notifications: list | None = None) -> dict | None:
    reconcile_expired_leases(db, notifications=notifications)
    sweep_settlements(db, notifications=notifications)
    now = datetime.utcnow()
    pair = (
        db.query(SessionDetectionJob, SessionVideo)
        .join(SessionVideo, SessionVideo.id == SessionDetectionJob.session_video_id)
        .filter(
            SessionVideo.status == "ready",
            SessionVideo.deleted_at.is_(None),
            SessionVideo.etag == SessionDetectionJob.source_etag,
            SessionDetectionJob.attempts < MAX_ATTEMPTS,
            or_(
                SessionDetectionJob.status == "queued",
                and_(SessionDetectionJob.status == "running", SessionDetectionJob.claim_until <= now),
            ),
        )
        .order_by(SessionDetectionJob.queued_at, SessionDetectionJob.session_video_id)
        .with_for_update(of=SessionDetectionJob, skip_locked=True)
        .first()
    )
    if pair is None:
        return None
    job, video = pair
    try:
        url = session_videos.presign_get(video.bucket, video.object_key, 3600, if_match=job.source_etag)
    except session_videos.SessionsStorageUnavailable:
        raise HTTPException(503, "Session storage unavailable") from None
    job.status = "running"
    job.agent_id = agent_id
    job.claim_token = str(uuid4())
    job.claim_until = now + LEASE
    job.attempts += 1
    job.started_at, job.finished_at, job.progress = now, None, None
    result = {
        "video_id": video.id, "lease_token": job.claim_token, "etag": job.source_etag,
        "size_bytes": video.size_bytes, "source_url": url,
    }
    session_id, owner_id, day = video.session_id, video.owner_user_id, video.recorded_date
    db.commit()
    if notifications is not None and session_id is not None and owner_id is not None:
        notification = notify_detection_started(
            db, session_id, owner_id, day, result["video_id"], result["lease_token"],
        )
        if notification is not None:
            notifications.append(notification)
    return result


def _claimed(db: Session, video_id: int, agent_id: str, token: str, *, finished=False) -> SessionDetectionJob:
    job = db.get(SessionDetectionJob, video_id, with_for_update=True)
    if job is None or job.agent_id != agent_id or job.claim_token != token:
        raise HTTPException(409, "Session detection lease lost")
    if finished and job.status == "complete":
        return job
    if job.status != "running" or job.claim_until <= datetime.utcnow():
        raise HTTPException(409, "Session detection lease lost")
    return job


def heartbeat(db: Session, video_id: int, agent_id: str, token: str, *, progress: float | None = None) -> None:
    job = _claimed(db, video_id, agent_id, token)
    job.claim_until = datetime.utcnow() + LEASE
    if progress is not None and math.isfinite(progress):
        # Monotonic: a retried or reordered heartbeat never moves the bar back.
        job.progress = max(float(job.progress or 0.0), min(0.99, max(0.0, progress)))
    db.commit()


def fail(
    db: Session,
    video_id: int,
    agent_id: str,
    token: str,
    *,
    unsupported: bool,
    notifications: list | None = None,
) -> None:
    video = (
        db.query(SessionVideo)
        .filter(SessionVideo.id == video_id)
        .with_for_update()
        .first()
    )
    job = _claimed(db, video_id, agent_id, token)
    can_settle = bool(
        video is not None
        and video.status == "ready"
        and video.deleted_at is None
        and video.etag == job.source_etag
    )
    session_id = video.session_id if can_settle else None
    owner_user_id = video.owner_user_id if can_settle else None
    recorded_date = video.recorded_date if can_settle else None
    job.status = "unsupported" if unsupported else "failed"
    job.claim_until = None
    job.claim_token = None
    job.finished_at = datetime.utcnow()
    if can_settle and session_id is not None and owner_user_id is not None:
        job.next_settlement_at = job.finished_at
    db.commit()
    if can_settle:
        rows = notify_session_ready_if_settled(
            db,
            session_id=session_id,
            owner_user_id=owner_user_id,
            recorded_date=recorded_date,
        )
        if notifications is not None:
            notifications.extend(rows)


def _ms(seconds: float) -> int:
    return round(seconds * 1000)


def _write_run(db: Session, video: SessionVideo, job: SessionDetectionJob, camera: str, events: list[tuple[float, float]]) -> SessionClipRun:
    duration = video.duration_seconds
    # Rounding can carry a timestamp just below the end onto or past it, so check after rounding.
    point_events = [(rounded, score) for time, score in events if 0 <= time and (rounded := round(time, 3)) < duration]
    if len(point_events) != len(events) or any(
        first[0] >= second[0] for first, second in zip(point_events, point_events[1:])
    ):
        raise HTTPException(422, "Proposals must have distinct, increasing timestamps inside the video")

    # The candidate cap also bounds the historical points read for one video.
    # An assignment child is a second diver for the same clip, never a detection.
    prior = (
        db.query(SessionClipCandidate.id, SessionClipCandidate.start_s, SessionClipCandidate.end_s,
                 SessionClipCandidate.detector_meta)
        .filter_by(session_video_id=video.id, assignment_parent_id=None)
        .limit(triage.MAX_CANDIDATES_PER_VIDEO + 1)
        .all()
    )
    historical = sorted((_ms(t), row.id) for row in prior if (t := triage._detection_time_s(row)) is not None)
    run = SessionClipRun(
        session_video_id=video.id, detector_name="Depth crossing", detector_version=DETECTOR_VERSION,
        params_json={"camera": camera}, submitted_by_user_id=job.requested_by, submitted_count=len(events),
    )
    db.add(run)
    db.flush()
    new_rows = []
    matches = []
    for time, score in point_events:
        start, end = max(0.0, time - 4.0), min(duration, time + 2.0)
        if end - start < triage.MIN_CLIP_SPAN_S:
            start = max(0.0, end - triage.MIN_CLIP_SPAN_S)
        time_ms = _ms(time)
        i = bisect_left(historical, (time_ms, 0))
        closest = min(
            ((abs(historical[k][0] - time_ms), k) for k in (i - 1, i) if 0 <= k < len(historical)),
            default=None,
        )
        if closest and closest[0] <= EVENT_MATCH_MS:
            _, candidate_id = historical.pop(closest[1])
            matches.append(SessionClipRunMatch(
                run_id=run.id, candidate_id=candidate_id, raw_start_s=start, raw_end_s=end, was_new=False,
            ))
        else:
            candidate = SessionClipCandidate(
                session_video_id=video.id, first_run_id=run.id, latest_run_id=run.id,
                start_s=start, end_s=end, detector_meta={"t_s": time, "score": score},
            )
            new_rows.append(candidate)

    if len(prior) + len(new_rows) > triage.MAX_CANDIDATES_PER_VIDEO:
        raise HTTPException(422, "Session clip candidate limit reached")
    db.add_all(new_rows)
    db.flush()
    triage.insert_run_matches(db, matches + [
        SessionClipRunMatch(
            run_id=run.id, candidate_id=row.id, raw_start_s=row.start_s, raw_end_s=row.end_s,
            was_new=True, overlap_iou=1.0,
        )
        for row in new_rows
    ])
    run.created_count, run.deduped_count = len(new_rows), len(matches)
    return run


def _scoped_video_filters(session_id: int, owner: AppUser) -> list:
    """Scope session detection counts strictly to what `owner` is authorized to triage."""
    filters = [
        SessionVideo.session_id == session_id,
        SessionVideo.deleted_at.is_(None),
    ]
    if not owner.is_admin:
        filters.append(SessionVideo.owner_user_id == owner.id)
    return filters


def _session_jobs(db: Session, session_id: int, user: AppUser, *columns):
    return (
        db.query(*columns)
        .select_from(SessionDetectionJob)
        .join(SessionVideo, SessionVideo.id == SessionDetectionJob.session_video_id)
        .filter(
            *_scoped_video_filters(session_id, user),
            SessionVideo.status == "ready",
            SessionVideo.etag == SessionDetectionJob.source_etag,
        )
    )


def _active_job_states(now: datetime):
    job = SessionDetectionJob
    running = and_(job.status == "running", job.claim_until > now)
    queued = or_(job.status == "queued", and_(
        job.status == "running", job.claim_until <= now, job.attempts < MAX_ATTEMPTS,
    ))
    return running, queued


def training_progress(db: Session, session_id: int, user: AppUser) -> dict | None:
    """Aggregate progress and estimated scan work across the whole manageable session."""
    now = datetime.utcnow()
    job = SessionDetectionJob
    running, queued = _active_job_states(now)
    active = or_(running, queued)
    duration = func.coalesce(SessionVideo.duration_seconds, 0)
    weight = case((duration > 1, duration), else_=1)
    progress = func.coalesce(job.progress, 0)
    done_weight = case((running, weight * progress), (queued, 0), else_=weight)
    if db.get_bind().dialect.name == "sqlite":
        elapsed = (func.julianday(now) - func.julianday(job.started_at)) * 86400
        elapsed_at_claim_end = (func.julianday(job.claim_until) - func.julianday(job.started_at)) * 86400
    else:
        elapsed = extract("epoch", now - job.started_at)
        elapsed_at_claim_end = extract("epoch", job.claim_until - job.started_at)
    observed = and_(running, progress >= MIN_PROGRESS_FOR_EXTRAPOLATION, job.started_at.is_not(None))
    live_left = (elapsed_at_claim_end - LEASE.total_seconds()) / func.nullif(progress, 0) - elapsed
    rated = and_(running, ~observed)
    uncertain = or_(
        and_(running, job.claim_until < now + LEASE - ETA_FRESHNESS),
        and_(observed, live_left <= 0),
    )
    total, active_count, waiting, full, done, reporting, queued_footage, running_footage, spent, projected, unknown = (
        _session_jobs(
            db, session_id, user,
            func.count(job.session_video_id),
            func.sum(case((active, 1), else_=0)),
            func.sum(case((queued, 1), else_=0)),
            func.sum(weight),
            func.sum(done_weight),
            func.sum(case((and_(running, job.progress.is_not(None)), 1), else_=0)),
            func.sum(case((queued, duration), else_=0)),
            func.sum(case((rated, duration), else_=0)),
            func.sum(case((rated, func.coalesce(elapsed, 0)), else_=0)),
            func.sum(case((observed, live_left), else_=0)),
            func.sum(case((uncertain, 1), else_=0)),
        ).one()
    )
    if not active_count:
        return None
    scanning = active_count - waiting
    eta = None
    if scanning and not unknown:
        rate = seconds_per_footage_second(db) if running_footage or queued_footage else 0
        remaining_running = running_footage * rate - float(spent)
        if remaining_running >= 0:
            eta = remaining_running + float(projected) + queued_footage * rate
    return {
        "done": total - active_count,
        "total": total,
        "progress": done / full if done or reporting or not scanning else None,
        "queued": waiting,
        "running": scanning,
        "etaSeconds": max(5, round(eta)) if eta is not None and eta > 0 else None,
    }


def _session_has_active_work(db: Session, session_id: int, owner: AppUser, now: datetime) -> bool:
    """True when any video in scope is still ingesting or any detection job is still queued/running."""
    base = _scoped_video_filters(session_id, owner)
    ingesting = (
        db.query(SessionVideo.id)
        .filter(*base, SessionVideo.status.notin_(("ready", "failed")))
        .limit(1)
        .first()
    )
    if ingesting is not None:
        return True
    # A phone upload still being probed has no session yet; it may belong to
    # this one. Hold the alert while the same owner has one in flight.
    probing = (
        db.query(SessionVideo.id)
        .filter(
            SessionVideo.owner_user_id == owner.id,
            SessionVideo.session_id.is_(None),
            SessionVideo.deleted_at.is_(None),
            SessionVideo.status.notin_(("ready", "failed")),
            SessionVideo.created_at >= now - PROBING_HOLD,
        )
        .limit(1)
        .first()
    )
    if probing is not None:
        return True
    if _auto_start_enabled():
        # A ready video whose auto-enqueue failed transiently still owes the
        # session a scan: hold the triage-ready alert until the bounded retry
        # pass queues it (or a terminal outcome releases the marker).
        pending_retry = (
            db.query(SessionVideo.id)
            .filter(*base, SessionVideo.status == "ready", SessionVideo.detection_retry_at.is_not(None))
            .limit(1)
            .first()
        )
        if pending_retry is not None:
            return True
    active_job = (
        db.query(SessionDetectionJob.session_video_id)
        .join(SessionVideo, SessionVideo.id == SessionDetectionJob.session_video_id)
        .filter(
            *base,
            SessionVideo.status == "ready",
            SessionVideo.etag == SessionDetectionJob.source_etag,
            or_(
                SessionDetectionJob.status == "queued",
                and_(
                    SessionDetectionJob.status == "running",
                    or_(
                        SessionDetectionJob.claim_until > now,
                        SessionDetectionJob.attempts < MAX_ATTEMPTS,
                    ),
                ),
            ),
        )
        .limit(1)
        .first()
    )
    return active_job is not None


def _session_settlement_stats(db: Session, session_id: int, owner: AppUser) -> dict:
    """Compute actionable triage count and job outcomes for `owner`'s authorized scope."""
    base = _scoped_video_filters(session_id, owner)
    latest_queued_at = (
        db.query(func.max(SessionDetectionJob.queued_at))
        .join(SessionVideo, SessionVideo.id == SessionDetectionJob.session_video_id)
        .filter(
            *base,
            SessionVideo.status == "ready",
            SessionVideo.etag == SessionDetectionJob.source_etag,
        )
        .scalar()
    )
    job_rows = (
        db.query(SessionDetectionJob.status, func.count(SessionDetectionJob.session_video_id), func.coalesce(func.sum(SessionDetectionJob.proposal_count), 0))
        .join(SessionVideo, SessionVideo.id == SessionDetectionJob.session_video_id)
        .filter(
            *base,
            SessionVideo.status == "ready",
            SessionVideo.etag == SessionDetectionJob.source_etag,
        )
        .group_by(SessionDetectionJob.status)
        .all()
    )
    completed_count = 0
    failed_count = 0
    total_proposals = 0
    for status, count, proposals in job_rows:
        if status == "complete":
            completed_count += int(count or 0)
            total_proposals += int(proposals or 0)
        elif status in ("failed", "unsupported"):
            failed_count += int(count or 0)

    pending_count = (
        db.query(SessionClipCandidate.id)
        .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
        .filter(
            *base,
            SessionVideo.status == "ready",
            SessionClipCandidate.assignment_parent_id.is_(None),
            triage._pending_assignment_clause(),
        )
        .count()
    )
    return {
        "latest_queued_at": latest_queued_at,
        "pending_count": int(pending_count),
        "completed_count": completed_count,
        "failed_count": failed_count,
        "total_proposals": total_proposals,
    }


def _clear_settlement_checks(db: Session, session_id: int, owner_id: int) -> None:
    video_ids = db.query(SessionVideo.id).filter(
        SessionVideo.session_id == session_id, SessionVideo.owner_user_id == owner_id,
    )
    db.query(SessionDetectionJob).filter(
        SessionDetectionJob.session_video_id.in_(video_ids),
        SessionDetectionJob.next_settlement_at.is_not(None),
    ).update({SessionDetectionJob.next_settlement_at: None}, synchronize_session=False)


def notify_detection_started(
    db: Session, session_id: int, owner_id: int, recorded_date, video_id: int, lease_token: str,
) -> Notification | None:
    """Alert once per group of overlapping scans, after the worker claims its first recording."""
    try:
        training = lock_training_session(db, session_id)
        owner = db.query(AppUser).filter(AppUser.id == owner_id, AppUser.is_active.is_(True)).first()
        if training is None or owner is None:
            db.rollback()
            return None
        job = SessionDetectionJob
        running, queued = _active_job_states(datetime.utcnow())
        jobs = _session_jobs(db, session_id, owner, job.session_video_id).filter(SessionVideo.owner_user_id == owner_id)
        claimed = jobs.filter(job.session_video_id == video_id, job.claim_token == lease_token, running).first()
        if claimed is None:
            db.rollback()
            return None
        # A finished sibling remains in the group until settlement clears its marker.
        first_queued_at = (
            jobs.with_entities(func.min(job.queued_at))
            .filter(or_(running, queued, job.next_settlement_at.is_not(None)))
            .scalar()
        )
        if first_queued_at is None:
            db.rollback()
            return None
        already_started = db.query(Notification.id).filter(
            Notification.user_id == owner_id,
            Notification.session_id == session_id,
            Notification.type == "session_detection",
            Notification.title == notification_service.DETECTION_STARTED_TITLE,
            Notification.created_at >= first_queued_at,
        ).first()
        if already_started:
            db.rollback()
            return None
        progress = training_progress(db, session_id, owner)
        seconds = progress["etaSeconds"] if progress else None
        title, body = notification_service.encode_detection_notification(
            outcome="started",
            count=0,
            session_date=recorded_date or training.date,
            eta_minutes=max(1, math.ceil(seconds / 60)) if seconds else None,
        )
        row = notification_service.create(
            db, user_id=owner_id, type="session_detection", title=title, body=body,
            defer_push=True, session_id=session_id,
        )
        if row is None:
            db.rollback()
        return row
    except (SQLAlchemyError, HTTPException) as exc:
        logger.warning("session detection start notification failed for session %s (%s)", session_id, type(exc).__name__)
        db.rollback()
        return None


def notify_session_ready_if_settled(
    db: Session,
    *,
    session_id: int | None,
    owner_user_id: int | None,
    recorded_date,
) -> list:
    """Notify the session owner once when all detection jobs for their session scope settle."""
    if session_id is None or owner_user_id is None:
        return []
    try:
        training = lock_training_session(db, session_id)
        if training is None:
            db.rollback()
            return []
        owner = (
            db.query(AppUser)
            .filter(AppUser.id == owner_user_id, AppUser.is_active.is_(True))
            .first()
        )
        if owner is None:
            _clear_settlement_checks(db, session_id, owner_user_id)
            db.commit()
            return []
        now = datetime.utcnow()
        if _session_has_active_work(db, session_id, owner, now):
            db.rollback()
            return []
        stats = _session_settlement_stats(db, session_id, owner)
        _clear_settlement_checks(db, session_id, owner.id)
        latest_queued_at = stats["latest_queued_at"]
        if latest_queued_at is not None:
            already_notified = (
                db.query(Notification.id)
                .filter(
                    Notification.user_id == owner.id,
                    Notification.type == "session_detection",
                    Notification.title != notification_service.DETECTION_STARTED_TITLE,
                    Notification.session_id == session_id,
                    Notification.created_at >= latest_queued_at,
                )
                .limit(1)
                .first()
            )
            if already_notified is not None:
                db.commit()
                return []

        pending_count = stats["pending_count"]
        completed_count = stats["completed_count"]
        failed_count = stats["failed_count"]
        total_proposals = stats["total_proposals"]

        if pending_count > 0:
            outcome = "ready"
        elif completed_count > 0 and total_proposals > 0:
            # Detections succeeded and were already triaged/skipped; never falsely report 0 detected.
            db.commit()
            return []
        elif completed_count == 0 and failed_count > 0:
            outcome = "failed"
        elif completed_count > 0:
            outcome = "empty"
        else:
            db.commit()
            return []

        day = recorded_date or training.date
        title, body = notification_service.encode_detection_notification(
            outcome=outcome,
            count=pending_count,
            session_date=day,
        )
        row = notification_service.create(
            db,
            user_id=owner.id,
            type="session_detection",
            title=title,
            body=body,
            defer_push=True,
            session_id=session_id,
        )
        if row is None:
            db.commit()  # The owner muted detection; settle without leaving retry markers.
        return [row] if row is not None else []
    except (SQLAlchemyError, HTTPException) as exc:
        logger.warning(
            "session detection notification failed for session %s (%s)",
            session_id,
            type(exc).__name__,
        )
        try:
            db.rollback()
        except SQLAlchemyError:
            pass
        return []


def complete(
    db: Session,
    video_id: int,
    agent_id: str,
    token: str,
    camera: str,
    events: list[tuple[float, float]],
    *,
    notifications: list | None = None,
) -> dict:
    # Same lock order as queue(), and the video lock serializes legacy submissions.
    video = _video(db, video_id, lock=True)
    job = _claimed(db, video_id, agent_id, token, finished=True)
    if video.etag != job.source_etag:
        raise HTTPException(409, "Session original was replaced")
    session_id = video.session_id
    owner_user_id = video.owner_user_id
    recorded_date = video.recorded_date
    just_completed = False
    if job.status != "complete":
        run = _write_run(db, video, job, camera, events)
        job.run_id = run.id
        job.status = "complete"
        job.proposal_count = run.submitted_count
        job.claim_until = None
        job.finished_at = datetime.utcnow()
        if session_id is not None and owner_user_id is not None:
            job.next_settlement_at = job.finished_at
        job.progress = 1.0
        just_completed = True
        db.commit()
    result = public_status(job)
    if just_completed or job.next_settlement_at is not None:
        rows = notify_session_ready_if_settled(
            db,
            session_id=session_id,
            owner_user_id=owner_user_id,
            recorded_date=recorded_date,
        )
        if notifications is not None:
            notifications.extend(rows)
    return result
