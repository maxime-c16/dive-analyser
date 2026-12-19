"""Diver appearance vectors for triage candidates.

The Mac worker computes one vector per candidate from the source recording.
The backend sorts the sure clips of a session when a vector arrives; the
review page reads how alike the clips are and does the same after each answer. The rule and its measured precision are described in
docs/science/SESSION_DETECTION_AND_DIVERID_REPLAY.md.
"""

from __future__ import annotations

import base64
import logging
import secrets
import threading
import time
from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Optional

import numpy as np
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError
from sqlalchemy.orm import Session, aliased
from sqlalchemy.orm.attributes import flag_modified

from app.config import get_settings
from app.models.session_clip_triage import SessionClipCandidate, SessionClipIdentity
from app.models.session_video import SessionVideo
from app.models.user_auth import AppUser
from app.services import session_clip_triage as triage

logger = logging.getLogger(__name__)

MODEL = "clip-reid-b16-v1"
# A clip is assigned without a tap when its NEAREST closest named clips of one
# diver average at least SCORE, lead the next diver by MARGIN, and that diver
# has at least LEAST named clips. Both rules were chosen on development dates
# at 99% precision, on vectors computed by the worker's own code.
RULE = {"score": 0.4, "margin": 0.5, "nearest": 3, "least": 2}
# With enough reviewer answers from other sessions, likeness is measured in a
# space fitted to them, and a looser margin reaches the same precision.
LEARNED_RULE = {"score": 0.4, "margin": 0.3, "nearest": 3, "least": 2}
LEARN_MIN_CLIPS = 150
LEARN_MAX_CLIPS = 6000
LEARN_DIMENSIONS = 64
LEARN_SHRINK = 0.3
LEARN_TTL_S = 900.0
MIN_CROPS = 3
MAX_JOBS_PER_POLL = 4
JOB_SCAN_ROWS = 200
LEASE = timedelta(minutes=10)
MAX_ATTEMPTS = 3
RETRY_AFTER = timedelta(days=1)
SOURCE_URL_TTL_S = 900
MAX_SESSION_CLIPS = 800
MAX_DIMENSIONS = 4096
# What MODEL produces. Anything else is another export and never mixes with it.
DIMENSIONS = 1280


class IdentityJobsInput(BaseModel):
    agent_id: str = Field(..., min_length=1, max_length=100)
    limit: int = Field(default=1, ge=1, le=MAX_JOBS_PER_POLL)
    model: str = Field(..., min_length=1, max_length=40)
    # Digest of the worker's model files: every worker must hold the same export.
    assets: str = Field(default="", max_length=64, pattern=r"^[0-9a-f]*$")


class IdentityResult(BaseModel):
    model_config = ConfigDict(extra="ignore")

    agent_id: str = Field(..., min_length=1, max_length=100)
    lease: str = Field(..., min_length=1, max_length=32)
    model: str = Field(..., min_length=1, max_length=40)
    source_etag: str = Field(..., min_length=1, max_length=80)
    detection_s: float = Field(..., ge=0, allow_inf_nan=False)
    crops: int = Field(..., ge=0, le=64)
    doubt: bool = False
    ambiguous: bool = False
    subject_conf: Optional[float] = Field(default=None, allow_inf_nan=False)
    vector: Optional[str] = Field(default=None, max_length=MAX_DIMENSIONS * 6)


def _missing_table(exc: Exception) -> bool:
    return "session_clip_identities" in str(exc)


def enabled() -> bool:
    """DIVER_IDENTITY_ENABLED=false stops jobs, likeness and automatic assignments."""
    return get_settings().diver_identity_enabled


def _poll_marker():
    """Touched when a worker holding the model files asks for work. Shared by both web processes."""
    from app.services import clip_previews

    return clip_previews._root() / ".diver-identity-poll"


def _note_poll() -> None:
    marker = _poll_marker()
    try:
        if not marker.exists() or time.time() - marker.stat().st_mtime > 60:
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.touch()
    except OSError:
        pass  # the alert then simply does not wait


def _worker_polling() -> bool:
    try:
        return time.time() - _poll_marker().stat().st_mtime <= WORKER_SEEN_S
    except OSError:
        return False


def _same_assets(assets: str) -> bool:
    """The first worker's model files are the ones every worker must hold, per MODEL.

    The digest is registered once, atomically, in a file both web processes
    share; work is given only when the registered one can be read back and matches.
    """
    from app.services import clip_previews

    marker = clip_previews._root() / f".diver-identity-assets-{MODEL}"
    if not assets:
        return False
    try:
        marker.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(marker, "x") as handle:
                handle.write(assets)
        except FileExistsError:
            pass
        known = marker.read_text().strip()
    except OSError:
        return False
    if known != assets:
        logger.warning("Diver identity worker holds other model files than the first one; it gets no work")
    return known == assets


