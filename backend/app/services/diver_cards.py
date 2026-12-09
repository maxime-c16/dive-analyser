"""DiverID board: take-off portraits of a session's clips, named many at a time.

Triage used to be one clip at a time: play, name, next. Most of that time is
spent finding out who is diving. The Mac agent cuts a portrait of the diver at
take-off for every detected clip (a "card"); this module stores the cards and
serves a whole session as one board in recording order, so the reviewer
recognises divers at a glance: pick a diver, tap their clips.

What was measured on real sessions before building this (December 2026):

- a reviewer recognises the diver from a card without playing the clip;
- automatic naming is not reliable enough to act alone. Card colours name the
  right diver about one time in two when a third of the session is named;
  the rotation ("who has been out for one round") is right 81 % of the time
  only once the whole rest of the session is named, 52 % in the
  one-at-a-time queue, and worse with gaps;
- when the three closest named cards all show the same diver, that diver is
  right about four times in five. Only those clips get a hint, and a hint
  only marks the card: the reviewer names every clip.

Every assignment goes through the same `update_candidate` path and locks as
the classic queue.
"""
from __future__ import annotations

import io
import logging
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Optional

import numpy as np
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.diver import Diver
from app.models.session import Session as TrainingSession
from app.models.session_clip_triage import SessionClipCandidate, SessionClipDiverCard
from app.models.session_video import SessionVideo
from app.models.user_auth import AppUser
from app.services.dive_access import owned_diver_ids

logger = logging.getLogger(__name__)

CARD_VERSION = 1
MAX_CARD_BYTES = 200 * 1024
MAX_CARD_SIDE = 720
COLOUR_SIZE = 288
DESCRIPTOR_SIZE = COLOUR_SIZE + 3
MAX_JOBS_PER_POLL = 4
JOB_SCAN_ROWS = 80
JOB_CLAIM_TTL_S = 900
SOURCE_URL_TTL_S = 900
# One session is a few recordings of a few hundred clips each.
MAX_SESSION_VIDEOS = 20
MAX_SESSION_CLIPS = 3000
MAX_BOARD_SESSIONS = 60
MAX_APPLY_IDS = 60
NEIGHBOURS = 3
STANCE_WEIGHT = 0.08
CLEANUP_BATCH = 200

_claims: dict[int, float] = {}
_claims_lock = threading.Lock()


def _root() -> Path:
    return Path(get_settings().media_cache_root).resolve() / "session-clip-cards"


def _ms(seconds: float) -> int:
    return int(round(float(seconds) * 1000))


def card_path(candidate_id: int, start_ms: int, end_ms: int) -> Path:
    shard = f"{int(candidate_id) % 256:02x}"
    return _root() / shard / f"{int(candidate_id)}-{int(start_ms)}-{int(end_ms)}-v{CARD_VERSION}.jpg"


def _card_url(candidate_id: int, start_ms: int, end_ms: int) -> str:
    return f"/api/v1/clip-triage/candidates/{candidate_id}/card?w={start_ms}-{end_ms}-v{CARD_VERSION}"


def _hit_s(meta: Any, start_s: float, end_s: float) -> Optional[float]:
    if not isinstance(meta, dict):
        return None
    for key in ("t_s", "event_time_s", "time_s", "t"):
        raw = meta.get(key)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            continue
        if math.isfinite(raw) and start_s <= float(raw) <= end_s:
            return float(raw)
    return None


# ------------------------------------------------------------ worker side ---


def _claim(candidate_id: int, now: float) -> bool:
    with _claims_lock:
        for cid in [cid for cid, until in _claims.items() if until <= now]:
            del _claims[cid]
        if candidate_id in _claims:
            return False
        _claims[candidate_id] = now + JOB_CLAIM_TTL_S
        return True


