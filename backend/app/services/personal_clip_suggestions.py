"""Private, bounded snapshot for the opt-in personal triage pilot."""

from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import String, cast
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.diver import Diver
from app.models.session_clip_triage import PersonalClipSuggestion, SessionClipCandidate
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


class Automation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    agent_id: str = Field(min_length=1, max_length=100)
    owner_user_id: int = Field(ge=1)
    diver_id: int = Field(ge=1)
    start_after_id: int = Field(default=0, ge=0)


class AutomaticSuggestions(BaseModel):
    agent_id: str = Field(min_length=1, max_length=100)
    owner_user_id: int = Field(ge=1)
    diver_id: int = Field(ge=1)
    items: list[Suggestion] = Field(min_length=1, max_length=24)


def _root() -> Path:
    return Path(get_settings().media_cache_root) / "triage-pilot"


def _read_model(path, model):
    try:
        if path.parent.is_symlink() or path.is_symlink() or not path.is_file():
            return None
        with path.open("rb") as stream:
            raw = stream.read(MAX_SNAPSHOT_BYTES + 1)
        if len(raw) > MAX_SNAPSHOT_BYTES:
            return None
        return model.model_validate_json(raw)
    except (OSError, ValidationError):
        return None


def _read_snapshot(path: Path, owner_user_id: int) -> Snapshot | None:
    snapshot = _read_model(path, Snapshot)
    if snapshot is None or (
        snapshot.owner_user_id != owner_user_id
        or snapshot.expires_at.tzinfo is None
        or snapshot.expires_at <= datetime.now(timezone.utc)
        or len(snapshot.items) != len({item.id for item in snapshot.items})
    ):
        return None
    return snapshot


def _profiles(db: Session, user: AppUser) -> tuple[Snapshot | None, Automation | None]:
    if not user.is_active:
        return None, None
    root = _root()
    manual = _read_snapshot(root / f"{user.id}.json", user.id)
    if manual and not _owns_profile(db, user, manual.diver_id):
        manual = None
    config = _read_model(root / "automation.json", Automation)
    if config and (
        config.owner_user_id != user.id
        or (manual.diver_id != config.diver_id if manual else not _owns_profile(db, user, config.diver_id))
    ):
        config = None
    return manual, config


def _detector_stamp():
    # Compare the same textual JSON scalar at delivery and read time. Other
    # candidates may carry legacy meta values that cannot be cast to a number.
    return cast(SessionClipCandidate.detector_meta["t_s"].as_string(), String)


def automation_target(agent_id: str) -> dict[str, int] | None:
    config = _read_model(_root() / "automation.json", Automation)
    if config is None or config.agent_id != agent_id:
        return None
    return {
        "start_after_id": config.start_after_id,
        "owner_user_id": config.owner_user_id,
        "diver_id": config.diver_id,
    }


def publish_automatic(db: Session, payload: AutomaticSuggestions) -> dict:
    root = _root()
    config = _read_model(root / "automation.json", Automation)
    if config is None or config.agent_id != payload.agent_id:
        raise HTTPException(404, "Personal automation unavailable")
    if config.owner_user_id != payload.owner_user_id or config.diver_id != payload.diver_id:
        raise HTTPException(409, "Personal automation profile mismatch")
    user = db.get(AppUser, config.owner_user_id)
    if user is None or not user.is_active or not _owns_profile(db, user, config.diver_id):
        raise HTTPException(404, "Personal automation unavailable")
    candidates = {
        row.id: (row, video, stamp)
        for row, video, stamp in db.query(SessionClipCandidate, SessionVideo, _detector_stamp()).join(
            SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id,
        ).filter(
            SessionClipCandidate.id.in_([item.id for item in payload.items]),
            *triage._manageable_video_filter(user),
        ).all()
    }
    incoming = {}
    for item in payload.items:
        candidate = candidates.get(item.id)
        if item.id <= config.start_after_id or candidate is None:
            continue
        row, video, stamp = candidate
        if stamp is None or not _matches(item, row, video):
            continue
        incoming[item.id] = {
            "owner_user_id": user.id, "diver_id": config.diver_id,
            "candidate_id": item.id,
            "provenance": sha256(f"{_token(user.id, config.diver_id, item)}:{stamp}".encode()).hexdigest(),
            "detector_stamp": stamp, **item.model_dump(exclude={"id"}),
        }
    if incoming:
        insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
        db.execute(insert(PersonalClipSuggestion).values(list(incoming.values())).on_conflict_do_nothing())
        db.commit()
    return {"stored": len(incoming)}


def _owns_profile(db: Session, user: AppUser, diver_id: int) -> bool:
    return db.query(UserDiverAccess.id).join(Diver, Diver.id == UserDiverAccess.diver_id).filter(
        UserDiverAccess.user_id == user.id,
        UserDiverAccess.diver_id == diver_id,
        UserDiverAccess.access_kind == "OWNER",
        Diver.active.is_(True),
    ).first() is not None


def _token(owner_user_id: int, diver_id: int, item: Suggestion) -> str:
    subject = f"{owner_user_id}/{diver_id}/"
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


def _candidate_query(db, user):
    return db.query(SessionClipCandidate, SessionVideo).join(
        SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id,
    ).filter(
        SessionClipCandidate.triage_status == "pending",
        *triage._manageable_video_filter(user),
    )


