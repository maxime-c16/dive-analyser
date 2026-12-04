"""Small review previews for clip candidates awaiting triage.

The triage player used to range-seek the untouched session original on B2
(1080p60 10-bit HEVC, ~17 Mbit/s, GBs per session): every clip switch and
every loop restart paid a B2 round trip plus a keyframe decode, which showed
up as pauses and black frames. The Mac agent instead renders one 720p H.264
preview per candidate window (hardware decode, ~10 s, a few MB, keyframe every
0.5 s) and uploads it here; nginx serves it from the media cache.

Previews are disposable derivatives: there is no database state, file
presence is the status, and the file name binds the candidate's raw window so
a changed window never plays stale video. Disk use is capped by
PREVIEW_DISK_BUDGET_BYTES; previews of triaged-and-finished candidates are
removed by `cleanup_previews`.
"""
from __future__ import annotations

import fcntl
import json
import logging
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Optional

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, aliased

from app.config import get_settings
from app.models.session_clip_triage import SessionClipCandidate
from app.models.session_video import SessionVideo

logger = logging.getLogger(__name__)

PREVIEW_VERSION = 2
MAX_PREVIEW_BYTES = 40 * 1024 * 1024
PREVIEW_DISK_BUDGET_BYTES = 3 * 1024 * 1024 * 1024
MIN_FREE_DISK_BYTES = 1024 * 1024 * 1024
# A handed-out job is not handed out again for this long (single-process
# best effort; a duplicate render is only wasted work, never a wrong file).
JOB_CLAIM_TTL_S = 300
MAX_JOBS_PER_POLL = 4
# Pending candidates examined per page (file-existence checks only), and pages
# per poll. A cursor carries the scan past already-rendered pages across polls
# and wraps at the end, so a rendered head never starves later candidates.
JOB_SCAN_ROWS = 200
JOB_SCAN_PAGES = 5
SOURCE_URL_TTL_S = 900
STAGING_MAX_AGE_S = 3600
CLEANUP_BATCH = 100

_NAME_RE = re.compile(r"^(\d+)-(\d+)-(\d+)-v(\d+)\.mp4$")
_claims: dict[int, float] = {}
_scan_offset = 0
_claims_lock = threading.Lock()


def _root() -> Path:
    return Path(get_settings().media_cache_root).resolve() / "session-clip-previews"


def _ms(seconds: float) -> int:
    return int(round(float(seconds) * 1000))


def preview_path(candidate_id: int, start_s: float, end_s: float) -> Path:
    shard = f"{int(candidate_id) % 256:02x}"
    name = f"{int(candidate_id)}-{_ms(start_s)}-{_ms(end_s)}-v{PREVIEW_VERSION}.mp4"
    return _root() / shard / name


def existing_preview(cand: SessionClipCandidate) -> Optional[Path]:
    """The preview file for the candidate's current raw window, if rendered."""
    path = preview_path(cand.assignment_parent_id or cand.id, cand.start_s, cand.end_s)
    return path if path.is_file() and not path.is_symlink() else None


def preview_fields(cand: SessionClipCandidate) -> dict[str, Any]:
    """API fields: the preview covers [start_s, end_s] of the source timeline."""
    if existing_preview(cand) is None:
        return {"preview_url": None, "preview_start_s": None, "preview_end_s": None}
    return {
        "preview_url": (
            f"/api/v1/clip-triage/candidates/{cand.id}/preview"
            f"?w={_ms(cand.start_s)}-{_ms(cand.end_s)}-v{PREVIEW_VERSION}"
        ),
        "preview_start_s": cand.start_s,
        "preview_end_s": cand.end_s,
    }


def _preview_files():
    root = _root()
    if root.is_symlink() or not root.is_dir():
        return
    for shard in sorted(root.iterdir()):
        if shard.is_symlink() or not shard.is_dir() or shard.name.startswith("."):
            continue
        for entry in os.scandir(shard):
            match = _NAME_RE.match(entry.name)
            if match and entry.is_file(follow_symlinks=False):
                yield int(match[1]), Path(entry.path), entry


def disk_bytes(cap: Optional[int] = None) -> int:
    total = 0
    for _, _, entry in _preview_files():
        try:
            total += entry.stat(follow_symlinks=False).st_size
        except FileNotFoundError:
            continue
        if cap is not None and total > cap:
            break
    return total