def _claimable(row: SessionClipIdentity, model: str, etag: str, now: datetime) -> bool:
    if row.model != model or row.source_etag != etag:
        return True
    if row.done or (row.claimed_until is not None and row.claimed_until >= now):
        return False
    # Out of attempts: an outage is not a verdict, try again a day later.
    return row.attempts < MAX_ATTEMPTS or row.updated_at < now - RETRY_AFTER


def next_jobs(db: Session, *, model: str, assets: str = "", limit: int = 1) -> list[dict[str, Any]]:
    """Lease candidates that have no current vector, newest recording first."""
    from app.services import session_videos as sv_service

    if model != MODEL or not enabled() or not _same_assets(assets):
        return []
    _note_poll()
    now = datetime.utcnow()
    stale = or_(
        SessionClipIdentity.candidate_id.is_(None),
        SessionClipIdentity.model != model,
        SessionClipIdentity.source_etag != SessionVideo.etag,
        and_(
            SessionClipIdentity.done.is_(False),
            or_(SessionClipIdentity.attempts < MAX_ATTEMPTS, SessionClipIdentity.updated_at < now - RETRY_AFTER),
            or_(SessionClipIdentity.claimed_until.is_(None), SessionClipIdentity.claimed_until < now),
        ),
    )
    try:
        rows = (
            db.query(SessionClipCandidate, SessionVideo, SessionClipIdentity)
            .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
            .outerjoin(SessionClipIdentity, SessionClipIdentity.candidate_id == SessionClipCandidate.id)
            .filter(
                SessionClipCandidate.assignment_parent_id.is_(None),
                # A skipped clip left the queue: it is neither sorted nor a reference.
                or_(
                    SessionClipCandidate.triage_status == "kept",
                    and_(SessionClipCandidate.triage_status == "pending", SessionClipCandidate.skipped_at.is_(None)),
                ),
                SessionVideo.status == "ready",
                SessionVideo.deleted_at.is_(None),
                SessionVideo.etag.is_not(None),
                stale,
            )
            .order_by(
                SessionVideo.recorded_at.is_(None).asc(),
                SessionVideo.recorded_at.desc(),
                SessionClipCandidate.session_video_id.desc(),
                SessionClipCandidate.start_s.asc(),
                SessionClipCandidate.id.asc(),
            )
            .limit(JOB_SCAN_ROWS)
            .all()
        )
    except (OperationalError, ProgrammingError) as exc:
        db.rollback()
        if _missing_table(exc):
            return []  # before add_session_clip_identities.sql is applied
        raise
    jobs: list[dict[str, Any]] = []
    for cand, video, row in rows:
        if len(jobs) >= limit:
            break
        hit = triage._detection_time_s(cand)
        if row is not None:
            # Another web process may have leased it since the scan.
            row = (
                db.query(SessionClipIdentity).filter_by(candidate_id=cand.id)
                .populate_existing().with_for_update().first()
            )
            if row is not None and not _claimable(row, model, video.etag, now):
                db.rollback()
                continue
        fresh = row is None or row.model != model or row.source_etag != video.etag
        if row is None:
            row = SessionClipIdentity(candidate_id=cand.id)
            db.add(row)
        if fresh or (row.attempts or 0) >= MAX_ATTEMPTS:
            row.attempts, row.done, row.vector, row.crops = 0, False, None, 0
        row.model, row.source_etag = model, video.etag
        row.detection_s = hit if hit is not None else 0.0
        if hit is None:
            row.done, row.lease, row.claimed_until = True, None, None  # nothing to look at
        else:
            row.lease, row.claimed_until = secrets.token_hex(16), now + LEASE
            row.attempts = (row.attempts or 0) + 1
        try:
            db.commit()
        except IntegrityError:
            db.rollback()  # the other web worker leased it first
            continue
        if hit is None:
            continue
        try:
            url = sv_service.presign_get(video.bucket, video.object_key, SOURCE_URL_TTL_S, if_match=video.etag)
        except sv_service.SessionsStorageUnavailable:
            row.claimed_until, row.attempts = None, max(0, row.attempts - 1)
            db.commit()
            break
        jobs.append({
            "candidate_id": cand.id,
            "video_id": video.id,
            "detection_s": hit,
            "duration_s": video.duration_seconds,
            "source_url": url,
            "source_etag": video.etag,
            "lease": row.lease,
        })
    return jobs


# How long the "ready to review" alert waits for vectors after the last scan.
REVIEW_HOLD = timedelta(minutes=45)
SORT_GRACE = timedelta(minutes=2)
PROGRESS_WINDOW = timedelta(minutes=10)
# Vectors of older recordings (the first-run backfill) teach the likeness but assign nothing on arrival.
SORT_ON_ARRIVAL = timedelta(days=14)
# A worker that asked for vector work this recently is taken to be computing them.
WORKER_SEEN_S = 600