def _automatic_query(db, user, config, session_id):
    suggestion = PersonalClipSuggestion
    query = _candidate_query(db, user).join(suggestion, suggestion.candidate_id == SessionClipCandidate.id).filter(
        suggestion.owner_user_id == user.id,
        suggestion.diver_id == config.diver_id,
        suggestion.candidate_id > config.start_after_id,
        suggestion.video_id == SessionVideo.id,
        suggestion.etag == SessionVideo.etag,
        suggestion.revision == SessionClipCandidate.cut_revision,
        suggestion.start_s == SessionClipCandidate.start_s,
        suggestion.end_s == SessionClipCandidate.end_s,
        suggestion.detector_stamp == _detector_stamp(),
        SessionClipCandidate.assignment_parent_id.is_(None),
        SessionClipCandidate.diver_id.is_(None),
        SessionClipCandidate.dive_id.is_(None),
        SessionClipCandidate.trimmed_start_s.is_(None),
        SessionClipCandidate.trimmed_end_s.is_(None),
        SessionVideo.hidden.is_(False),
    ).add_entity(suggestion)
    if session_id is not None:
        query = query.filter(SessionVideo.session_id == session_id)
    return query


def _serialize(owner_id, diver_id, item, cand, video, preview_url, *, automatic=False):
    result = {
        "id": item.id,
        "date": video.recorded_date.isoformat() if video.recorded_date else None,
        "preview_url": preview_url,
        "token": _token(owner_id, diver_id, item),
        "resume_after": -item.id if automatic else item.id,
    }
    if preview_url is None:
        # The preview file is disposable. Continue to offer the suggestion on
        # the authorized recording rather than hiding it when the cache is full.
        result.update(
            preview_url=f"/api/v1/session-videos/{video.id}/play",
            start_s=cand.start_s, end_s=cand.end_s,
        )
    return result


def _manual_page(db, user, snapshot, session_id):
    if snapshot is None or not snapshot.items:
        return []
    query = _candidate_query(db, user).filter(
        SessionClipCandidate.id.in_([item.id for item in snapshot.items]),
    )
    if session_id is not None:
        query = query.filter(SessionVideo.session_id == session_id)
    candidates = {cand.id: (cand, video) for cand, video in query.all()}
    page = []
    for item in snapshot.items:
        entry = candidates.get(item.id)
        if entry is None or not _matches(item, *entry):
            continue
        cand, video = entry
        preview = clip_previews.preview_fields(cand)
        if preview["preview_url"] is not None:
            page.append(_serialize(user.id, snapshot.diver_id, item, cand, video, preview["preview_url"]))
    return page


def _from_row(row):
    return Suggestion(id=row.candidate_id, video_id=row.video_id, revision=row.revision, etag=row.etag,
                      start_s=row.start_s, end_s=row.end_s, detection_s=row.detection_s)


def list_suggestions(
    db: Session, user: AppUser, *, session_id: int | None, after: int | None,
) -> dict:
    manual, config = _profiles(db, user)
    available = _manual_page(db, user, manual, session_id)
    manual_ids = [item.id for item in manual.items] if manual else []
    automatic_after = after is not None and after < 0
    if after is not None and (config is None if automatic_after else after not in manual_ids):
        raise HTTPException(409, "Suggestion batch changed")
    if automatic_after:
        manual_remaining = []
    elif after is not None:
        remaining_ids = set(manual_ids[manual_ids.index(after) + 1:])
        manual_remaining = [item for item in available if item["id"] in remaining_ids]
    else:
        manual_remaining = available

    total = len(available)
    remaining = len(manual_remaining)
    page = manual_remaining[:PAGE_SIZE]
    if config is not None:
        query = _automatic_query(db, user, config, session_id)
        visible_manual_ids = [item["id"] for item in available]
        if visible_manual_ids:
            query = query.filter(PersonalClipSuggestion.candidate_id.not_in(visible_manual_ids))
        auto_total = query.count()
        total += auto_total
        if automatic_after:
            query = query.filter(PersonalClipSuggestion.candidate_id < -after)
            remaining += query.count()
        else:
            remaining += auto_total
        if len(page) < PAGE_SIZE:
            rows = query.order_by(PersonalClipSuggestion.candidate_id.desc()).limit(PAGE_SIZE - len(page)).all()
            page.extend(_serialize(user.id, config.diver_id, _from_row(row), cand, video,
                                   clip_previews.preview_fields(cand)["preview_url"], automatic=True)
                        for cand, video, row in rows)
    return {"items": page, "total": total, "remaining": remaining,
            "next_after": page[-1]["resume_after"] if page and remaining > len(page) else None}


def confirm_suggestion(db: Session, user: AppUser, candidate_id: int, token: str) -> dict:
    manual, config = _profiles(db, user)
    item = next((entry for entry in manual.items if entry.id == candidate_id), None) if manual else None
    diver_id = manual.diver_id if manual else None
    if config and (item is None or _token(user.id, config.diver_id, item) != token):
        row = _automatic_query(db, user, config, None).filter(
            PersonalClipSuggestion.candidate_id == candidate_id,
        ).first()
        if row is not None:
            item = _from_row(row[2])
            diver_id = config.diver_id
    if item is None or diver_id is None:
        raise HTTPException(404, "Suggestion not found")
    if _token(user.id, diver_id, item) != token:
        raise HTTPException(409, "Suggestion changed")

    def require_current(cand: SessionClipCandidate, video: SessionVideo) -> None:
        if not _matches(item, cand, video) or not _owns_profile(db, user, diver_id):
            raise HTTPException(409, "Suggestion is no longer available")

    return triage.update_candidate(
        db, user, candidate_id, {"diver_id": diver_id, "triage_status": "kept"},
        precondition=require_current,
    )