def next_card_jobs(db: Session, *, limit: int = 1) -> list[dict[str, Any]]:
    """Detected clips without a card for their current window, newest recording first.

    Named clips are included: they are the references the unnamed ones are
    compared with. A clip the agent keeps failing on stays claimed for
    JOB_CLAIM_TTL_S, so the scan moves on to the next ones.
    """
    from app.services import session_videos as sv_service

    limit = max(1, min(int(limit), MAX_JOBS_PER_POLL))
    card = SessionClipDiverCard
    rows = db.execute(
        select(
            SessionClipCandidate.id,
            SessionClipCandidate.start_s,
            SessionClipCandidate.end_s,
            SessionClipCandidate.detector_meta,
            SessionVideo.bucket,
            SessionVideo.object_key,
            SessionVideo.etag,
        )
        .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
        .outerjoin(card, card.candidate_id == SessionClipCandidate.id)
        .where(
            SessionClipCandidate.assignment_parent_id.is_(None),
            SessionClipCandidate.triage_status != "rejected",
            SessionClipCandidate.detector_meta.is_not(None),
            SessionVideo.status == "ready",
            SessionVideo.deleted_at.is_(None),
            SessionVideo.etag.is_not(None),
            card.candidate_id.is_(None)
            | (card.start_ms != func.round(SessionClipCandidate.start_s * 1000))
            | (card.end_ms != func.round(SessionClipCandidate.end_s * 1000)),
        )
        .order_by(
            SessionVideo.recorded_at.is_(None).asc(),
            SessionVideo.recorded_at.desc(),
            SessionClipCandidate.session_video_id.desc(),
            SessionClipCandidate.start_s.asc(),
            SessionClipCandidate.id.asc(),
        )
        .limit(JOB_SCAN_ROWS)
    ).all()
    db.rollback()  # no connection held while presigning
    now = time.time()
    jobs: list[dict[str, Any]] = []
    for cid, start_s, end_s, meta, bucket, key, etag in rows:
        if len(jobs) >= limit:
            break
        hit = _hit_s(meta, start_s, end_s)
        if hit is None or not _claim(cid, now):
            continue
        try:
            url = sv_service.presign_get(bucket, key, SOURCE_URL_TTL_S, if_match=etag)
        except sv_service.SessionsStorageUnavailable:
            with _claims_lock:
                _claims.pop(cid, None)
            break
        jobs.append({
            "candidate_id": cid, "start_s": start_s, "end_s": end_s, "detection_s": round(hit, 3),
            "source_etag": etag, "source_url": url,
        })
    return jobs


def _checked_jpeg(data: bytes) -> bytes:
    if not data or len(data) > MAX_CARD_BYTES:
        raise ValueError("Card image is empty or too large")
    try:
        with Image.open(io.BytesIO(data)) as image:
            image.verify()
            if image.format != "JPEG" or max(image.size) > MAX_CARD_SIDE or min(image.size) < 8:
                raise ValueError("Card must be a small JPEG")
    except ValueError:
        raise
    except Exception:
        raise ValueError("Card is not a readable JPEG") from None
    return data


def _checked_descriptor(values: Optional[list[float]]) -> Optional[bytes]:
    if values is None:
        return None
    array = np.asarray(values, dtype=np.float32)
    if array.shape != (DESCRIPTOR_SIZE,) or not np.isfinite(array).all():
        raise ValueError("Invalid card descriptor")
    return array.tobytes()


def publish_card(
    db: Session, *, candidate_id: int, start_s: float, end_s: float, kind: str,
    jpeg: Optional[bytes], descriptor: Optional[list[float]],
) -> None:
    """Store one card for the candidate's current window.

    Raises LookupError when the window changed (the card is stale) and
    ValueError when the payload is not a usable card.
    """
    if kind not in ("diver", "wide", "none"):
        raise ValueError("Invalid card kind")
    if (kind == "none") != (jpeg is None) or (kind == "diver") != (descriptor is not None):
        raise ValueError("Card payload does not match its kind")
    image = _checked_jpeg(jpeg) if jpeg is not None else None
    packed = _checked_descriptor(descriptor)
    start_ms, end_ms = _ms(start_s), _ms(end_s)
    window = db.execute(
        select(SessionClipCandidate.start_s, SessionClipCandidate.end_s)
        .where(SessionClipCandidate.id == candidate_id, SessionClipCandidate.assignment_parent_id.is_(None))
    ).first()
    db.rollback()
    if window is None or (_ms(window[0]), _ms(window[1])) != (start_ms, end_ms):
        raise LookupError("Candidate window changed")
    target = card_path(candidate_id, start_ms, end_ms)
    if image is not None:
        target.parent.mkdir(parents=True, exist_ok=True)
        staged = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            staged.write_bytes(image)
            os.chmod(staged, 0o644)  # nginx re-serves it via X-Accel-Redirect
            os.replace(staged, target)
        finally:
            staged.unlink(missing_ok=True)
        for sibling in target.parent.glob(f"{int(candidate_id)}-*.jpg"):
            if sibling != target:
                sibling.unlink(missing_ok=True)
    values = {"start_ms": start_ms, "end_ms": end_ms, "kind": kind, "descriptor": packed}
    insert = sqlite_insert if db.get_bind().dialect.name == "sqlite" else pg_insert
    db.execute(
        insert(SessionClipDiverCard)
        .values(candidate_id=candidate_id, **values)
        .on_conflict_do_update(index_elements=["candidate_id"], set_=values)
    )
    db.commit()
    with _claims_lock:
        _claims.pop(candidate_id, None)