def holds_review(db: Session, video_ids, now: datetime) -> bool:
    """True while pending clips of these recordings still wait for their vector."""
    from app.models.session_clip_triage import SessionDetectionJob

    if not enabled() or not _worker_polling():
        return False
    try:
        with db.begin_nested():
            finished = (
                db.query(func.max(SessionDetectionJob.finished_at))
                .filter(SessionDetectionJob.session_video_id.in_(video_ids))
                .scalar()
            )
            if finished is None or finished < now - REVIEW_HOLD:
                return False
            # A worker busy elsewhere is not worth waiting for: these recordings must be moving.
            moving = finished >= now - PROGRESS_WINDOW or db.query(SessionClipIdentity.candidate_id).join(
                SessionClipCandidate, SessionClipCandidate.id == SessionClipIdentity.candidate_id,
            ).filter(
                SessionClipCandidate.session_video_id.in_(video_ids),
                SessionClipIdentity.updated_at >= now - PROGRESS_WINDOW,
            ).first() is not None
            if not moving:
                return False
            # A vector just stored, of a named clip too, is about to sort the open ones.
            sorting = db.query(SessionClipIdentity.candidate_id).join(
                SessionClipCandidate, SessionClipCandidate.id == SessionClipIdentity.candidate_id,
            ).filter(
                SessionClipCandidate.session_video_id.in_(video_ids),
                SessionClipIdentity.done.is_(True), SessionClipIdentity.claimed_until > now,
            ).first() is not None
            if sorting:
                return True
            open_clip = and_(SessionClipCandidate.triage_status == "pending", SessionClipCandidate.skipped_at.is_(None))
            if db.query(SessionClipCandidate.id).filter(
                SessionClipCandidate.session_video_id.in_(video_ids),
                SessionClipCandidate.assignment_parent_id.is_(None), open_clip,
            ).first() is None:
                return False
            waiting = (
                db.query(SessionClipCandidate.id)
                .outerjoin(SessionClipIdentity, SessionClipIdentity.candidate_id == SessionClipCandidate.id)
                .filter(
                    SessionClipCandidate.session_video_id.in_(video_ids),
                    SessionClipCandidate.assignment_parent_id.is_(None),
                    # An open clip, or a named one whose vector would let the open ones be sorted.
                    or_(open_clip, and_(SessionClipCandidate.triage_status == "kept",
                                        SessionClipCandidate.diver_id.is_not(None))),
                    or_(
                        SessionClipIdentity.candidate_id.is_(None),
                        # Another model's vector: the worker computes it again.
                        SessionClipIdentity.model != MODEL,
                        # Being computed, or stored and about to be sorted.
                        SessionClipIdentity.claimed_until > now,
                        and_(SessionClipIdentity.done.is_(False), SessionClipIdentity.attempts < MAX_ATTEMPTS),
                    ),
                )
                .limit(1)
                .first()
            )
            return waiting is not None
    except (OperationalError, ProgrammingError) as exc:
        if _missing_table(exc):
            return False
        raise


# Seconds per clip until the worker's own pace can be read from recent results.
DEFAULT_CLIP_S = 45.0
PACE_WINDOW = timedelta(minutes=15)


