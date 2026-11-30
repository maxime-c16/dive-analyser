"""Lease whole-session scans and publish their entry proposals atomically."""

from bisect import bisect_left
from datetime import datetime, timedelta
import math
import re
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.models.session_clip_triage import SessionClipCandidate, SessionClipRun, SessionClipRunMatch, SessionDetectionJob
from app.models.session_video import SessionVideo
from app.services import session_clip_triage as triage, session_videos

DETECTOR_VERSION = "crossing-v1"
LEASE = timedelta(minutes=5)
MAX_ATTEMPTS = 3
MAX_EVENTS = 10_000
EVENT_MATCH_S = 0.6


def eligible(video: SessionVideo) -> bool:
    return bool(
        video.size_bytes and video.size_bytes > 0
        and video.duration_seconds and math.isfinite(video.duration_seconds)
        and video.duration_seconds >= triage.MIN_CLIP_SPAN_S
        and re.fullmatch(r"[a-zA-Z0-9-]{1,80}", video.etag or "")
    )


def public_status(job: SessionDetectionJob | None) -> dict:
    if job is None:
        return {"status": "idle", "count": None}
    status = job.status
    if status == "running" and job.claim_until <= datetime.utcnow():
        status = "failed" if job.attempts >= MAX_ATTEMPTS else "queued"
    return {"status": status, "count": job.proposal_count}


def queue(db: Session, video_id: int, user) -> dict:
    video = _video(db, video_id, lock=True)
    if not triage.can_manage_video(user, video):
        raise HTTPException(404, "Session video not found")
    if not eligible(video):
        raise HTTPException(409, "Original identity unavailable")
    job = db.get(SessionDetectionJob, video_id, with_for_update=True)
    if job is None:
        job = SessionDetectionJob(session_video_id=video.id)
        db.add(job)
    elif job.source_etag == video.etag and public_status(job)["status"] != "failed":
        return public_status(job)
    job.requested_by = user.id
    job.source_etag = video.etag
    job.status, job.attempts = "queued", 0
    job.queued_at = datetime.utcnow()
    job.claim_until = job.claim_token = job.agent_id = job.run_id = job.proposal_count = None
    status = public_status(job)
    db.commit()
    return status


def _video(db: Session, video_id: int, *, lock: bool = False) -> SessionVideo:
    query = db.query(SessionVideo).filter(
        SessionVideo.id == video_id,
        SessionVideo.status == "ready",
        SessionVideo.deleted_at.is_(None),
    )
    video = (query.with_for_update() if lock else query).first()
    if video is None:
        raise HTTPException(404, "Session video not found")
    return video


def video_status(db: Session, video_id: int, user) -> dict:
    video = _video(db, video_id)
    if not triage.can_manage_video(user, video):
        raise HTTPException(404, "Session video not found")
    job = db.get(SessionDetectionJob, video_id)
    return public_status(job if job and job.source_etag == video.etag else None)


def lease(db: Session, agent_id: str) -> dict | None:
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
    result = {
        "video_id": video.id, "lease_token": job.claim_token, "etag": job.source_etag,
        "size_bytes": video.size_bytes, "source_url": url,
    }
    db.commit()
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


def heartbeat(db: Session, video_id: int, agent_id: str, token: str) -> None:
    job = _claimed(db, video_id, agent_id, token)
    job.claim_until = datetime.utcnow() + LEASE
    db.commit()


def fail(db: Session, video_id: int, agent_id: str, token: str, *, unsupported: bool) -> None:
    job = _claimed(db, video_id, agent_id, token)
    job.status = "unsupported" if unsupported else "failed"
    job.claim_until = None
    job.claim_token = None
    db.commit()


def _write_run(db: Session, video: SessionVideo, job: SessionDetectionJob, camera: str, events: list[tuple[float, float]]) -> SessionClipRun:
    duration = video.duration_seconds
    point_events = [(round(time, 3), score) for time, score in events if 0 <= time < duration]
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
    historical = sorted((t, row.id) for row in prior if (t := triage._detection_time_s(row)) is not None)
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
        i = bisect_left(historical, (time, 0))
        closest = min(
            ((abs(historical[k][0] - time), k) for k in (i - 1, i) if 0 <= k < len(historical)),
            default=None,
        )
        if closest and closest[0] <= EVENT_MATCH_S:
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
    db.add_all(matches + [
        SessionClipRunMatch(
            run_id=run.id, candidate_id=row.id, raw_start_s=row.start_s, raw_end_s=row.end_s,
            was_new=True, overlap_iou=1.0,
        )
        for row in new_rows
    ])
    run.created_count, run.deduped_count = len(new_rows), len(matches)
    return run


def complete(db: Session, video_id: int, agent_id: str, token: str, camera: str, events: list[tuple[float, float]]) -> dict:
    # Same lock order as queue(), and the video lock serializes legacy submissions.
    video = _video(db, video_id, lock=True)
    job = _claimed(db, video_id, agent_id, token, finished=True)
    if video.etag != job.source_etag:
        raise HTTPException(409, "Session original was replaced")
    if job.status != "complete":
        run = _write_run(db, video, job, camera, events)
        job.run_id = run.id
        job.status = "complete"
        job.proposal_count = run.submitted_count
        job.claim_until = None
        db.commit()
    return public_status(job)
