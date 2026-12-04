"""Private, bounded snapshot for the opt-in personal triage pilot."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.diver import Diver
from app.models.session_clip_triage import SessionClipCandidate
from app.models.session_video import SessionVideo
from app.models.user_auth import AppUser, UserDiverAccess
from app.services import clip_previews, session_clip_triage as triage

MAX_SUGGESTIONS = 200
PAGE_SIZE = 12
MAX_SNAPSHOT_BYTES = 100_000


class Suggestion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int = Field(ge=1)
    video_id: int = Field(ge=1)
    revision: int = Field(ge=1)
    etag: str = Field(min_length=1, max_length=80)
    start_s: float = Field(ge=0, allow_inf_nan=False)
    end_s: float = Field(gt=0, allow_inf_nan=False)
    detection_s: float = Field(ge=0, allow_inf_nan=False)


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_user_id: int = Field(ge=1)
    diver_id: int = Field(ge=1)
    expires_at: datetime
    items: list[Suggestion] = Field(max_length=MAX_SUGGESTIONS)


def _snapshot(db: Session, user: AppUser) -> Snapshot | None:
    if not user.is_active:
        return None
    root = Path(get_settings().media_cache_root) / "triage-pilot"
    path = root / f"{user.id}.json"
    try:
        if root.is_symlink() or path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as stream:
            raw = stream.read(MAX_SNAPSHOT_BYTES + 1)
        if len(raw) > MAX_SNAPSHOT_BYTES:
            return None
        snapshot = Snapshot.model_validate_json(raw)
    except (OSError, ValidationError):
        return None
    if (
        snapshot.owner_user_id != user.id
        or snapshot.expires_at.tzinfo is None
        or snapshot.expires_at <= datetime.now(timezone.utc)
        or len(snapshot.items) != len({item.id for item in snapshot.items})
    ):
        return None
    return snapshot if _owns_profile(db, user, snapshot.diver_id) else None


def _owns_profile(db: Session, user: AppUser, diver_id: int) -> bool:
    return db.query(UserDiverAccess.id).join(Diver, Diver.id == UserDiverAccess.diver_id).filter(
        UserDiverAccess.user_id == user.id,
        UserDiverAccess.diver_id == diver_id,
        UserDiverAccess.access_kind == "OWNER",
        Diver.active.is_(True),
    ).first() is not None


def _token(snapshot: Snapshot, item: Suggestion) -> str:
    subject = f"{snapshot.owner_user_id}/{snapshot.diver_id}/"
    return sha256((subject + item.model_dump_json()).encode()).hexdigest()


def _matches(item: Suggestion, cand: SessionClipCandidate, video: SessionVideo) -> bool:
    return (
        cand.session_video_id == item.video_id == video.id
        and not video.hidden
        and video.etag == item.etag
        and cand.assignment_parent_id is None
        and cand.triage_status == "pending"
        and cand.diver_id is None
        and cand.dive_id is None
        and cand.trimmed_start_s is None
        and cand.trimmed_end_s is None
        and cand.cut_revision == item.revision
        and cand.start_s == item.start_s
        and cand.end_s == item.end_s
        and triage._detection_time_s(cand) == item.detection_s
    )


def list_suggestions(
    db: Session, user: AppUser, *, session_id: int | None, after: int | None,
) -> dict:
    snapshot = _snapshot(db, user)
    empty = {"items": [], "total": 0, "remaining": 0, "next_after": None}
    if snapshot is None or not snapshot.items:
        return empty

    query = db.query(SessionClipCandidate, SessionVideo).join(
        SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id,
    ).filter(
        SessionClipCandidate.id.in_([item.id for item in snapshot.items]),
        SessionClipCandidate.triage_status == "pending",
        *triage._manageable_video_filter(user),
    )
    if session_id is not None:
        query = query.filter(SessionVideo.session_id == session_id)
    candidates = {cand.id: (cand, video) for cand, video in query.all()}
    ids = [item.id for item in snapshot.items]
    if after is not None and after not in ids:
        raise HTTPException(409, "Suggestion batch changed")
    start = ids.index(after) + 1 if after is not None else 0
    page = []
    remaining = 0
    total = 0
    for index, item in enumerate(snapshot.items):
        entry = candidates.get(item.id)
        if entry is None:
            continue
        cand, video = entry
        if not _matches(item, cand, video):
            continue
        preview = clip_previews.preview_fields(cand)
        if preview["preview_url"] is None:
            continue
        total += 1
        if index < start:
            continue
        remaining += 1
        if len(page) < PAGE_SIZE:
            page.append({
                "id": item.id,
                "date": video.recorded_date.isoformat() if video.recorded_date else None,
                "preview_url": preview["preview_url"],
                "token": _token(snapshot, item),
            })
    return {
        "items": page,
        "total": total,
        "remaining": remaining,
        "next_after": page[-1]["id"] if remaining > len(page) else None,
    }


def confirm_suggestion(db: Session, user: AppUser, candidate_id: int, token: str) -> dict:
    snapshot = _snapshot(db, user)
    item = next((entry for entry in snapshot.items if entry.id == candidate_id), None) if snapshot else None
    if item is None or snapshot is None:
        raise HTTPException(404, "Suggestion not found")
    if _token(snapshot, item) != token:
        raise HTTPException(409, "Suggestion changed")

    def require_current(cand: SessionClipCandidate, video: SessionVideo) -> None:
        if not _matches(item, cand, video) or not _owns_profile(db, user, snapshot.diver_id):
            raise HTTPException(409, "Suggestion is no longer available")

    return triage.update_candidate(
        db, user, candidate_id, {"diver_id": snapshot.diver_id, "triage_status": "kept"},
        precondition=require_current,
    )
