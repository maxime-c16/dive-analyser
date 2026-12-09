"""Send kept triage clips to their diver before the coach details them.

A shared clip stays a triage candidate until its diver saves code and height:
it then becomes their dive (accepted, private) as soon as the clip is cut, and
the coach adds the rating later from the Details queue.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime
from typing import Any, Optional

from fastapi import HTTPException
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.models.diver import Diver
from app.models.session import Session as TrainingSession
from app.models.session_clip_triage import SessionClipCandidate
from app.models.session_video import SessionVideo
from app.models.user_auth import AppUser
from app.services import clip_previews
from app.services import session_clip_triage as triage
from app.services.dive_access import owned_diver_ids, unscoped_reads
from app.services.dive_code_parser import DiveCodeParser

MAX_SHARED_LIST = 200
DIVER_EDITABLE_FIELDS = ("dive_code", "height", "platform_type")


def _shared_open_clause():
    """Sent to the diver and not saved by them yet: once saved, it heads to their library."""
    return and_(
        SessionClipCandidate.triage_status == "kept",
        SessionClipCandidate.dive_id.is_(None),
        SessionClipCandidate.shared_with_diver_at.is_not(None),
        SessionClipCandidate.diver_details_at.is_(None),
    )


def share_session_clips(db: Session, user: AppUser, session_id: int) -> dict[str, int]:
    """Send every shareable clip of one session to its diver(s)."""
    if not triage._user_can_manage_any_video(db, user):
        raise HTTPException(404, "Session not found")
    query = (
        db.query(SessionClipCandidate)
        .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
        .filter(
            SessionVideo.session_id == session_id,
            SessionVideo.status == "ready",
            SessionVideo.deleted_at.is_(None),
            *triage._manageable_video_filter(user),
            # Same rule as publishing: a non-admin manager only reaches their own divers.
            triage._shareable_with_diver_clause(user),
        )
    )
    now = datetime.utcnow()
    shared = 0
    for cand in query.with_for_update(of=SessionClipCandidate).all():
        cand.shared_with_diver_at = now
        cand.shared_by_user_id = user.id
        shared += 1
    db.commit()
    return {"shared": shared}


def _viewer_diver_ids(db: Session, user: Optional[AppUser]) -> tuple[int, ...]:
    if user is None or not user.is_active:
        return ()
    return owned_diver_ids(db, user.id)


def can_view_shared(db: Session, user: Optional[AppUser], cand: SessionClipCandidate) -> bool:
    if cand.shared_with_diver_at is None or cand.dive_id is not None or cand.triage_status != "kept":
        return False
    owned = set(_viewer_diver_ids(db, user))
    return bool(owned) and (cand.diver_id in owned or cand.sync_partner_id in owned)


def _ascii_slug(value: Optional[str], fallback: str) -> str:
    text = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^A-Za-z0-9.]+", "-", text).strip("-.")
    return text[:40] or fallback


def download_filename(cand: SessionClipCandidate, session_date: Optional[str], diver_name: Optional[str]) -> str:
    parts = [
        session_date or "clip",
        _ascii_slug(diver_name, "plongeur"),
        _ascii_slug(cand.dive_code, "") if cand.dive_code else "",
        _ascii_slug(cand.height, "") if cand.height else "",
        f"clip{cand.id}",
    ]
    return "_".join(p for p in parts if p) + ".mp4"


def _session_meta(db: Session, session_ids: list[int]) -> tuple[dict[int, Any], dict[int, str]]:
    if not session_ids:
        return {}, {}
    table = TrainingSession.__table__
    days = {
        row.id: row
        for row in db.execute(
            select(table.c.id, table.c.date, table.c.calendar_occurrence_id).where(table.c.id.in_(session_ids))
        ).all()
    }
    from app.services.session_calendar import session_titles

    titles = session_titles(db, [d.calendar_occurrence_id for d in days.values() if d.calendar_occurrence_id])
    return days, titles


def _serialize_shared(
    cand: SessionClipCandidate,
    video: SessionVideo,
    day: Any,
    title: Optional[str],
    names: dict[int, str],
) -> dict[str, Any]:
    date_iso = day.date.isoformat() if day is not None and day.date else None
    return {
        "id": cand.id,
        "session_id": video.session_id,
        "session_date": date_iso,
        "session_title": title,
        "diver_id": cand.diver_id,
        "diver_name": names.get(cand.diver_id) if cand.diver_id else None,
        "sync_partner_name": names.get(cand.sync_partner_id) if cand.sync_partner_id else None,
        "dive_code": cand.dive_code,
        "height": cand.height,
        "platform_type": cand.platform_type,
        "duration_s": round(max(0.0, cand.effective_end_s - cand.effective_start_s), 2),
        "preview_url": clip_previews.preview_fields(cand)["preview_url"],
        "poster_url": f"/api/v1/session-videos/{video.id}/images/poster",
        "download_url": f"/api/v1/clip-triage/candidates/{cand.id}/download",
        "saved": cand.diver_details_at is not None,
        "shared_at": cand.shared_with_diver_at.isoformat() + "Z" if cand.shared_with_diver_at else None,
    }


def list_shared_clips(db: Session, user: AppUser) -> dict[str, Any]:
    owned = _viewer_diver_ids(db, user)
    if not owned:
        return {"items": [], "total": 0}
    with unscoped_reads(db):
        rows = (
            db.query(SessionClipCandidate, SessionVideo)
            .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
            .filter(
                _shared_open_clause(),
                or_(
                    SessionClipCandidate.diver_id.in_(owned),
                    SessionClipCandidate.sync_partner_id.in_(owned),
                ),
                SessionVideo.status == "ready",
                SessionVideo.deleted_at.is_(None),
            )
            .order_by(
                SessionVideo.recorded_date.desc().nullslast(),
                SessionVideo.id.desc(),
                SessionClipCandidate.start_s.asc(),
                SessionClipCandidate.id.asc(),
            )
            .limit(MAX_SHARED_LIST)
            .all()
        )
        diver_ids = {d for cand, _ in rows for d in (cand.diver_id, cand.sync_partner_id) if d}
        names = {
            d.id: d.display_name
            for d in db.query(Diver.id, Diver.display_name).filter(Diver.id.in_(diver_ids)).all()
        } if diver_ids else {}
        days, titles = _session_meta(db, list({v.session_id for _, v in rows if v.session_id}))
    items = []
    for cand, video in rows:
        day = days.get(video.session_id)
        title = titles.get(day.calendar_occurrence_id) if day is not None and day.calendar_occurrence_id else None
        items.append(_serialize_shared(cand, video, day, title, names))
    db.rollback()
    return {"items": items, "total": len(items)}


def update_shared_clip(db: Session, user: AppUser, candidate_id: int, updates: dict[str, Any]) -> dict[str, Any]:
    """The diver fills in code and height; the rating stays with the coach."""
    extra = set(updates) - set(DIVER_EDITABLE_FIELDS)
    if extra:
        raise HTTPException(422, "Only code and height can be set here")
    row = db.query(SessionClipCandidate.session_video_id).filter_by(id=candidate_id).first()
    if row is None:
        raise HTTPException(404, "Clip not found")
    with unscoped_reads(db):
        video = (
            db.query(SessionVideo)
            .filter(SessionVideo.id == row[0])
            .populate_existing()
            .with_for_update()
            .first()
        )
        cand = (
            db.query(SessionClipCandidate)
            .filter(SessionClipCandidate.id == candidate_id)
            .populate_existing()
            .with_for_update()
            .first()
        )
    if (
        video is None
        or cand is None
        or video.status != "ready"
        or video.deleted_at is not None
        or not can_view_shared(db, user, cand)
    ):
        raise HTTPException(404, "Clip not found")

    before = (cand.dive_code, cand.height, cand.platform_type)
    payload = dict(updates)
    if "height" in payload and "platform_type" not in payload:
        payload["platform_type"] = None
    # Height first: platform_type validation reads the stored height.
    ordered = {k: payload[k] for k in ("dive_code", "height") if k in payload}
    triage._apply_candidate_metadata(cand, ordered)
    if "platform_type" in payload:
        triage._apply_candidate_metadata(cand, {"platform_type": payload["platform_type"]})
    if not (cand.dive_code and cand.height and cand.platform_type):
        raise HTTPException(422, "Code and height are both needed")
    if not DiveCodeParser.parse(f"{cand.dive_code} M {cand.height}", allow_lineup=True).is_valid:
        raise HTTPException(422, "This code does not exist at this height")
    now = datetime.utcnow()
    cand.diver_details_at = now
    cand.diver_details_by_user_id = user.id
    cand.updated_at = now
    if (cand.dive_code, cand.height, cand.platform_type) != before or cand.publish_requested_at is None:
        # Saved by the diver: it becomes their dive as soon as the clip is cut,
        # under the coach who sent it. The rating can follow later.
        cand.publish_requested_at = now
        cand.publish_requested_by_user_id = cand.shared_by_user_id
    retired: list = []
    with unscoped_reads(db):
        dive = triage.maybe_publish_candidate(db, cand, video, retired_paths=retired)
    db.commit()
    if retired:
        triage._unlink_replaced_paths(retired)
    with unscoped_reads(db):
        db.refresh(cand)
        names = {
            d.id: d.display_name
            for d in db.query(Diver.id, Diver.display_name)
            .filter(Diver.id.in_([d for d in (cand.diver_id, cand.sync_partner_id) if d]))
            .all()
        }
        days, titles = _session_meta(db, [video.session_id] if video.session_id else [])
    day = days.get(video.session_id)
    title = titles.get(day.calendar_occurrence_id) if day is not None and day.calendar_occurrence_id else None
    result = _serialize_shared(cand, video, day, title, names)
    result["in_library"] = dive is not None
    db.rollback()
    return result


def resolve_download(db: Session, user: AppUser, candidate_id: int) -> dict[str, Any]:
    """Authorize a one-clip download and pick its best available bytes."""
    with unscoped_reads(db):
        cand = db.get(SessionClipCandidate, candidate_id)
        video = db.get(SessionVideo, cand.session_video_id) if cand is not None else None
        if cand is None or video is None or video.status != "ready" or video.deleted_at is not None:
            raise HTTPException(404, "Clip not found")
        manager = triage.can_manage_video(user, video)
        if not manager and not can_view_shared(db, user, cand):
            raise HTTPException(404, "Clip not found")
        diver_name = db.query(Diver.display_name).filter(Diver.id == cand.diver_id).scalar() if cand.diver_id else None
        days, _ = _session_meta(db, [video.session_id] if video.session_id else [])
    day = days.get(video.session_id)
    filename = download_filename(cand, day.date.isoformat() if day is not None and day.date else None, diver_name)
    plan: dict[str, Any] = {"filename": filename, "dive_id": cand.dive_id if manager else None}
    path = clip_previews.existing_preview(cand)
    plan["preview_path"] = path
    plan["preview_key"] = (
        clip_previews.preview_b2_key(cand.assignment_parent_id or cand.id, cand.start_s, cand.end_s)
        if path is None
        else None
    )
    db.rollback()
    return plan