def cleanup_cards(db: Session, *, limit: int = CLEANUP_BATCH) -> int:
    """Remove card files whose candidate or window is gone; bounded per pass."""
    root = _root()
    if root.is_symlink() or not root.is_dir():
        return 0
    removed = 0
    batch: list[tuple[int, int, int, Path]] = []

    def _flush() -> int:
        live = {
            (cid, start_ms, end_ms)
            for cid, start_ms, end_ms in db.execute(
                select(SessionClipDiverCard.candidate_id, SessionClipDiverCard.start_ms, SessionClipDiverCard.end_ms)
                .join(SessionClipCandidate, SessionClipCandidate.id == SessionClipDiverCard.candidate_id)
                .where(SessionClipDiverCard.candidate_id.in_({row[0] for row in batch}))
            ).all()
        }
        db.rollback()
        gone = 0
        for cid, start_ms, end_ms, path in batch:
            if (cid, start_ms, end_ms) not in live:
                path.unlink(missing_ok=True)
                gone += 1
        batch.clear()
        return gone

    for shard in sorted(root.iterdir()):
        if shard.is_symlink() or not shard.is_dir():
            continue
        for entry in os.scandir(shard):
            parts = entry.name.removesuffix(f"-v{CARD_VERSION}.jpg").split("-")
            if not entry.is_file(follow_symlinks=False):
                continue
            if entry.name.startswith("."):
                if time.time() - entry.stat().st_mtime > 3600:
                    os.unlink(entry.path)
                continue
            if len(parts) != 3 or not all(part.isdigit() for part in parts):
                continue
            batch.append((int(parts[0]), int(parts[1]), int(parts[2]), Path(entry.path)))
            if len(batch) >= CLEANUP_BATCH:
                removed += _flush()
                if removed >= limit:
                    return removed
    if batch:
        removed += _flush()
    return removed


# ------------------------------------------------------------- the board ---