def progress(db: Session, videos, now: Optional[datetime] = None) -> Optional[dict[str, Any]]:
    """Over these recordings (ids, or a select of ids): clips done, clips in all, seconds until the last one.

    None when nothing is left or no worker is polling. The worker takes the newest recording
    first, so clips of newer recordings count as ahead. A clip out of attempts is not done: it
    is counted as ``later`` and left out of the wait until it is due again, a day on.
    """
    if not enabled() or not _worker_polling():
        return None
    now = now or datetime.utcnow()
    current = and_(SessionClipIdentity.candidate_id.is_not(None), SessionClipIdentity.model == MODEL,
                   SessionClipIdentity.source_etag == SessionVideo.etag)
    settled = and_(current, SessionClipIdentity.done.is_(True))
    # Out of attempts and no longer leased: the last attempt may still be running.
    deferred = and_(current, SessionClipIdentity.done.is_(False), SessionClipIdentity.attempts >= MAX_ATTEMPTS,
                    SessionClipIdentity.updated_at >= now - RETRY_AFTER,
                    or_(SessionClipIdentity.claimed_until.is_(None), SessionClipIdentity.claimed_until < now))

    def clips(*columns):
        return (
            db.query(*columns).select_from(SessionVideo)
            .join(SessionClipCandidate, SessionClipCandidate.session_video_id == SessionVideo.id)
            .outerjoin(SessionClipIdentity, SessionClipIdentity.candidate_id == SessionClipCandidate.id)
            .filter(
                SessionClipCandidate.assignment_parent_id.is_(None),
                or_(
                    SessionClipCandidate.triage_status == "kept",
                    and_(SessionClipCandidate.triage_status == "pending", SessionClipCandidate.skipped_at.is_(None)),
                ),
                SessionVideo.status == "ready", SessionVideo.deleted_at.is_(None), SessionVideo.etag.is_not(None),
            )
        )

    done = func.sum(case((settled, 1), else_=0))
    later = func.sum(case((deferred, 1), else_=0))
    due = func.count(SessionClipCandidate.id) - done - later
    # One statement: these recordings and every other one with work due, in the worker's order,
    # each with the clips due up to and including its own.
    queue = (
        clips(SessionVideo.id.label("video_id"), SessionVideo.recorded_at.label("recorded_at"),
              func.count(SessionClipCandidate.id).label("total"), done.label("done"), later.label("later"),
              due.label("due"))
        .group_by(SessionVideo.id, SessionVideo.recorded_at)
        .having(or_(due > 0, SessionVideo.id.in_(videos)))
        .subquery()
    )
    through = func.sum(queue.c.due).over(
        order_by=(queue.c.recorded_at.is_(None), queue.c.recorded_at.desc(), queue.c.video_id.desc()))
    ranked = select(queue.c.video_id, queue.c.total, queue.c.done, queue.c.later, queue.c.due,
                    through.label("through")).subquery()
    try:
        with db.begin_nested():
            total, found, waiting, ahead = db.query(
                func.sum(ranked.c.total), func.sum(ranked.c.done), func.sum(ranked.c.later),
                func.max(case((ranked.c.due > 0, ranked.c.through))),
            ).filter(ranked.c.video_id.in_(videos)).one()
            if ahead is None and not waiting:
                return None
            # Results the worker reported; a clip with nothing to look at was settled without it.
            stamps = [stamp for (stamp,) in db.query(SessionClipIdentity.updated_at).filter(
                SessionClipIdentity.done.is_(True), SessionClipIdentity.attempts > 0,
                SessionClipIdentity.updated_at >= now - PACE_WINDOW,
            ).order_by(SessionClipIdentity.updated_at.desc()).limit(20)]
    except (OperationalError, ProgrammingError) as exc:
        if _missing_table(exc):
            return None
        raise
    pace = DEFAULT_CLIP_S
    if len(stamps) >= 3:
        pace = min(300.0, max(5.0, (stamps[0] - stamps[-1]).total_seconds() / (len(stamps) - 1)))
    return {"done": int(found), "total": int(total), "later": int(waiting),
            "eta_seconds": None if ahead is None else int(round(int(ahead) * pace))}


def review_counts(db: Session, video_ids) -> tuple[Optional[int], int]:
    """Clips still to assign, and clips assigned automatically and not yet looked at.

    One statement, so a clip sorted at that moment is counted on one side only.
    The first is None when the table is missing: the caller keeps its own count.
    """
    is_open = and_(SessionVideo.status == "ready", SessionClipCandidate.assignment_parent_id.is_(None),
                   triage._pending_assignment_clause())
    is_sorted = and_(SessionClipCandidate.triage_status == "kept", SessionClipIdentity.auto_diver_id.is_not(None),
                     SessionClipIdentity.auto_outcome.is_(None))
    try:
        with db.begin_nested():
            open_n, sorted_n = (
                db.query(func.sum(case((is_open, 1), else_=0)), func.sum(case((is_sorted, 1), else_=0)))
                .select_from(SessionClipCandidate)
                .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
                .outerjoin(SessionClipIdentity, SessionClipIdentity.candidate_id == SessionClipCandidate.id)
                .filter(SessionClipCandidate.session_video_id.in_(video_ids))
                .one()
            )
            return int(open_n or 0), int(sorted_n or 0)
    except (OperationalError, ProgrammingError) as exc:
        if _missing_table(exc):
            return None, 0
        raise


def _decode(text: str) -> bytes:
    try:
        raw = base64.b64decode(text, validate=True)
    except ValueError:
        raise HTTPException(422, "Invalid vector") from None
    if not raw or len(raw) % 4 or len(raw) // 4 > MAX_DIMENSIONS:
        raise HTTPException(422, "Invalid vector")
    vector = np.frombuffer(raw, dtype="<f4").astype(np.float32)
    norm = float(np.linalg.norm(vector))
    if not np.isfinite(vector).all() or norm < 1e-6:
        raise HTTPException(422, "Invalid vector")
    return (vector / norm).astype("<f4").tobytes()


