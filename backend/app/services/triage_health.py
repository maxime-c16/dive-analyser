"""Is clip triage about to be broken for a reviewer? Read-only checks.

Between 2026-11-29 and 2026-12-17 every triage outage was reported by the
reviewer, with a different cause each time. The two symptoms they shared:

- clips waiting for review without the light preview triage plays. On
  2026-12-06 and 12-07 more than 200 had been waiting for over 14 hours;
- clips that stall while they are being reviewed (``playback_failure`` events).

``ops/triage-health.sh`` runs this from cron and sends one Telegram message
when a problem starts. The causes differ, so the checks look at the symptoms.
"""
from __future__ import annotations

import shutil
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session, defer

from app.models.session_clip_triage import ClipTriageEvent, SessionClipCandidate
from app.models.session_video import SessionVideo
from app.services import clip_previews

# A long session's clips take up to an hour to render, newest session first.
PREVIEW_WAIT = timedelta(minutes=90)
PREVIEW_MIN_CLIPS = 3
# Replayed on the events of 2026-12-07 to 12-19: reports the bad days (7 to 11
# December) and stays silent on the others, where one to three clips stall.
STALL_WINDOW = timedelta(hours=1)
STALL_MIN_CLIPS = 4
STALL_MIN_SHARE = 0.03


def _preview_blocker() -> str:
    """Why the server hands out no render, when it is the one holding them back."""
    root = clip_previews._root()
    while not root.exists() and root != root.parent:
        root = root.parent
    if shutil.disk_usage(root).free < clip_previews.MIN_FREE_DISK_BYTES:
        return "the server disk is full"
    budget = clip_previews._disk_budget(clip_previews.b2_tier_enabled())
    threshold = clip_previews._render_threshold(budget)
    if clip_previews.disk_bytes(threshold) >= threshold:
        return "the preview disk budget is full"
    return "the server is ready to hand them out, so look at the Mac agent"


def _missing_previews(db: Session, now: datetime) -> str | None:
    waiting = db.execute(
        select(SessionClipCandidate)
        .options(defer(SessionClipCandidate.detector_meta))
        .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
        .where(
            clip_previews._needs_preview(SessionClipCandidate),
            SessionClipCandidate.assignment_parent_id.is_(None),
            # A new trim needs a new preview, so the wait starts at the last change.
            SessionClipCandidate.updated_at < now - PREVIEW_WAIT,
            SessionVideo.status == "ready",
            SessionVideo.deleted_at.is_(None),
        )
    ).scalars().all()
    missing = [c for c in waiting if clip_previews.find_preview(clip_previews.preview_target(c)) is None]
    if len(missing) < PREVIEW_MIN_CLIPS:
        return None
    hours = (now - min(c.updated_at for c in missing)).total_seconds() / 3600
    return (f"{len(missing)} clips to review have no preview, the oldest for {hours:.0f} h: "
            f"triage will be slow or stuck on them. Cause: {_preview_blocker()}.")


def _stalls(db: Session, now: datetime) -> str | None:
    clips = func.count(func.distinct(ClipTriageEvent.candidate_id))
    reason = ClipTriageEvent.data["reason"].as_string()
    recent = ClipTriageEvent.occurred_at.between(now - STALL_WINDOW, now)
    shown = db.scalar(select(clips).where(recent, ClipTriageEvent.event == "clip_shown"))
    stalled = db.scalar(select(clips).where(
        recent, ClipTriageEvent.event == "playback_failure", reason.in_(("stall", "media_error"))))
    if stalled < STALL_MIN_CLIPS or stalled < STALL_MIN_SHARE * shown:
        return None
    return f"{stalled} of the {shown} clips reviewed in the last hour stalled or failed to play."


def problems(db: Session, now: datetime | None = None) -> dict[str, str]:
    """Current problems as {stable key: sentence}; empty when triage is healthy."""
    now = now or datetime.utcnow()
    found = {"previews": _missing_previews(db, now), "stalls": _stalls(db, now)}
    db.rollback()
    return {key: text for key, text in found.items() if text}