def _split(descriptors: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    colour = descriptors[:, :COLOUR_SIZE]
    colour = colour / np.maximum(np.linalg.norm(colour, axis=1, keepdims=True), 1e-9)
    stance = descriptors[:, COLOUR_SIZE:]
    stance = (stance - stance.mean(axis=0)) / np.maximum(stance.std(axis=0), 1e-6)
    return colour, stance


def _similarity(colour, stance, rows, cols) -> np.ndarray:
    gap = np.linalg.norm(stance[rows][:, None, :] - stance[cols][None, :, :], axis=2)
    return colour[rows] @ colour[cols].T - STANCE_WEIGHT * gap


def hints(clips: list[dict[str, Any]]) -> dict[int, int]:
    """Likely diver for the unnamed clips whose closest named cards all agree.

    `clips`: the session's clips as {"id", "divers": [ids] (named clips),
    "target": bool (unnamed, on the board), "descriptor": array|None}.
    Returns {clip id: diver id}; most clips get no hint.
    """
    carded = [clip for clip in clips if clip["descriptor"] is not None]
    references = [i for i, clip in enumerate(carded) if len(clip["divers"]) == 1]
    targets = [i for i, clip in enumerate(carded) if clip["target"]]
    if len(references) < NEIGHBOURS or not targets:
        return {}
    colour, stance = _split(np.stack([clip["descriptor"] for clip in carded]).astype(np.float32))
    sims = _similarity(colour, stance, targets, references)
    found = {}
    for row, index in enumerate(targets):
        nearest = np.argsort(-sims[row])[:NEIGHBOURS]
        divers = {carded[references[near]]["divers"][0] for near in nearest}
        if len(divers) == 1:
            found[carded[index]["id"]] = divers.pop()
    return found


def _session_videos(db: Session, user: AppUser, session_id: int) -> list[SessionVideo]:
    from app.services import session_clip_triage as triage

    return (
        db.query(SessionVideo)
        .filter(SessionVideo.session_id == session_id, *triage._manageable_video_filter(user))
        .order_by(SessionVideo.recorded_at.is_(None), SessionVideo.recorded_at, SessionVideo.id)
        .limit(MAX_SESSION_VIDEOS)
        .all()
    )


def board_sessions(db: Session, user: AppUser) -> dict[str, Any]:
    """Sessions that still hold unnamed clips, newest first, with how many are waiting or set aside."""
    from app.services import session_clip_triage as triage
    from app.services.session_calendar import session_titles

    cand, day = SessionClipCandidate, TrainingSession.__table__
    waiting = func.sum(case((cand.skipped_at.is_(None), 1), else_=0))
    rows = db.execute(
        select(SessionVideo.session_id, day.c.date, day.c.calendar_occurrence_id, waiting, func.count(cand.id))
        .join(SessionVideo, SessionVideo.id == cand.session_video_id)
        .join(day, day.c.id == SessionVideo.session_id)
        .where(
            *triage._manageable_video_filter(user),
            cand.triage_status == "pending",
            cand.assignment_parent_id.is_(None),
        )
        .group_by(SessionVideo.session_id, day.c.date, day.c.calendar_occurrence_id)
        .order_by(day.c.date.desc(), SessionVideo.session_id.desc())
        .limit(MAX_BOARD_SESSIONS)
    ).all()
    titles = session_titles(db, [row[2] for row in rows if row[2] is not None]) if rows else {}
    db.rollback()
    return {
        "items": [
            {
                "session_id": int(session_id), "date": date.isoformat(),
                "title": titles.get(occurrence) if occurrence else None,
                "pending": int(pending or 0), "skipped": int(total or 0) - int(pending or 0),
            }
            for session_id, date, occurrence, pending, total in rows
        ]
    }


def board(db: Session, user: AppUser, session_id: int) -> dict[str, Any]:
    """Every clip of the session in recording order, with the name it carries.

    Named clips stay on the board with their divers, so the reviewer sees the
    session fill up and can correct a name. A clip set aside in the classic
    queue is simply unnamed here. Clips named only for divers this user does
    not manage are left out.
    """
    from app.services import session_clip_triage as triage

    videos = _session_videos(db, user, session_id)
    if not videos:
        raise HTTPException(404, "Session not found")
    clock = {video.id: triage._rotation_timeline(video)[1] for video in videos}
    visible = None if user.is_admin else set(owned_diver_ids(db, user.id))

    cand, card = SessionClipCandidate, SessionClipDiverCard
    rows = db.execute(
        select(
            cand.id, cand.session_video_id, cand.start_s, cand.end_s, cand.detector_meta,
            cand.triage_status, cand.skipped_at, cand.diver_id, cand.sync_partner_id,
            cand.assignment_parent_id, card.kind, card.start_ms, card.end_ms, card.descriptor,
        )
        .outerjoin(card, card.candidate_id == cand.id)
        .where(cand.session_video_id.in_(list(clock)), cand.triage_status != "rejected")
        .order_by(cand.session_video_id, cand.start_s, cand.id)
        .limit(MAX_SESSION_CLIPS)
    ).all()

    named: dict[int, list[int]] = {}
    for row in rows:
        if row.triage_status != "kept":
            continue
        for diver in (row.diver_id, row.sync_partner_id):
            if diver is not None and (visible is None or diver in visible):
                divers = named.setdefault(row.assignment_parent_id or row.id, [])
                if diver not in divers:
                    divers.append(diver)

    clips, shown = [], {}
    cards_ready = 0
    for row in rows:
        if row.assignment_parent_id is not None:
            continue
        unnamed = row.triage_status == "pending"
        if not unnamed and row.id not in named:
            continue
        current = row.kind is not None and (row.start_ms, row.end_ms) == (_ms(row.start_s), _ms(row.end_s))
        descriptor = None
        if current and row.kind == "diver" and row.descriptor and len(row.descriptor) == DESCRIPTOR_SIZE * 4:
            descriptor = np.frombuffer(row.descriptor, dtype=np.float32)
        hit = _hit_s(row.detector_meta, row.start_s, row.end_s)
        at = clock[row.session_video_id] + (hit if hit is not None else float(row.start_s))
        clips.append({
            "id": row.id, "t": at, "divers": named.get(row.id, []), "target": unnamed, "descriptor": descriptor,
        })
        cards_ready += current
        shown[row.id] = {
            "id": row.id,
            "session_video_id": row.session_video_id,
            "start_s": row.start_s,
            "end_s": row.end_s,
            "t": round(at, 2),
            "kind": row.kind if current else None,
            "card_url": _card_url(row.id, row.start_ms, row.end_ms) if current and row.kind != "none" else None,
            "diver_ids": named.get(row.id, []),
            # Set aside ("Ignorer") in either review screen: out of the pile, still listed.
            "skipped": unnamed and row.skipped_at is not None,
            "synchro": row.sync_partner_id is not None,
        }

    likely = hints(clips)
    order = sorted(clips, key=lambda clip: (clip["t"], clip["id"]))
    items = [{**shown[clip["id"]], "hint_diver_id": likely.get(clip["id"])} for clip in order]
    diver_ids = {item["hint_diver_id"] for item in items} - {None}
    for item in items:
        diver_ids.update(item["diver_ids"])
    names = dict(
        db.query(Diver.id, Diver.display_name).filter(Diver.id.in_(diver_ids)).all()
    ) if diver_ids else {}
    db.rollback()
    return {
        "session_id": session_id,
        "unnamed": sum(1 for clip in clips if clip["target"]),
        "total": len(shown),
        # False when the session holds more clips than one board loads: say so rather than hide them.
        "complete": len(rows) < MAX_SESSION_CLIPS and len(videos) < MAX_SESSION_VIDEOS,
        "cards_ready": cards_ready,
        "divers": [{"id": diver_id, "display_name": name} for diver_id, name in sorted(names.items())],
        "items": items,
    }


def card_file(db: Session, user: AppUser, candidate_id: int) -> Path:
    """Authorize and locate the card of one candidate's current window."""
    from app.services import session_clip_triage as triage

    row = db.execute(
        select(SessionClipCandidate, SessionVideo, SessionClipDiverCard)
        .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
        .join(SessionClipDiverCard, SessionClipDiverCard.candidate_id == SessionClipCandidate.id)
        .where(SessionClipCandidate.id == candidate_id)
    ).first()
    db.rollback()
    if row is None:
        raise HTTPException(404, "Card not found")
    cand, video, card = row
    if (
        video.status != "ready" or video.deleted_at is not None or not triage.can_manage_video(user, video)
        or card.kind == "none" or (card.start_ms, card.end_ms) != (_ms(cand.start_s), _ms(cand.end_s))
    ):
        raise HTTPException(404, "Card not found")
    path = card_path(cand.id, card.start_ms, card.end_ms)
    if path.is_symlink() or not path.is_file():
        raise HTTPException(404, "Card not found")
    return path


def apply(
    db: Session, user: AppUser, *, ids: list[int], action: str, diver_id: Optional[int] = None,
    sync_partner_id: Optional[int] = None, additional_diver_ids: Optional[list[int]] = None,
) -> dict[str, Any]:
    """Name, set aside, reject or put back several clips; each goes through the single-clip path.

    A name is one diver, a synchro pair (`sync_partner_id`), or several divers
    each doing their own dive in the same clip (`additional_diver_ids`), with
    the same rules as the classic queue. Clips that changed meanwhile are
    reported in `failed` with their status code; the others are applied.
    Nothing here bypasses `update_candidate`.
    """
    from app.services import session_clip_triage as triage

    reset = {"triage_status": "pending", "diver_id": None, "sync_partner_id": None}
    steps: list[dict[str, Any]]
    if action == "assign":
        if diver_id is None or (sync_partner_id is not None and additional_diver_ids):
            raise HTTPException(422, "Choose a diver")
        name: dict[str, Any] = {"diver_id": diver_id, "sync_partner_id": sync_partner_id, "triage_status": "kept"}
        if additional_diver_ids:
            name["additional_diver_ids"] = list(additional_diver_ids)
        steps = [name]
    elif action == "skip":
        steps = [{"skip": True}]
    elif action == "reject":
        steps = [{"triage_status": "rejected"}]
    elif action == "reset":
        steps = [reset]
    else:
        raise HTTPException(422, "Invalid action")
    done, failed = [], []
    for candidate_id in dict.fromkeys(ids):
        try:
            try:
                for updates in steps:
                    triage.update_candidate(db, user, candidate_id, dict(updates))
            except HTTPException as exc:
                # Only an unnamed clip can be set aside: take the name off first.
                if action != "skip" or exc.status_code != 409:
                    raise
                db.rollback()
                triage.update_candidate(db, user, candidate_id, dict(reset))
                triage.update_candidate(db, user, candidate_id, {"skip": True})
            done.append(candidate_id)
        except HTTPException as exc:
            db.rollback()
            failed.append({"id": candidate_id, "status": exc.status_code})
    return {"done": done, "failed": failed}