def store(db: Session, candidate_id: int, result: IdentityResult) -> None:
    """Keep one worker result. LookupError when the lease or the clip moved on."""
    row = db.query(SessionClipIdentity).filter_by(candidate_id=candidate_id).with_for_update().first()
    if not enabled() or row is None or row.done or row.lease != result.lease or row.model != result.model:
        raise LookupError(candidate_id)
    found = (
        db.query(SessionClipCandidate, SessionVideo.etag)
        .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
        # A recording deleted while the worker computed keeps no new vector.
        .filter(SessionClipCandidate.id == candidate_id, SessionVideo.deleted_at.is_(None))
        .first()
    )
    hit = triage._detection_time_s(found[0]) if found else None
    if found is None or found[1] != result.source_etag or hit is None or abs(hit - result.detection_s) > 0.01:
        raise LookupError(candidate_id)
    usable = result.vector is not None and result.crops >= MIN_CROPS
    row.vector = _decode(result.vector) if usable else None
    if row.vector is not None and len(row.vector) != DIMENSIONS * 4:
        raise HTTPException(422, "Invalid vector")
    row.crops, row.doubt, row.ambiguous = result.crops, result.doubt, result.ambiguous
    row.subject_conf = result.subject_conf
    sorting = usable and not result.doubt and enabled()
    # The "ready" alert waits on a live lease: keep it until this clip had its chance to be sorted.
    row.done, row.lease = True, None
    row.claimed_until = datetime.utcnow() + SORT_GRACE if sorting else None
    video_id = found[0].session_video_id
    db.commit()
    if not sorting:
        return
    try:
        sort_video(db, video_id)
    except Exception:
        # The vector is kept either way; the clip simply waits for a reviewer.
        db.rollback()
        logger.warning("Automatic diver sorting failed", exc_info=True)
    db.query(SessionClipIdentity).filter_by(candidate_id=candidate_id).update(
        {SessionClipIdentity.claimed_until: None}, synchronize_session=False)
    db.commit()


def may_auto_assign(db: Session, cand: SessionClipCandidate, video: SessionVideo, updates: dict[str, Any]) -> bool:
    """Whether an automatic assignment may still land on this clip. Called under its lock.

    Only an untouched clip takes one: a reviewer's name, skip, rejection or Undo
    that arrived first always wins over a late automatic write.
    """
    if set(updates) - {"triage_status", "diver_id", "sync_partner_id", "confirm_publish", "auto_assigned"}:
        raise HTTPException(422, "An automatic assignment only names a diver")
    if updates.get("triage_status") != "kept" or updates.get("diver_id") is None \
            or updates.get("sync_partner_id") is not None or updates.get("confirm_publish"):
        raise HTTPException(422, "An automatic assignment only names a diver")
    if not enabled() or cand.triage_status != "pending" or cand.skipped_at is not None \
            or cand.diver_id is not None or cand.assignment_parent_id is not None:
        return False
    row = db.get(SessionClipIdentity, cand.id)
    if row is None or not row.done or row.vector is None or row.doubt or row.auto_outcome is not None:
        return False
    # The picture it was decided on must still be this clip of this recording.
    hit = triage._detection_time_s(cand)
    return row.model == MODEL and row.source_etag == video.etag and hit is not None and abs(hit - row.detection_s) <= 0.01


def record_auto(db: Session, cand: SessionClipCandidate, now: datetime) -> None:
    """Remember an automatic assignment, then what a reviewer made of it."""
    row = db.get(SessionClipIdentity, cand.id)
    if row is None:
        return
    # `updated_at` is the worker's last result: the retry delay and the pace are read from it.
    flag_modified(row, "updated_at")
    if triage.candidate_auto_assigned(cand):
        row.auto_diver_id, row.auto_at = cand.diver_id, now
        row.auto_outcome, row.auto_resolved_at = None, None
    elif row.auto_diver_id is not None and row.auto_outcome is None:
        if cand.triage_status == "rejected":
            outcome = "rejected"
        elif cand.triage_status != "kept":
            outcome = "undone"
        elif cand.diver_id == row.auto_diver_id and cand.sync_partner_id is None:
            outcome = "confirmed"
        else:
            outcome = "changed"
        row.auto_outcome, row.auto_resolved_at = outcome, now