def _claim(candidate_id: int, now: float) -> bool:
    with _claims_lock:
        for cid in [cid for cid, until in _claims.items() if until <= now]:
            del _claims[cid]
        if candidate_id in _claims:
            return False
        _claims[candidate_id] = now + JOB_CLAIM_TTL_S
        return True


def _release(candidate_id: int) -> None:
    with _claims_lock:
        _claims.pop(candidate_id, None)


def _needs_review_preview(candidate):
    return or_(
        and_(candidate.triage_status == "pending", candidate.skipped_at.is_(None)),
        and_(candidate.triage_status == "kept", candidate.dive_id.is_(None)),
    )


def _needs_preview(candidate):
    assignment = aliased(SessionClipCandidate)
    return or_(
        _needs_review_preview(candidate),
        select(assignment.id).where(
            assignment.assignment_parent_id == candidate.id,
            _needs_review_preview(assignment),
        ).exists(),
    )


def next_preview_jobs(
    db: Session, *, limit: int = 1, personal_target: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Unfinished review windows without a preview, newest recording first."""
    from app.services import session_videos as sv_service

    global _scan_offset
    limit = max(1, min(int(limit), MAX_JOBS_PER_POLL))
    if disk_bytes(PREVIEW_DISK_BUDGET_BYTES) >= PREVIEW_DISK_BUDGET_BYTES:
        return []
    query = (
        select(
            SessionClipCandidate.id,
            SessionClipCandidate.start_s,
            SessionClipCandidate.end_s,
            SessionVideo.bucket,
            SessionVideo.object_key,
            SessionVideo.etag,
            SessionVideo.color_transfer,
            SessionVideo.id,
            SessionClipCandidate.cut_revision,
            SessionClipCandidate.detector_meta,
            SessionClipCandidate.triage_status,
            SessionClipCandidate.diver_id,
        )
        .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
        .where(
            _needs_preview(SessionClipCandidate),
            SessionClipCandidate.assignment_parent_id.is_(None),
            SessionVideo.status == "ready",
            SessionVideo.deleted_at.is_(None),
        )
        .order_by(
            SessionVideo.recorded_at.is_(None).asc(),
            SessionVideo.recorded_at.desc(),
            SessionClipCandidate.session_video_id.desc(),
            SessionClipCandidate.start_s.asc(),
            SessionClipCandidate.id.asc(),
        )
        .limit(JOB_SCAN_ROWS)
    )
    now = time.time()
    jobs: list[dict[str, Any]] = []
    wrapped = _scan_offset == 0
    for _ in range(JOB_SCAN_PAGES):
        rows = db.execute(query.offset(_scan_offset)).all()
        db.rollback()  # no connection held while presigning
        if not rows:
            if wrapped:
                break
            _scan_offset, wrapped = 0, True
            continue
        for cid, start_s, end_s, bucket, key, etag, transfer, video_id, revision, meta, status, diver_id in rows:
            if len(jobs) >= limit:
                break
            if preview_path(cid, start_s, end_s).is_file() or not _claim(cid, now):
                continue
            try:
                url = sv_service.presign_get(bucket, key, SOURCE_URL_TTL_S, if_match=etag or None)
            except sv_service.SessionsStorageUnavailable:
                _release(cid)
                return jobs
            hit = meta.get("t_s") if isinstance(meta, dict) else None
            personal = (
                {
                    "id": cid, "video_id": video_id, "revision": revision, "etag": etag,
                    "start_s": start_s, "end_s": end_s, "detection_s": round(hit, 3),
                }
                if personal_target is not None and cid > personal_target["start_after_id"] and etag
                and status == "pending" and diver_id is None
                and type(hit) in (float, int) and start_s + 3 <= hit <= end_s - .15 else None
            )
            jobs.append(
                {
                    "candidate_id": cid,
                    "start_s": start_s,
                    "end_s": end_s,
                    "color_transfer": transfer,
                    "source_etag": etag,
                    "source_url": url,
                    **(
                        {
                            "personal": personal,
                            "personal_target": {
                                "owner_user_id": personal_target["owner_user_id"],
                                "diver_id": personal_target["diver_id"],
                            },
                        }
                        if personal else {}
                    ),
                }
            )
        if jobs:
            break  # stay on this page: it may still hold unrendered rows
        _scan_offset += len(rows)
    return jobs


def staging_dir() -> Path:
    path = _root() / ".staging"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _probe_h264(path: Path) -> None:
    try:
        out = subprocess.run(
            [
                "ffprobe", "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=codec_name,width,height:format=duration",
                "-of", "json", str(path),
            ],
            capture_output=True,
            timeout=30,
            check=True,
        ).stdout
        data = json.loads(out or b"{}")
        stream = (data.get("streams") or [{}])[0]
        duration = float((data.get("format") or {}).get("duration") or 0)
    except (subprocess.SubprocessError, OSError, ValueError):
        raise ValueError("Preview is not a readable MP4") from None
    if stream.get("codec_name") != "h264" or duration <= 0:
        raise ValueError("Preview must be an H.264 MP4")
    if int(stream.get("width") or 0) > 1920 or int(stream.get("height") or 0) > 1920:
        raise ValueError("Preview resolution too large")


def publish_preview(
    db: Session, *, candidate_id: int, start_s: float, end_s: float, staged: Path
) -> Path:
    """Validate a staged upload and atomically publish it for the candidate's window.

    Raises LookupError when the candidate is gone or its window changed (the
    render is stale), ValueError when the file is not a usable preview, and
    OSError (ENOSPC) when the disk budget is exhausted. The staged file is
    always consumed.
    """
    try:
        cand = db.get(SessionClipCandidate, candidate_id)
        window = (cand.start_s, cand.end_s) if cand is not None else None
        db.rollback()
        if window is None or _ms(window[0]) != _ms(start_s) or _ms(window[1]) != _ms(end_s):
            raise LookupError("Candidate window changed")
        _probe_h264(staged)
        size = staged.stat().st_size
        target = preview_path(candidate_id, start_s, end_s)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(staged, 0o644)  # nginx re-serves it via X-Accel-Redirect
        # Budget check + publish are one critical section across threads and
        # worker processes, so concurrent uploads cannot both slip under the cap.
        with open(_root() / ".publish.lock", "a") as lock:  # never swept by cleanup
            fcntl.flock(lock, fcntl.LOCK_EX)
            replacing = sum(
                p.stat().st_size for p in target.parent.glob(f"{int(candidate_id)}-*.mp4") if p.is_file()
            )
            if disk_bytes(PREVIEW_DISK_BUDGET_BYTES) - replacing + size > PREVIEW_DISK_BUDGET_BYTES:
                raise OSError(28, "Preview disk budget exhausted")
            os.replace(staged, target)
            for sibling in target.parent.glob(f"{int(candidate_id)}-*.mp4"):
                if sibling != target:
                    sibling.unlink(missing_ok=True)
        return target
    finally:
        staged.unlink(missing_ok=True)
        _release(candidate_id)


def cleanup_previews(db: Session, *, limit: int = CLEANUP_BATCH) -> int:
    """Remove previews nobody will review again; bounded per pass. Returns files removed.

    Kept: candidates still pending, or kept but not yet published as a dive
    (the incomplete tab reviews them too), whose raw window still matches.
    """
    removed = 0
    now = time.time()
    staging = _root() / ".staging"
    if staging.is_dir() and not staging.is_symlink():
        for entry in os.scandir(staging):
            try:
                if entry.is_file(follow_symlinks=False) and now - entry.stat().st_mtime > STAGING_MAX_AGE_S:
                    os.unlink(entry.path)
            except FileNotFoundError:
                pass
    batch: list[tuple[int, Path]] = []

    def _flush() -> int:
        ids = list({cid for cid, _ in batch})
        live = {
            cid: (start_s, end_s)
            for cid, start_s, end_s in db.execute(
                select(SessionClipCandidate.id, SessionClipCandidate.start_s, SessionClipCandidate.end_s)
                .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
                .where(
                    SessionClipCandidate.id.in_(ids),
                    SessionVideo.deleted_at.is_(None),
                    _needs_preview(SessionClipCandidate),
                )
            ).all()
        }
        db.rollback()
        gone = 0
        for cid, path in batch:
            window = live.get(cid)
            if window is None or path != preview_path(cid, *window):
                try:
                    path.unlink()
                    gone += 1
                except FileNotFoundError:
                    pass
        batch.clear()
        return gone

    for cid, path, _ in _preview_files():
        batch.append((cid, path))
        if len(batch) >= CLEANUP_BATCH:
            removed += _flush()
            if removed >= limit:
                return removed
    if batch:
        removed += _flush()
    return removed