def auto_stats(db: Session, user: AppUser, since: Optional[datetime] = None) -> dict[str, Any]:
    """How automatic assignments held up under review. Admins only."""
    if not user.is_admin:
        raise HTTPException(404, "Not found")
    query = db.query(SessionClipIdentity.auto_outcome, func.count()).filter(SessionClipIdentity.auto_diver_id.is_not(None))
    if since is not None:
        query = query.filter(SessionClipIdentity.auto_at >= since)
    try:
        with db.begin_nested():
            counts = {
                outcome or "unreviewed": count for outcome, count in query.group_by(SessionClipIdentity.auto_outcome)
            }
    except (OperationalError, ProgrammingError) as exc:
        if not _missing_table(exc):
            raise
        counts = {}
    out = {name: int(counts.get(name, 0)) for name in ("unreviewed", "confirmed", "changed", "rejected", "undone")}
    judged = out["confirmed"] + out["changed"]
    return {
        **out,
        "assigned": sum(out.values()),
        # Among clips a reviewer confirmed or renamed. A rejection says the clip is no dive, an undo nothing.
        "precision": round(out["confirmed"] / judged, 4) if judged else None,
    }


def _centred(vectors: np.ndarray) -> np.ndarray:
    # What the venue and the light share says nothing about who dives.
    vectors = vectors - vectors.mean(axis=0)
    return vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9)


def fit_metric(groups: list[tuple[np.ndarray, list[int]]]) -> Optional[np.ndarray]:
    """Projection that shrinks what varies between clips of one diver on one day.

    `groups` holds, per session, the vectors of its reviewer-named clips and their
    divers. Returns None when there are too few to learn from.
    """
    rows, labels = [], []
    for number, (vectors, divers) in enumerate(groups):
        if len(divers) < 3:
            continue
        rows.append(_centred(np.asarray(vectors, dtype=np.float32)))
        labels += [(number, diver) for diver in divers]
    if len(labels) < LEARN_MIN_CLIPS:
        return None
    x = np.concatenate(rows)
    x -= x.mean(axis=0)
    # Principal axes from the small scatter matrix: an SVD of every vector costs hundreds of MB.
    _, axes = np.linalg.eigh((x.T @ x).astype(np.float64))
    basis = axes[:, ::-1][:, :LEARN_DIMENSIONS].astype(np.float32)
    z = x @ basis
    index = defaultdict(list)
    for position, label in enumerate(labels):
        index[label].append(position)
    spread = [z[members] - z[members].mean(axis=0) for members in index.values() if len(members) > 1]
    if not spread:
        return None
    spread = np.concatenate(spread)
    within = spread.T @ spread / len(spread)
    size = len(within)
    within = (1 - LEARN_SHRINK) * within + LEARN_SHRINK * np.trace(within) / size * np.eye(size)
    values, vectors = np.linalg.eigh(within)
    return (basis @ (vectors / np.sqrt(np.maximum(values, 1e-12))) @ vectors.T).astype(np.float32)


# One projection for every session: (fresh until, projection, clips it was fitted on).
_metric: tuple[float, Optional[np.ndarray], int] = (0.0, None, 0)
_fitting = threading.Lock()
# Tests fit inline; the server never makes a request wait for a fit.
FIT_IN_BACKGROUND = True


def refit(db: Session) -> None:
    """Fit the projection on every clip a reviewer named or confirmed."""
    global _metric
    child = aliased(SessionClipCandidate)
    found = (
        db.query(SessionClipCandidate, SessionClipIdentity.vector, SessionVideo)
        .join(SessionClipIdentity, SessionClipIdentity.candidate_id == SessionClipCandidate.id)
        .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
        .filter(
            SessionClipCandidate.assignment_parent_id.is_(None),
            SessionClipCandidate.triage_status == "kept",
            SessionClipCandidate.diver_id.is_not(None),
            SessionClipCandidate.sync_partner_id.is_(None),
            ~select(child.id).where(child.assignment_parent_id == SessionClipCandidate.id).exists(),
            SessionClipIdentity.model == MODEL,
            SessionClipIdentity.done.is_(True),
            SessionClipIdentity.doubt.is_(False),
            SessionClipIdentity.vector.is_not(None),
            SessionClipIdentity.source_etag == SessionVideo.etag,
            SessionVideo.deleted_at.is_(None),
        )
        .order_by(SessionClipCandidate.id.desc())
        .limit(LEARN_MAX_CLIPS)
        .all()
    )
    sessions: dict[str, tuple[list[np.ndarray], list[int]]] = defaultdict(lambda: ([], []))
    width = None
    for cand, vector, video in found:
        # Only what a reviewer chose or confirmed teaches the metric.
        if triage.candidate_auto_assigned(cand):
            continue
        width = width or len(vector)
        if len(vector) != width:
            continue
        vectors, divers = sessions[triage._rotation_timeline(video)[0]]
        vectors.append(np.frombuffer(vector, dtype="<f4"))
        divers.append(cand.diver_id)
    count = sum(len(divers) for _, divers in sessions.values())
    metric = fit_metric([(np.stack(vectors), divers) for vectors, divers in sessions.values()])
    _metric = (time.monotonic() + LEARN_TTL_S, metric, count if metric is not None else 0)


def _refit_in_background() -> None:
    global _metric
    from app.database import SessionLocal

    try:
        with SessionLocal() as db:
            refit(db)
    except Exception:
        logger.warning("Diver likeness fit failed", exc_info=True)
        _metric = (time.monotonic() + 60, _metric[1], _metric[2])
    finally:
        _fitting.release()


def _learned_metric(db: Session) -> tuple[Optional[np.ndarray], int]:
    """The current projection. A stale one is served while a new one is fitted."""
    if _metric[0] <= time.monotonic() and _fitting.acquire(blocking=False):
        if FIT_IN_BACKGROUND:
            threading.Thread(target=_refit_in_background, name="diver-likeness-fit", daemon=True).start()
        else:
            try:
                refit(db)
            finally:
                _fitting.release()
    return _metric[1], _metric[2]


def _videos(db: Session, user: AppUser, key: str) -> list[SessionVideo]:
    kind, number = key[:1], key[1:]
    if kind not in ("s", "v") or not number.isdigit():
        raise HTTPException(422, "Invalid key")
    scope = SessionVideo.session_id == int(number) if kind == "s" else SessionVideo.id == int(number)
    found = db.query(SessionVideo).filter(*triage._manageable_video_filter(user), scope).all()
    return [video for video in found if triage._rotation_timeline(video)[0] == key]


def session_identity(db: Session, user: AppUser, key: str) -> dict[str, Any]:
    """How alike the clips on one rotation clock are, for the review page."""
    videos = {video.id: video for video in _videos(db, user, key)} if enabled() else {}
    visible = None if user.is_admin else set(triage.owned_diver_ids(db, user.id))
    found = _likeness(db, key, videos, visible)
    if found is None:
        return {"model": MODEL, "rule": RULE, "learned_from": 0, "clips": [], "similarity": ""}
    clips, steps, rule, learned_from, _ = found
    return {
        "model": MODEL,
        "rule": rule,
        # Reviewer-named clips the likeness was fitted on.
        "learned_from": learned_from,
        "clips": clips,
        # Row-major signed bytes, cosine times 127.
        "similarity": base64.b64encode(steps.tobytes()).decode("ascii"),
    }


def _likeness(db: Session, key: str, videos: dict[int, SessionVideo], visible: Optional[set[int]]):
    """Clips, their pairwise likeness, the rule to apply and who named each one."""
    empty = None
    if not videos:
        return empty
    try:
        rows = (
            db.query(SessionClipCandidate, SessionClipIdentity)
            .join(SessionClipIdentity, SessionClipIdentity.candidate_id == SessionClipCandidate.id)
            .filter(
                SessionClipCandidate.session_video_id.in_(videos),
                SessionClipCandidate.assignment_parent_id.is_(None),
                SessionClipCandidate.triage_status != "rejected",
                SessionClipIdentity.model == MODEL,
                SessionClipIdentity.done.is_(True),
                SessionClipIdentity.vector.is_not(None),
                func.length(SessionClipIdentity.vector) == DIMENSIONS * 4,
            )
            # A very long session keeps its latest clips: the ones still to assign.
            .order_by(SessionClipCandidate.id.desc())
            .limit(MAX_SESSION_CLIPS)
            .all()
        )[::-1]
    except (OperationalError, ProgrammingError) as exc:
        db.rollback()
        if _missing_table(exc):
            return empty
        raise
    rows = [(cand, row) for cand, row in rows
            if row.source_etag == videos[cand.session_video_id].etag and len(row.vector) == DIMENSIONS * 4]
    if len(rows) < 3:
        return empty
    ids = [cand.id for cand, _ in rows]
    split = {
        parent for (parent,) in db.query(SessionClipCandidate.assignment_parent_id)
        .filter(SessionClipCandidate.assignment_parent_id.in_(ids)).distinct()
    }
    clips = []
    hidden: dict[int, int] = {}
    for cand, row in rows:
        solo = cand.id not in split and cand.sync_partner_id is None
        named = cand.triage_status == "kept" and cand.diver_id is not None and solo
        if named and (visible is None or cand.diver_id in visible):
            state, diver = "named", cand.diver_id
        elif named:
            # A diver this reviewer cannot see still competes, under a number that says nothing.
            state, diver = "named", hidden.setdefault(cand.diver_id, -1 - len(hidden))
        elif (cand.triage_status == "pending" and cand.skipped_at is None and cand.diver_id is None
              and solo and row.auto_outcome is None):
            # A clip a reviewer took back from an automatic assignment stays theirs.
            state, diver = "pending", None
        else:
            state, diver = "other", None
        clips.append({
            "id": cand.id,
            "t": triage._rotation_timeline(videos[cand.session_video_id])[1] + cand.start_s,
            "state": state,
            "diver_id": diver,
            "auto": triage.candidate_auto_assigned(cand),
            "doubt": bool(row.doubt),
        })
    if len({len(row.vector) for _, row in rows}) != 1:
        return empty
    vectors = np.stack([np.frombuffer(row.vector, dtype="<f4") for _, row in rows]).astype(np.float32)
    vectors = _centred(vectors)
    metric, learned_from = _learned_metric(db)
    if metric is not None and metric.shape[0] == vectors.shape[1]:
        vectors = _centred(vectors @ metric)
    else:
        learned_from = 0
    # Signed bytes, cosine times 127: the page and the server decide on these same numbers.
    steps = np.rint(np.clip(vectors @ vectors.T, -1, 1) * 127).astype(np.int8)
    reviewers = {cand.id: cand.triaged_by_user_id for cand, _ in rows}
    return clips, steps, (LEARNED_RULE if learned_from else RULE), learned_from, reviewers


def sortable(clips: list[dict[str, Any]], steps: np.ndarray, rule: dict[str, Any]) -> list[tuple[int, int, int]]:
    """(clip, diver, reference clip) for every open clip that clearly shows a named diver."""
    steps = np.asarray(steps).astype(int).tolist()
    references = [
        (row, clip["diver_id"]) for row, clip in enumerate(clips)
        if clip["state"] == "named" and not clip["auto"] and not clip["doubt"]
    ]
    found = []
    for row, clip in enumerate(clips):
        if clip["state"] != "pending" or clip["doubt"]:
            continue
        by_diver: dict[int, list[tuple[float, int]]] = {}
        for other, diver in references:
            by_diver.setdefault(diver, []).append((steps[row][other] / 127, other))
        ranked = []
        for diver, scores in by_diver.items():
            top = sorted(scores, reverse=True)[: rule["nearest"]]
            ranked.append((sum(score for score, _ in top) / len(top), diver, len(scores), top[0][1]))
        ranked.sort(reverse=True)
        if not ranked or ranked[0][1] < 0:
            continue
        score, diver, count, nearest = ranked[0]
        second = ranked[1][0] if len(ranked) > 1 else -1.0
        if count >= rule["least"] and score >= rule["score"] and score - second >= rule["margin"]:
            found.append((clip["id"], diver, clips[nearest]["id"]))
    return found


def sort_video(db: Session, video_id: int) -> int:
    """Assign the open clips of one recording's session that clearly show a named diver.

    Runs as soon as a vector arrives, on behalf of the reviewer who named the
    nearest reference, so the usual rights and bookkeeping apply.
    """
    video = db.get(SessionVideo, video_id)
    if video is None or video.deleted_at is not None or video.created_at < datetime.utcnow() - SORT_ON_ARRIVAL:
        return 0
    key = triage._rotation_timeline(video)[0]
    kind, number = key[:1], int(key[1:])
    scope = SessionVideo.session_id == number if kind == "s" else SessionVideo.id == number
    videos = {
        item.id: item for item in db.query(SessionVideo).filter(scope, SessionVideo.deleted_at.is_(None)).all()
        if triage._rotation_timeline(item)[0] == key
    }
    open_clips = db.query(SessionClipCandidate.id).filter(
        SessionClipCandidate.session_video_id.in_(videos), SessionClipCandidate.triage_status == "pending",
    ).first()
    named = db.query(func.count(SessionClipCandidate.id)).filter(
        SessionClipCandidate.session_video_id.in_(videos), SessionClipCandidate.triage_status == "kept",
        SessionClipCandidate.diver_id.is_not(None),
    ).scalar()
    if open_clips is None or (named or 0) < RULE["least"]:
        return 0
    found = _likeness(db, key, videos, None)
    if found is None:
        return 0
    clips, steps, rule, _, reviewers = found
    targets = sortable(clips, steps, rule)
    # Clips of an older recording of the session are references, never targets.
    cutoff = datetime.utcnow() - SORT_ON_ARRIVAL
    recent = {
        clip_id for (clip_id,) in db.query(SessionClipCandidate.id).filter(
            SessionClipCandidate.id.in_([clip_id for clip_id, _, _ in targets]),
            SessionClipCandidate.session_video_id.in_([item.id for item in videos.values() if item.created_at >= cutoff]),
        )
    } if targets else set()
    done = 0
    for clip_id, diver_id, reference_id in targets:
        actor = db.get(AppUser, reviewers.get(reference_id)) if reviewers.get(reference_id) else None
        if clip_id not in recent or actor is None or not actor.is_active:
            continue
        try:
            triage.update_candidate(db, actor, clip_id, {
                "triage_status": "kept", "diver_id": diver_id, "sync_partner_id": None,
                "confirm_publish": False, "auto_assigned": True, "auto_key": key,
            })
            done += 1
        except HTTPException:
            db.rollback()
    return done
