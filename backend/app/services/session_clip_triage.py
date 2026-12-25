"""Session clip auto-detection runs, fast triage, GT export, and Mac cut leases.

Bridges full-session videos (`session_videos`) to individual library dives
(`dives` + `deposit_batches`) without losing detector iterations or forcing
ffmpeg transcoding on false positives.
"""
from __future__ import annotations

import base64
import bisect
import fcntl
import json
import logging
import math
import os
import re
import unicodedata
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from statistics import median
from typing import Any, Callable, Optional

from fastapi import HTTPException
from sqlalchemy import String, and_, case, cast, delete, exists, func, literal, or_, select
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError
from sqlalchemy.orm import Session, aliased

from app.models.dd_lookup import DDLookup
from app.models.deposit_batch import BatchEmailOutbox
from app.models.dive import Dive
from app.models.dive_modifier import DiveModifier
from app.models.dive_sync_pair import DiveSyncPair
from app.models.diver import Diver, DiverAlias
from app.models.media import MediaCacheEntry
from app.models.media_backbone import MediaBlob, MediaBlobLocation, MediaRevision
from app.models.photos_asset import PhotosAsset
from app.models.session import Session as TrainingSession
from app.models.session_clip_triage import (
    ClipTriageEvent,
    SessionClipCandidate,
    SessionClipOrphanObject,
    SessionClipRun,
    SessionClipRunMatch,
)
from app.models.session_video import SessionVideo
from app.models.user_auth import AppUser, UserDiverAccess
from app.services import browser_upload, clip_previews, deposit_batches
from app.services import session_videos as sv_service
from app.services.dive_access import can_manage_dive, owned_diver_ids, unscoped_reads
from app.services.dive_code_parser import DiveCodeParser
from app.services.diver_identity import canonicalize_name, display_name, invalidate_analysis_cache
from app.services.media_backbone import commit_verified_ingest
from app.services.media_keys import build_media_key
from app.services.performance_scoring import ORDINAL_SCORE
from app.services.phase_validator import PhaseValidator
from app.services.sync_participants import caption_hash

logger = logging.getLogger(__name__)

MAX_CANDIDATES_PER_RUN = 500
# Hard history budget per recording: bounds every dedup scan (each run reads each
# historical row at most once per bound family).
MAX_CANDIDATES_PER_VIDEO = 20_000
MAX_PAGE_LIMIT = 100
MAX_ASSIGNED_DIVERS = 8
DEFAULT_PAGE_LIMIT = 50
MAX_GT_PAGE_LIMIT = 500
DEDUP_IOU_MIN = 0.35
DEDUP_MIDPOINT_PAD_S = 1.5
DEDUP_WINDOW_PAD_S = 15.0
MAX_EXTRACTION_ATTEMPTS = 5
CUT_LEASE_TTL = timedelta(minutes=10)
CUT_SOURCE_URL_TTL_SECONDS = 900
MAX_CLIP_SPAN_S = 60.0
MIN_CLIP_SPAN_S = 0.5
TRIM_EPSILON_S = 0.01
VALID_HEIGHTS = {"1m", "3m", "5m", "7.5m", "10m"}
SPRINGBOARD_HEIGHTS = {"1m", "3m"}
VALID_RATINGS = {"F", "B", "M", "G", "P"}
VALID_REJECT_REASONS = {"false_positive", "duplicate", "incomplete", "other"}

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_QUERY_SECRET_RE = re.compile(r"\?[^\s\"']+")


def sanitize_worker_error(message: str) -> str:
    """Strip any presigned URLs or query credentials before storing/returning errors."""
    cleaned = _URL_RE.sub("[redacted-url]", message or "")
    cleaned = _QUERY_SECRET_RE.sub("", cleaned)
    cleaned = " ".join(cleaned.split()).strip()
    return cleaned[:240] or "Extraction failed"


def interval_iou(a_start: float, a_end: float, b_start: float, b_end: float) -> float:
    inter = max(0.0, min(a_end, b_end) - max(a_start, b_start))
    if inter <= 0.0:
        return 0.0
    union = max(a_end, b_end) - min(a_start, b_start)
    return inter / union if union > 0.0 else 0.0


def _intervals_match(a_start: float, a_end: float, b_start: float, b_end: float) -> tuple[bool, float]:
    iou = interval_iou(a_start, a_end, b_start, b_end)
    if iou >= DEDUP_IOU_MIN:
        return True, iou
    a_mid = 0.5 * (a_start + a_end)
    b_mid = 0.5 * (b_start + b_end)
    if (b_start - DEDUP_MIDPOINT_PAD_S <= a_mid <= b_end + DEDUP_MIDPOINT_PAD_S) and (
        a_start - DEDUP_MIDPOINT_PAD_S <= b_mid <= a_end + DEDUP_MIDPOINT_PAD_S
    ):
        return True, iou
    return False, iou


VALID_MODIFIERS = ("DB", "HU", "SD")
_VALID_MODIFIER_SET = frozenset(VALID_MODIFIERS)
# Reserved namespace inside detector_meta for human-authored triage drafts
# (drill tags, the synchro partner's rating). Detector-submitted keys with this
# prefix are dropped on ingest, so detector JSON never leaks into dives.
_TRIAGE_META_PREFIX = "_triage_"
_TRIAGE_MODIFIERS_KEY = "_triage_modifiers"
_TRIAGE_PARTNER_RATING_KEY = "_triage_partner_performance"
_TRIAGE_AUTO_KEY = "_triage_auto"
_TRIAGE_SELF_CLAIMED_KEY = "_triage_self_claimed"


def _candidate_self_claimed(candidate: SessionClipCandidate) -> bool:
    """True when a diver claimed this clip from the skipped pool on a shared session."""
    meta = candidate.detector_meta
    return isinstance(meta, dict) and bool(meta.get(_TRIAGE_SELF_CLAIMED_KEY))


def _set_self_claimed(candidate: SessionClipCandidate, claimed: bool) -> None:
    if claimed == _candidate_self_claimed(candidate):
        return
    meta = dict(candidate.detector_meta) if isinstance(candidate.detector_meta, dict) else {}
    if claimed:
        meta[_TRIAGE_SELF_CLAIMED_KEY] = True
    else:
        meta.pop(_TRIAGE_SELF_CLAIMED_KEY, None)
    candidate.detector_meta = meta or None


def _detector_only_meta(meta: Any) -> Any:
    """detector_meta without human-authored triage keys (for ingest and sibling copies)."""
    if not isinstance(meta, dict):
        return meta
    return {k: v for k, v in meta.items() if not str(k).startswith(_TRIAGE_META_PREFIX)} or None


def _candidate_partner_rating(candidate: SessionClipCandidate) -> str | None:
    """Synchro partner's own letter (diver 2). The primary diver's letter is `performance`."""
    if candidate.sync_partner_id is None or not isinstance(candidate.detector_meta, dict):
        return None
    raw = candidate.detector_meta.get(_TRIAGE_PARTNER_RATING_KEY)
    value = str(raw).strip().upper() if raw else None
    return value if value in VALID_RATINGS else None


def _set_candidate_partner_rating(candidate: SessionClipCandidate, rating: str | None) -> None:
    meta = dict(candidate.detector_meta) if isinstance(candidate.detector_meta, dict) else {}
    if rating:
        meta[_TRIAGE_PARTNER_RATING_KEY] = rating
    else:
        meta.pop(_TRIAGE_PARTNER_RATING_KEY, None)
    candidate.detector_meta = meta or None


def _partner_rating_clause():
    """SQL twin of `_candidate_partner_rating(...) is not None` (JSON key present and non-empty)."""
    value = SessionClipCandidate.detector_meta[_TRIAGE_PARTNER_RATING_KEY].as_string()
    return and_(value.is_not(None), value != "")


def _pair_partner_rating(pair: DiveSyncPair | None) -> str | None:
    if pair is None or not isinstance(pair.evidence, dict):
        return None
    raw = pair.evidence.get("second_diver_performance")
    value = str(raw).strip().upper() if raw else None
    return value if value in VALID_RATINGS else None


def _record_pair_ratings(pair: DiveSyncPair, first: str | None, second: str | None) -> None:
    """Per-diver synchro letters live on the pair, never in the primary dive's phase columns."""
    evidence = dict(pair.evidence) if isinstance(pair.evidence, dict) else {}
    evidence.update({
        "rating_mode": "per_diver",
        "first_diver_performance": first,
        "second_diver_performance": second,
    })
    pair.evidence = evidence


def _normalize_modifiers(raw: Any) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise HTTPException(422, "Modifiers must be a list of DB, HU, SD")
    seen: set[str] = set()
    for item in raw:
        code = str(item or "").strip().upper()
        if code not in _VALID_MODIFIER_SET:
            raise HTTPException(422, "Invalid modifier (expected DB, HU, SD)")
        seen.add(code)
    return [code for code in VALID_MODIFIERS if code in seen]


def candidate_auto_assigned(candidate: SessionClipCandidate) -> bool:
    """The diver was set by appearance matching, and no reviewer has confirmed it since."""
    meta = candidate.detector_meta
    return isinstance(meta, dict) and bool(meta.get(_TRIAGE_AUTO_KEY))


def _auto_op(candidate: SessionClipCandidate) -> Optional[str]:
    """The review page's own name for the automatic assignment it made, if a page made it."""
    meta = candidate.detector_meta
    op = meta.get(_TRIAGE_AUTO_KEY) if isinstance(meta, dict) else None
    return op if isinstance(op, str) else None


def _set_auto_assigned(candidate: SessionClipCandidate, auto: bool, op: Optional[str] = None) -> None:
    if auto == candidate_auto_assigned(candidate):
        return
    meta = dict(candidate.detector_meta) if isinstance(candidate.detector_meta, dict) else {}
    if auto:
        meta[_TRIAGE_AUTO_KEY] = op or True
    else:
        meta.pop(_TRIAGE_AUTO_KEY, None)
    candidate.detector_meta = meta or None


def _candidate_modifiers(candidate: SessionClipCandidate) -> list[str]:
    meta = candidate.detector_meta
    if not isinstance(meta, dict):
        return []
    raw = meta.get(_TRIAGE_MODIFIERS_KEY)
    if not isinstance(raw, list):
        return []
    seen = {str(item).strip().upper() for item in raw if str(item).strip().upper() in _VALID_MODIFIER_SET}
    return [code for code in VALID_MODIFIERS if code in seen]


def _set_candidate_modifiers(candidate: SessionClipCandidate, modifiers: list[str]) -> None:
    meta = dict(candidate.detector_meta) if isinstance(candidate.detector_meta, dict) else {}
    if modifiers:
        meta[_TRIAGE_MODIFIERS_KEY] = modifiers
    else:
        meta.pop(_TRIAGE_MODIFIERS_KEY, None)
    candidate.detector_meta = meta or None


def _dive_drill_modifiers(db: Session, dive: Dive, *, unscoped: bool = False) -> list[str]:
    """Read canonical drill modifier codes (DB/HU/SD) for one dive."""
    def _query():
        rows = (
            db.query(DiveModifier.modifier_code)
            .filter(
                DiveModifier.dive_id == dive.id,
                DiveModifier.modifier_code.in_(VALID_MODIFIERS),
            )
            .all()
        )
        present = {code for (code,) in rows}
        return [code for code in VALID_MODIFIERS if code in present]

    if unscoped:
        with unscoped_reads(db):
            return _query()
    return _query()


def _sync_dive_modifiers(db: Session, dive: Dive, modifiers: list[str], *, unscoped: bool = False) -> None:
    """Apply set-difference to DB/HU/SD drill modifiers on a dive, preserving retained rows and provenance.

    Does not call db.flush() so callers with ownerless_deposit keep one flush boundary.
    """
    desired = set(modifiers)

    def _load_existing():
        return (
            db.query(DiveModifier)
            .filter(
                DiveModifier.dive_id == dive.id,
                DiveModifier.modifier_code.in_(VALID_MODIFIERS),
            )
            .all()
        )

    existing = _load_existing() if not unscoped else None
    if unscoped:
        with unscoped_reads(db):
            existing = _load_existing()

    kept_codes: set[str] = set()
    for row in existing or []:
        if row.modifier_code not in desired:
            db.delete(row)
        else:
            kept_codes.add(row.modifier_code)
    for code in modifiers:
        if code not in kept_codes:
            db.add(
                DiveModifier(
                    dive_id=dive.id,
                    modifier_code=code,
                    modifier_type="drill",
                    source="triage",
                )
            )


def is_metadata_complete(candidate: SessionClipCandidate) -> bool:
    # Synchro: one letter per diver, both mandatory (docs/SCORING.md).
    has_rating = bool(candidate.performance) and (
        candidate.sync_partner_id is None or _candidate_partner_rating(candidate) is not None
    )
    return bool(
        candidate.diver_id is not None
        and candidate.dive_code
        and candidate.height
        and has_rating
    )


def _pending_assignment_clause():
    return and_(
        SessionClipCandidate.triage_status == "pending",
        SessionClipCandidate.skipped_at.is_(None),
    )


def _incomplete_clause():
    """Single canonical SQL predicate for kept unpublished clips still needing metadata or publish confirmation."""
    return and_(
        SessionClipCandidate.triage_status == "kept",
        SessionClipCandidate.dive_id.is_(None),
        or_(
            SessionClipCandidate.diver_id.is_(None),
            SessionClipCandidate.dive_code.is_(None),
            SessionClipCandidate.height.is_(None),
            SessionClipCandidate.performance.is_(None),
            and_(
                SessionClipCandidate.sync_partner_id.is_not(None),
                ~_partner_rating_clause(),
            ),
            SessionClipCandidate.publish_requested_at.is_(None),
            SessionClipCandidate.publish_requested_by_user_id.is_(None),
            SessionClipCandidate.extraction_status == "ready",
        ),
    )


def can_manage_video(user: Optional[AppUser], video: SessionVideo) -> bool:
    return bool(user and user.is_active and (user.is_admin or user.id == video.owner_user_id))


def _skipped_pool_clause():
    """Original detections ignored by a manager, available for divers to claim from the session card."""
    return and_(
        SessionClipCandidate.triage_status == "pending",
        SessionClipCandidate.skipped_at.is_not(None),
        SessionClipCandidate.assignment_parent_id.is_(None),
    )


def _own_diver_clause(owned_ids: tuple[int, ...] | set[int]):
    return and_(
        SessionClipCandidate.diver_id.in_(owned_ids),
        or_(
            SessionClipCandidate.sync_partner_id.is_(None),
            SessionClipCandidate.sync_partner_id.in_(owned_ids),
        ),
    )


def _self_triage_video_filter(session_id: int):
    return [
        SessionVideo.status == "ready",
        SessionVideo.deleted_at.is_(None),
        SessionVideo.hidden.is_(False),
        SessionVideo.session_id == session_id,
    ]


def _can_manage_session(db: Session, user: Optional[AppUser], session_id: int) -> bool:
    if not user or not user.is_active:
        return False
    if user.is_admin:
        return True
    return (
        db.query(SessionVideo.id)
        .filter(*_manageable_video_filter(user), SessionVideo.session_id == session_id)
        .limit(1)
        .first()
        is not None
    )


def _self_triage_session_allowed(db: Session, user: Optional[AppUser], session_id: int) -> bool:
    """True when a signed-in diver may claim skipped clips on a shared session they do not manage."""
    if not user or not user.is_active or user.is_admin:
        return False
    if not owned_diver_ids(db, user.id):
        return False
    if _can_manage_session(db, user, session_id):
        return False
    return (
        db.query(SessionVideo.id)
        .filter(*_self_triage_video_filter(session_id))
        .limit(1)
        .first()
        is not None
    )


def _is_skipped_candidate(cand: SessionClipCandidate) -> bool:
    return (
        cand.triage_status == "pending"
        and cand.skipped_at is not None
        and cand.assignment_parent_id is None
    )


def _can_self_triage_candidate(
    user: Optional[AppUser],
    video: SessionVideo,
    cand: SessionClipCandidate,
    owned_ids: set[int] | tuple[int, ...],
) -> bool:
    if (
        not user
        or not user.is_active
        or user.is_admin
        or not owned_ids
        or video.status != "ready"
        or video.deleted_at is not None
        or video.hidden
    ):
        return False
    if _is_skipped_candidate(cand):
        return True
    if (
        cand.triage_status == "kept"
        and cand.diver_id in owned_ids
        and (cand.sync_partner_id is None or cand.sync_partner_id in owned_ids)
    ):
        return True
    return False


def can_view_candidate(
    db: Session, user: Optional[AppUser], video: SessionVideo, cand: SessionClipCandidate
) -> bool:
    if video.status != "ready" or video.deleted_at is not None:
        return False
    if can_manage_video(user, video):
        return True
    if not user or not user.is_active or user.is_admin:
        return False
    return _can_self_triage_candidate(user, video, cand, owned_diver_ids(db, user.id))


def _manageable_video_filter(user: AppUser):
    base = [SessionVideo.status == "ready", SessionVideo.deleted_at.is_(None)]
    if not user.is_admin:
        base.append(SessionVideo.owner_user_id == user.id)
    return base


def _user_can_manage_any_video(db: Session, user: Optional[AppUser]) -> bool:
    if not user or not user.is_active:
        return False
    if user.is_admin:
        return True
    return db.query(SessionVideo.id).filter(*_manageable_video_filter(user)).limit(1).first() is not None


def _validated_span(start_raw: float, end_raw: float) -> tuple[float, float]:
    s_val = float(start_raw)
    e_val = float(end_raw)
    if not (math.isfinite(s_val) and math.isfinite(e_val)):
        raise HTTPException(422, "Clip bounds must be finite numbers")
    if s_val < 0.0 or e_val <= s_val:
        raise HTTPException(422, "Invalid clip bounds")
    span = e_val - s_val
    if span < MIN_CLIP_SPAN_S:
        raise HTTPException(422, f"Clip duration must be at least {MIN_CLIP_SPAN_S}s")
    if span > MAX_CLIP_SPAN_S:
        raise HTTPException(422, f"Clip duration cannot exceed {int(MAX_CLIP_SPAN_S)}s")
    return s_val, e_val


DEDUP_SQL_BATCH_SIZE = 100
# Every candidate satisfies end_s - start_s <= MAX_CLIP_SPAN_S (60s), so
# end_s >= sub_s - DEDUP_WINDOW_PAD_S implies start_s >= sub_s - DEDUP_START_LOOKBACK_S.
DEDUP_START_LOOKBACK_S = MAX_CLIP_SPAN_S + DEDUP_WINDOW_PAD_S
GT_STREAM_CHUNK_SIZE = 200
GT_STREAM_RUN_CHUNK_SIZE = 100
GT_EXPORT_MAX_BYTES = 2 * 1024 * 1024  # 2 MiB hard response-byte budget per export page
GT_EXPORT_MIN_BYTES = 4096
GT_EXPORT_MAX_CHUNKS = 25
ORPHAN_B2_GRACE_PERIOD = timedelta(hours=24)
ORPHAN_DELETE_CLAIM_TTL = timedelta(minutes=10)
ORPHAN_B2_RETRY_BACKOFF = timedelta(minutes=30)
MAX_ORPHAN_RECLAIM_BATCH = 20
# Local session-clip originals are a cache, not the durable copy: every cut
# is roundtrip-verified into B2 before publication, and published dives play
# from the revision-addressed B2 original. Keep a week of local playback,
# then let the verified-replica reclaimer below take the rest.
CLIP_ORIGINAL_LOCAL_TTL = timedelta(days=7)
# Verified-replica eviction: local originals older than this with a verified
# PROD B2 replica are deleted (playback falls back to B2, same bytes).
B2_BACKED_RECLAIM_GRACE = timedelta(days=3)
MAX_B2_BACKED_RECLAIM_BATCH = 100
# Staging folders without any referencing cache row (crashed uploads).
ORPHAN_FOLDER_MIN_AGE = timedelta(hours=24)
MAX_ORPHAN_FOLDER_RECLAIM_BATCH = 50
# Cap on journal entries examined per orphan-folder pass; unprocessed entries
# rotate to the back so every entry is eventually examined.
ORPHAN_FOLDER_JOURNAL_BATCH = 100
# Cap on entries walked per orphan folder: accounting and quarantine share
# one bounded rglob. Crash leftovers hold two files; anything over the cap
# is quarantined (logged, journal entry dropped, folder left for the
# operator) instead of auto-deleted.
ORPHAN_FOLDER_RGLOB_CAP = 1000
# Rotation cursor for the verified-replica reclaim scan: resumes after the
# last examined row so an ineligible head can never starve later rows; wraps
# on completion. Same pattern as the session reconciler's inbox cursor.
_reclaim_scan_after_id = 0


def _staging_journal_path() -> Path:
    from app.config import get_settings

    return Path(get_settings().media_cache_root).resolve() / "session-clips" / ".upload-journal.json"


def _staging_journal_read() -> list[str]:
    """In-flight cut staging folders (crash set). Best effort, never raises."""
    try:
        raw = _staging_journal_path().read_text()
    except OSError:
        return []
    try:
        data = json.loads(raw or "[]")
    except ValueError:
        return []
    return [n for n in data if isinstance(n, str) and n.startswith("cand-")][:1000]


def _staging_journal_write(names: list[str]) -> None:
    try:
        path = _staging_journal_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path.parent / ".upload-journal.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(names[-1000:]))
            os.replace(tmp, path)
    except OSError as exc:
        logger.warning("clip triage: staging journal write failed (%s)", type(exc).__name__)


def record_clip_staging(folder_name: str) -> None:
    """Track an in-flight cut staging folder; removed on commit or cleanup.

    Only a process crash between this call and the matching
    ``discard_clip_staging`` leaves the entry behind — exactly the orphan
    case the reclaimer handles. Never raises.
    """
    try:
        names = _staging_journal_read()
        if folder_name not in names:
            names.append(folder_name)
        _staging_journal_write(names)
    except Exception as exc:
        logger.warning("clip triage: staging journal record failed (%s)", type(exc).__name__)


def discard_clip_staging(folder_name: str) -> None:
    """Forget a staging folder: committed (DB-tracked) or cleaned up. Never raises."""
    try:
        names = _staging_journal_read()
        if folder_name in names:
            names.remove(folder_name)
            _staging_journal_write(names)
    except Exception as exc:
        logger.warning("clip triage: staging journal discard failed (%s)", type(exc).__name__)


def _group_dedup_windows(valid_items: list[tuple], order: list[int]) -> list[list[int]]:
    """Group start-sorted item indexes only while their search windows overlap.

    Each group's scan range is the union of relevant windows (never the gap between
    distant detections), so each historical row is read about once per bound family.
    """
    groups: list[list[int]] = []
    group_hi = float("-inf")
    for i in order:
        win_lo = valid_items[i][0] - DEDUP_START_LOOKBACK_S
        win_hi = valid_items[i][1] + DEDUP_WINDOW_PAD_S
        if groups and win_lo <= group_hi and len(groups[-1]) < DEDUP_SQL_BATCH_SIZE:
            groups[-1].append(i)
            group_hi = max(group_hi, win_hi)
        else:
            groups.append([i])
            group_hi = win_hi
    return groups


DEDUP_SCAN_PAGE_ROWS = 500


def _find_best_db_matches(
    db: Session,
    video_id: int,
    valid_items: list[tuple[float, float, Optional[float], Optional[str], Optional[dict[str, Any]]]],
) -> tuple[dict[int, tuple[float, int]], dict[int, SessionClipCandidate]]:
    """Page through both original and trimmed bounds in overlapping time windows.

    Each page is sorted by start time. Bisect into it for each submitted clip,
    then use the same matching rule as intra-run dedup. Keep the highest IoU
    across pages and both bound families, breaking ties by lowest candidate id.
    """
    if not valid_items:
        return {}, {}

    best_by_idx: dict[int, tuple[float, int]] = {}

    def _keep_best(idx: int, score: float, cid: int) -> None:
        current = best_by_idx.get(idx)
        if current is None or score > current[0] or (score == current[0] and cid < current[1]):
            best_by_idx[idx] = (score, cid)

    order = sorted(range(len(valid_items)), key=lambda i: (valid_items[i][0], valid_items[i][1]))
    bound_families = (
        (SessionClipCandidate.start_s, SessionClipCandidate.end_s),
        (SessionClipCandidate.trimmed_start_s, SessionClipCandidate.trimmed_end_s),
    )

    for chunk_idx in _group_dedup_windows(valid_items, order):
        lo = min(valid_items[i][0] for i in chunk_idx) - DEDUP_START_LOOKBACK_S
        hi = max(valid_items[i][1] for i in chunk_idx) + DEDUP_WINDOW_PAD_S
        end_floor = min(valid_items[i][0] for i in chunk_idx) - DEDUP_WINDOW_PAD_S

        for start_col, end_col in bound_families:
            last_key: Optional[tuple[float, int]] = None
            while True:
                page_q = db.query(SessionClipCandidate.id, start_col, end_col).filter(
                    SessionClipCandidate.session_video_id == video_id,
                    SessionClipCandidate.assignment_parent_id.is_(None),
                    start_col.is_not(None),
                    start_col >= lo,
                    start_col <= hi,
                    end_col >= end_floor,
                )
                if last_key is not None:
                    page_q = page_q.filter(
                        or_(
                            start_col > last_key[0],
                            and_(start_col == last_key[0], SessionClipCandidate.id > last_key[1]),
                        )
                    )
                page = page_q.order_by(start_col, SessionClipCandidate.id).limit(DEDUP_SCAN_PAGE_ROWS).all()
                if not page:
                    break
                starts = [row[1] for row in page]
                for idx in chunk_idx:
                    start, end = valid_items[idx][:2]
                    left = bisect.bisect_left(starts, start - DEDUP_START_LOOKBACK_S)
                    right = bisect.bisect_right(starts, end + DEDUP_WINDOW_PAD_S)
                    for cid, other_start, other_end in page[left:right]:
                        if other_end < start - DEDUP_WINDOW_PAD_S:
                            continue
                        matches, score = _intervals_match(start, end, other_start, other_end)
                        if matches:
                            _keep_best(idx, score, cid)
                if len(page) < DEDUP_SCAN_PAGE_ROWS:
                    break
                last_key = (starts[-1], page[-1][0])

    matched_ids = sorted({cid for _, cid in best_by_idx.values()})
    matched_rows: dict[int, SessionClipCandidate] = {}
    for pos in range(0, len(matched_ids), 200):
        chunk_ids = matched_ids[pos : pos + 200]
        for row in db.query(SessionClipCandidate).filter(SessionClipCandidate.id.in_(chunk_ids)).all():
            matched_rows[row.id] = row
    return best_by_idx, matched_rows


def insert_run_matches(db: Session, matches: list[SessionClipRunMatch]) -> None:
    """Insert the match log in one batch. Neither detector needs generated match ids."""
    if matches:
        db.execute(SessionClipRunMatch.__table__.insert(), [
            dict(run_id=m.run_id, candidate_id=m.candidate_id,
                 raw_start_s=m.raw_start_s, raw_end_s=m.raw_end_s,
                 confidence=m.confidence, was_new=m.was_new, overlap_iou=m.overlap_iou)
            for m in matches
        ])


def submit_clip_run(
    db: Session,
    *,
    video_id: int,
    detector_name: str,
    detector_version: str,
    candidates: list[dict[str, Any]],
    params_json: Optional[dict[str, Any]] = None,
    submitted_by: Optional[AppUser] = None,
) -> dict[str, Any]:
    """Ingest a detection run with temporal deduplication (cross-run & intra-run).

    Locks the SessionVideo row so concurrent runs never double-insert the same
    interval. Existing triaged decisions (kept / rejected / trimmed bounds) are
    always preserved. Uniform 404 prevents video-existence oracles.
    """
    if len(candidates) > MAX_CANDIDATES_PER_RUN:
        raise HTTPException(422, f"At most {MAX_CANDIDATES_PER_RUN} candidates per run")

    video = (
        db.query(SessionVideo)
        .filter(
            SessionVideo.id == video_id,
            SessionVideo.status == "ready",
            SessionVideo.deleted_at.is_(None),
        )
        .with_for_update()
        .first()
    )
    if video is None or (submitted_by is not None and not can_manage_video(submitted_by, video)):
        raise HTTPException(404, "Session video not found")

    duration_cap = float(video.duration_seconds) if video.duration_seconds else None

    # Validate & filter submitted intervals before querying the temporal window.
    valid_items: list[tuple[float, float, Optional[float], Optional[str], Optional[dict[str, Any]]]] = []
    for item in candidates:
        s_val = float(item["start_s"])
        e_val = float(item["end_s"])
        if not (math.isfinite(s_val) and math.isfinite(e_val)):
            continue
        if duration_cap is not None:
            # Drop completely out-of-range detections instead of clamping fake EOF clips.
            if s_val >= duration_cap - MIN_CLIP_SPAN_S or e_val <= 0.0:
                continue
            s_val = max(0.0, s_val)
            e_val = min(duration_cap, e_val)
        if s_val < 0.0 or e_val - s_val < MIN_CLIP_SPAN_S:
            continue
        if e_val - s_val > MAX_CLIP_SPAN_S:
            e_val = s_val + MAX_CLIP_SPAN_S
        confidence = item.get("confidence")
        conf_val = (
            float(confidence)
            if confidence is not None and math.isfinite(float(confidence))
            else None
        )
        label = (str(item["label"]).strip()[:80] or None) if item.get("label") else None
        meta = item.get("meta") if isinstance(item.get("meta"), dict) else None
        valid_items.append((round(s_val, 3), round(e_val, 3), conf_val, label, meta))

    existing_count = int(
        db.query(func.count(SessionClipCandidate.id))
        .filter(
            SessionClipCandidate.session_video_id == video.id,
            SessionClipCandidate.assignment_parent_id.is_(None),
        )
        .scalar()
        or 0
    )
    best_db_by_idx, matched_db_rows = (
        _find_best_db_matches(db, video.id, valid_items) if existing_count else ({}, {})
    )

    run = SessionClipRun(
        session_video_id=video.id,
        detector_name=detector_name.strip()[:80],
        detector_version=detector_version.strip()[:80],
        params_json=params_json,
        submitted_by_user_id=submitted_by.id if submitted_by else None,
        submitted_count=len(candidates),
        created_count=0,
        deduped_count=0,
    )
    db.add(run)
    db.flush()

    matched_in_run: dict[SessionClipCandidate, SessionClipRunMatch] = {}
    created_count = 0
    deduped_count = 0
    preserved_triaged_count = 0
    now = datetime.utcnow()

    # Maintain sorted index of newly created candidates in THIS run for intra-run dedup.
    newly_created: list[tuple[float, float, SessionClipCandidate]] = []
    newly_starts: list[float] = []
    max_new_span = MAX_CLIP_SPAN_S

    for idx, (start_s, end_s, conf_val, label, meta) in enumerate(valid_items):
        best_candidate: Optional[SessionClipCandidate] = None
        best_iou = -1.0

        db_hit = best_db_by_idx.get(idx)
        if db_hit is not None:
            best_iou, cid = db_hit
            best_candidate = matched_db_rows.get(cid)

        lo = bisect.bisect_left(newly_starts, start_s - max_new_span - DEDUP_WINDOW_PAD_S)
        hi = bisect.bisect_right(newly_starts, end_s + DEDUP_WINDOW_PAD_S)
        for _, cand_max_end, cand in newly_created[lo:hi]:
            if cand_max_end < start_s - DEDUP_WINDOW_PAD_S:
                continue
            ok_new, iou_new = _intervals_match(start_s, end_s, cand.start_s, cand.end_s)
            if ok_new and iou_new > best_iou:
                best_iou = iou_new
                best_candidate = cand

        if best_candidate is not None:
            deduped_count += 1
            if best_candidate.triage_status != "pending" or best_candidate.skipped_at is not None:
                if best_candidate not in matched_in_run:
                    preserved_triaged_count += 1
            else:
                best_candidate.latest_run_id = run.id
                if conf_val is not None and (
                    best_candidate.confidence is None or conf_val > best_candidate.confidence
                ):
                    best_candidate.confidence = conf_val
                best_candidate.updated_at = now

            prev_match = matched_in_run.get(best_candidate)
            if prev_match is None:
                match = SessionClipRunMatch(
                    run_id=run.id,
                    raw_start_s=start_s,
                    raw_end_s=end_s,
                    confidence=conf_val,
                    was_new=False,
                    overlap_iou=round(max(0.0, best_iou), 4),
                )
                matched_in_run[best_candidate] = match
            elif conf_val is not None and (
                prev_match.confidence is None or conf_val > prev_match.confidence
            ):
                prev_match.confidence = conf_val
            continue

        if existing_count + created_count >= MAX_CANDIDATES_PER_VIDEO:
            db.rollback()
            raise HTTPException(
                422,
                f"This recording already has {MAX_CANDIDATES_PER_VIDEO} clip candidates; triage or reset before adding more",
            )
        new_cand = SessionClipCandidate(
            session_video_id=video.id,
            first_run_id=run.id,
            latest_run_id=run.id,
            start_s=start_s,
            end_s=end_s,
            confidence=conf_val,
            detector_label=label,
            detector_meta=_detector_only_meta(meta),
            triage_status="pending",
            extraction_status="none",
            visibility="public",
            created_at=now,
            updated_at=now,
        )
        db.add(new_cand)
        pos = bisect.bisect_left(newly_starts, new_cand.start_s)
        newly_starts.insert(pos, new_cand.start_s)
        newly_created.insert(pos, (new_cand.start_s, new_cand.end_s, new_cand))
        max_new_span = max(max_new_span, new_cand.end_s - new_cand.start_s)
        created_count += 1
        match = SessionClipRunMatch(
            run_id=run.id,
            raw_start_s=start_s,
            raw_end_s=end_s,
            confidence=conf_val,
            was_new=True,
            overlap_iou=1.0,
        )
        matched_in_run[new_cand] = match

    # New rows have no id during intra-run dedup. Flush once, then bind
    # their matches in submission order, including any confidence upgrades.
    db.flush()
    for candidate, match in matched_in_run.items():
        match.candidate_id = candidate.id
    insert_run_matches(db, list(matched_in_run.values()))

    run.created_count = created_count
    run.deduped_count = deduped_count
    db.commit()
    db.refresh(run)

    return {
        "run_id": run.id,
        "session_video_id": video.id,
        "session_id": video.session_id,
        "detector_name": run.detector_name,
        "detector_version": run.detector_version,
        "submitted_count": run.submitted_count,
        "created_count": created_count,
        "deduped_count": deduped_count,
        "preserved_triaged_count": preserved_triaged_count,
        "created_at": run.created_at.replace(tzinfo=timezone.utc).isoformat(),
    }


def _triage_counts_for_sessions(
    db: Session,
    session_ids: list[int],
    user: Optional[AppUser],
    managed_session_ids: Optional[set[int]] = None,
) -> dict[int, dict[str, Any]]:
    """Bulk per-session triage counts for managers (one SQL aggregate query)."""
    if not session_ids or not user or not user.is_active:
        return {}
    if user.is_admin or managed_session_ids is None:
        managed_sids = list(session_ids)
    else:
        managed_sids = [int(sid) for sid in session_ids if int(sid) in managed_session_ids]
    filters = [
        SessionVideo.session_id.in_(managed_sids),
        SessionVideo.status == "ready",
        SessionVideo.deleted_at.is_(None),
    ]
    if not user.is_admin:
        filters.append(SessionVideo.owner_user_id == user.id)

    detected = SessionClipCandidate.assignment_parent_id.is_(None)
    detection_result = _detection_result()
    counts: dict[int, dict[str, Any]] = {}
    if managed_sids:
        try:
            rows = (
                db.query(
                    SessionVideo.session_id,
                    func.sum(case((_pending_assignment_clause(), 1), else_=0)),
                    func.sum(case((and_(detected, detection_result == "kept"), 1), else_=0)),
                    func.sum(case((_incomplete_clause(), 1), else_=0)),
                    func.sum(case((and_(detected, detection_result == "rejected"), 1), else_=0)),
                    func.sum(case((detected, 1), else_=0)),
                    func.sum(case((_skipped_pool_clause(), 1), else_=0)),
                )
                .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
                .filter(*filters)
                .group_by(SessionVideo.session_id)
                .all()
            )
        except (OperationalError, ProgrammingError):
            # Migration not yet applied: fail open on optional badge metadata.
            db.rollback()
            return {}

        for session_id, pending, kept, incomplete, rejected, total, skipped in rows:
            if session_id is None:
                continue
            counts[int(session_id)] = {
                "pending": int(pending or 0),
                "kept": int(kept or 0),
                "incomplete": int(incomplete or 0),
                "rejected": int(rejected or 0),
                "skipped": int(skipped or 0),
                "total": int(total or 0),
                "latest_detector": None,
                "latest_version": None,
            }

    # For non-admins with an owned diver profile, surface skipped clips (and their
    # own claimed clips) on shared sessions they do not manage so they can open
    # self-triage straight from the session card.
    if not user.is_admin:
        if managed_session_ids is not None:
            other_sids = [int(sid) for sid in session_ids if int(sid) not in managed_session_ids]
        else:
            other_sids = [int(sid) for sid in session_ids if int(sid) not in counts]
        own_ids = owned_diver_ids(db, user.id) if other_sids else ()
        if other_sids and own_ids:
            try:
                own_clause = _own_diver_clause(own_ids)
                self_rows = (
                    db.query(
                        SessionVideo.session_id,
                        func.sum(case((_skipped_pool_clause(), 1), else_=0)),
                        func.sum(case((and_(SessionClipCandidate.triage_status == "kept", own_clause), 1), else_=0)),
                        func.sum(case((and_(_incomplete_clause(), own_clause), 1), else_=0)),
                    )
                    .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
                    .filter(
                        SessionVideo.session_id.in_(other_sids),
                        SessionVideo.status == "ready",
                        SessionVideo.deleted_at.is_(None),
                        SessionVideo.hidden.is_(False),
                    )
                    .group_by(SessionVideo.session_id)
                    .all()
                )
            except (OperationalError, ProgrammingError):
                db.rollback()
                self_rows = []
            for session_id, skipped, own_kept, own_inc in self_rows:
                skipped_n = int(skipped or 0)
                kept_n = int(own_kept or 0)
                inc_n = int(own_inc or 0)
                if session_id is None or (skipped_n == 0 and kept_n == 0 and inc_n == 0):
                    continue
                counts[int(session_id)] = {
                    "pending": 0,
                    "kept": kept_n,
                    "incomplete": inc_n,
                    "rejected": 0,
                    "skipped": skipped_n,
                    "total": skipped_n + kept_n,
                    "latest_detector": None,
                    "latest_version": None,
                    "self_triage": True,
                }

    if not counts:
        return counts

    managed_count_ids = [sid for sid, entry in counts.items() if not entry.get("self_triage")]
    if not managed_count_ids:
        return counts

    # Latest run per *selected session*, ranked in SQL: one row per session in
    # `counts` (already bounded by the caller's session page), never one row
    # per video nor an IN list that grows with recordings.
    session_table = TrainingSession.__table__
    latest_run_id_subq = (
        select(SessionClipRun.id)
        .join(SessionVideo, SessionVideo.id == SessionClipRun.session_video_id)
        .where(SessionVideo.session_id == session_table.c.id, *filters)
        .order_by(SessionClipRun.created_at.desc(), SessionClipRun.id.desc())
        .limit(1)
        .correlate(session_table)
        .scalar_subquery()
    )
    latest_rows = (
        db.query(
            session_table.c.id,
            SessionClipRun.detector_name,
            SessionClipRun.detector_version,
        )
        .select_from(session_table)
        .join(SessionClipRun, SessionClipRun.id == latest_run_id_subq)
        .filter(session_table.c.id.in_(managed_count_ids))
        .all()
    )
    for sid, det_name, det_ver in latest_rows:
        entry = counts.get(int(sid))
        if entry is not None:
            entry["latest_detector"] = det_name
            entry["latest_version"] = det_ver
    return counts


MAX_SESSION_PAGE_LIMIT = 100
DEFAULT_SESSION_PAGE_LIMIT = 50


def list_triage_sessions(
    db: Session,
    user: AppUser,
    *,
    q: Optional[str] = None,
    limit: int = DEFAULT_SESSION_PAGE_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    """Bounded, paginated, searchable session selector with full-scope count."""
    if not _user_can_manage_any_video(db, user):
        return {"items": [], "total": 0, "has_more": False, "next_offset": None}

    bounded_limit = max(1, min(limit, MAX_SESSION_PAGE_LIMIT))
    bounded_offset = max(0, offset)
    filters = _manageable_video_filter(user)
    table = TrainingSession.__table__
    search_term = (q or "").strip()

    extra_filters: list[Any] = [SessionVideo.session_id.is_not(None)]
    if search_term:
        escaped = search_term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        extra_filters.append(cast(table.c.date, String).ilike(f"%{escaped}%", escape="\\"))

    total = int(
        db.query(func.count(func.distinct(SessionVideo.session_id)))
        .select_from(SessionClipCandidate)
        .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
        .join(table, table.c.id == SessionVideo.session_id)
        .filter(*filters, *extra_filters)
        .scalar()
        or 0
    )

    rows = (
        db.query(
            SessionVideo.session_id,
            table.c.date,
            table.c.calendar_occurrence_id,
            func.sum(case((_pending_assignment_clause(), 1), else_=0)),
            func.sum(case((_incomplete_clause(), 1), else_=0)),
            func.sum(
                case(
                    (SessionClipCandidate.extraction_status.in_(("queued", "claimed", "extracting")), 1),
                    else_=0,
                )
            ),
            func.sum(case((SessionClipCandidate.extraction_status == "published", 1), else_=0)),
            func.sum(case((SessionClipCandidate.triage_status == "rejected", 1), else_=0)),
        )
        .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
        .join(table, table.c.id == SessionVideo.session_id)
        .filter(*filters, *extra_filters)
        .group_by(SessionVideo.session_id, table.c.date, table.c.calendar_occurrence_id)
        .order_by(table.c.date.desc(), SessionVideo.session_id.desc())
        .offset(bounded_offset)
        .limit(bounded_limit + 1)
        .all()
    )
    has_more = len(rows) > bounded_limit
    page = rows[:bounded_limit]

    occ_ids = [r[2] for r in page if r[2] is not None]
    titles: dict[int, str] = {}
    if occ_ids:
        from app.services.session_calendar import session_titles

        titles = session_titles(db, occ_ids)

    items = [
        {
            "session_id": int(sid),
            "date": day_date.isoformat(),
            "title": titles.get(occ_id) if occ_id else None,
            "pending": int(p or 0),
            "incomplete": int(inc or 0),
            "extracting": int(ext or 0),
            "published": int(pub or 0),
            "rejected": int(rej or 0),
        }
        for sid, day_date, occ_id, p, inc, ext, pub, rej in page
    ]
    return {
        "items": items,
        "total": total,
        "has_more": has_more,
        "next_offset": (bounded_offset + bounded_limit) if has_more else None,
    }


def get_triage_summary(
    db: Session,
    user: AppUser,
    *,
    session_id: Optional[int] = None,
) -> dict[str, Any]:
    """Bounded global counts + first paginated slice of manageable sessions.

    When `session_id` is supplied by a non-manager diver who owns at least one
    profile, returns a session-scoped self-triage summary covering only skipped
    clips and that diver's own kept clips on visible recordings of that session.
    """
    manages_session = (
        _can_manage_session(db, user, session_id)
        if session_id is not None
        else _user_can_manage_any_video(db, user)
    )
    if not manages_session:
        if session_id is not None and _self_triage_session_allowed(db, user, session_id):
            own_ids = owned_diver_ids(db, user.id)
            own_clause = _own_diver_clause(own_ids)
            totals = (
                db.query(
                    func.sum(case((_skipped_pool_clause(), 1), else_=0)),
                    func.sum(case((and_(_incomplete_clause(), own_clause), 1), else_=0)),
                    func.sum(
                        case(
                            (
                                and_(
                                    SessionClipCandidate.triage_status == "kept",
                                    own_clause,
                                    SessionClipCandidate.extraction_status.in_(("queued", "claimed", "extracting")),
                                ),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    func.sum(
                        case(
                            (
                                and_(
                                    SessionClipCandidate.triage_status == "kept",
                                    own_clause,
                                    SessionClipCandidate.extraction_status == "published",
                                ),
                                1,
                            ),
                            else_=0,
                        )
                    ),
                )
                .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
                .filter(*_self_triage_video_filter(session_id))
                .one()
            )
            skipped_n = int(totals[0] or 0)
            inc_n = int(totals[1] or 0)
            ext_n = int(totals[2] or 0)
            pub_n = int(totals[3] or 0)
            table = TrainingSession.__table__
            day_row = db.execute(
                select(table.c.id, table.c.date, table.c.calendar_occurrence_id).where(table.c.id == session_id)
            ).first()
            title = None
            if day_row and day_row.calendar_occurrence_id:
                from app.services.session_calendar import session_titles

                title = session_titles(db, [day_row.calendar_occurrence_id]).get(day_row.calendar_occurrence_id)
            session_item = (
                [
                    {
                        "session_id": int(day_row.id),
                        "date": day_row.date.isoformat(),
                        "title": title,
                        "pending": skipped_n,
                        "skipped": skipped_n,
                        "incomplete": inc_n,
                        "extracting": ext_n,
                        "published": pub_n,
                        "rejected": 0,
                        "self_triage": True,
                    }
                ]
                if day_row is not None
                else []
            )
            return {
                "can_manage": False,
                "self_triage": True,
                "pending_count": skipped_n,
                "skipped_count": skipped_n,
                "incomplete_count": inc_n,
                "extracting_count": ext_n,
                "published_count": pub_n,
                "rejected_count": 0,
                "sessions": session_item,
                "sessions_total": len(session_item),
                "sessions_has_more": False,
                "sessions_next_offset": None,
            }
        return {
            "can_manage": False,
            "pending_count": 0,
            "incomplete_count": 0,
            "extracting_count": 0,
            "published_count": 0,
            "rejected_count": 0,
            "sessions": [],
            "sessions_total": 0,
            "sessions_has_more": False,
            "sessions_next_offset": None,
        }

    filters = _manageable_video_filter(user)

    # 1. Global totals in a single 1-row SQL aggregate (full scope accurate).
    totals = (
        db.query(
            func.sum(case((_pending_assignment_clause(), 1), else_=0)),
            func.sum(case((_incomplete_clause(), 1), else_=0)),
            func.sum(
                case(
                    (SessionClipCandidate.extraction_status.in_(("queued", "claimed", "extracting")), 1),
                    else_=0,
                )
            ),
            func.sum(case((SessionClipCandidate.extraction_status == "published", 1), else_=0)),
            func.sum(case((SessionClipCandidate.triage_status == "rejected", 1), else_=0)),
            func.sum(case((_skipped_pool_clause(), 1), else_=0)),
        )
        .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
        .filter(*filters)
        .one()
    )

    sessions_page = list_triage_sessions(db, user, limit=DEFAULT_SESSION_PAGE_LIMIT, offset=0)

    return {
        "can_manage": True,
        "pending_count": int(totals[0] or 0),
        "incomplete_count": int(totals[1] or 0),
        "extracting_count": int(totals[2] or 0),
        "published_count": int(totals[3] or 0),
        "rejected_count": int(totals[4] or 0),
        "skipped_count": int(totals[5] or 0),
        "sessions": sessions_page["items"],
        "sessions_total": sessions_page["total"],
        "sessions_has_more": sessions_page["has_more"],
        "sessions_next_offset": sessions_page["next_offset"],
    }


MAX_DIVER_PAGE_LIMIT = 100
DEFAULT_DIVER_PAGE_LIMIT = 50
MAX_RUNS_PAGE_LIMIT = 100
DEFAULT_RUNS_PAGE_LIMIT = 50
PUBLISHED_DETAIL_FIELDS = (
    "dive_code", "height", "platform_type", "performance", "phase1_performance", "phase2_performance", "notes",
)
PUBLISHED_EDITABLE_FIELDS = frozenset((*PUBLISHED_DETAIL_FIELDS, "partner_performance", "modifiers"))
RATING_FIELDS = frozenset({"performance", "phase1_performance", "phase2_performance", "partner_performance"})
DIVER_SCOPED_UPDATE_FIELDS = frozenset(
    {
        "dive_code",
        "height",
        "platform_type",
        "sync_partner_id",
        "additional_diver_ids",
        "performance",
        "phase1_performance",
        "phase2_performance",
        "partner_performance",
        "modifiers",
        "notes",
        "visibility",
        "confirm_publish",
    }
)


_NAME_ACCENTS = "àâäçéèêëîïôöùûüÿáãåíñóõú"
_NAME_BASES = "aaaceeeeiioouuuyaaainoou"


def _sqlite_name_pattern(text: str) -> str:
    def pattern_char(char: str) -> str:
        if char in "[*?":
            return f"[{char}]"
        accented = "".join(a for a, base in zip(_NAME_ACCENTS, _NAME_BASES) if base == char)
        letters = char + accented
        uppercase = letters.upper()
        return f"[{letters}{uppercase}]" if letters != uppercase and len(letters) == len(uppercase) else char

    return "".join(pattern_char(char) for char in text)


def _search_words(q: str) -> list[str]:
    decomposed = unicodedata.normalize("NFD", q.casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).split()[:8]


def create_triage_diver(db: Session, user: AppUser, name: str) -> dict[str, Any]:
    if not user.is_admin or not _user_can_manage_any_video(db, user):
        raise HTTPException(403, "Only an admin can create a diver for triage")
    name = display_name(name)
    canonical = canonicalize_name(name)
    if not canonical or len(canonical) > 100:
        raise HTTPException(422, "Enter a diver name of up to 100 characters")

    def matching_rows():
        return (
            db.query(Diver.id, Diver.display_name, Diver.active)
            .filter(or_(
                Diver.canonical_name == canonical,
                func.lower(Diver.display_name) == name.lower(),
                exists().where(
                    DiverAlias.diver_id == Diver.id,
                    DiverAlias.canonical_alias == canonical,
                ),
            ))
            .limit(2)
            .all()
        )

    with unscoped_reads(db):
        matches = matching_rows()
        if not matches:
            try:
                with db.begin_nested():
                    diver = Diver(display_name=name, canonical_name=canonical)
                    db.add(diver)
                    db.flush()
                    diver_id = diver.id
            except IntegrityError:
                matches = matching_rows()
                if not matches:
                    raise
        if matches:
            if len(matches) != 1 or not matches[0].active:
                raise HTTPException(409, "This diver name already exists or is ambiguous")
            diver_id, name, _ = matches[0]
        own = diver_id in owned_diver_ids(db, user.id)
        has_account = db.query(exists().where(
            UserDiverAccess.diver_id == diver_id, UserDiverAccess.access_kind == "OWNER",
        )).scalar()
        db.commit()
    return {"id": diver_id, "display_name": name, "is_own": own, "has_account": bool(has_account), "suggested": True}


def list_triage_divers(
    db: Session,
    user: AppUser,
    *,
    authorized_session_ids: Optional[list[int]] = None,
    q: Optional[str] = None,
    limit: int = DEFAULT_DIVER_PAGE_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    """Bounded, searchable, paginated diver selector (admins: full roster; owners: own divers)."""
    if not _user_can_manage_any_video(db, user) and not authorized_session_ids:
        return {"items": [], "total": 0, "has_more": False, "next_offset": None}

    bounded_limit = max(1, min(limit, MAX_DIVER_PAGE_LIMIT))
    bounded_offset = max(0, offset)
    words = _search_words(q or "")
    own_ids = set(owned_diver_ids(db, user.id))
    sqlite = db.get_bind().dialect.name == "sqlite"

    def search_name(column):
        return func.lower(func.translate(column, _NAME_ACCENTS + _NAME_ACCENTS.upper(), _NAME_BASES * 2))

    def contains_word(column, word):
        if sqlite:
            return column.bool_op("GLOB")(f"*{_sqlite_name_pattern(word)}*")
        return search_name(column).contains(word, autoescape=True)

    def _search_filter(query):
        for word in words:
            query = query.filter(or_(
                contains_word(Diver.display_name, word),
                exists().where(
                    DiverAlias.diver_id == Diver.id,
                    contains_word(DiverAlias.alias, word),
                ),
            ))
        return query

    name_order = []
    if words:
        phrase = " ".join(words)
        if sqlite:
            pattern = _sqlite_name_pattern(phrase)
            exact = Diver.display_name.bool_op("GLOB")(pattern)
            prefix = Diver.display_name.bool_op("GLOB")(f"{pattern}*")
        else:
            name = search_name(Diver.display_name)
            exact = name == phrase
            prefix = name.startswith(phrase, autoescape=True)
        name_order.append(case((exact, 0), (prefix, 1), else_=2))

    if not user.is_admin:
        if not own_ids:
            return {"items": [], "total": 0, "has_more": False, "next_offset": None}
        with unscoped_reads(db):
            base_q = _search_filter(db.query(Diver).filter(Diver.id.in_(own_ids), Diver.active.is_(True)))
            total = int(base_q.count() or 0)
            rows = (
                base_q.order_by(*name_order, Diver.display_name.asc(), Diver.id.asc())
                .offset(bounded_offset)
                .limit(bounded_limit + 1)
                .all()
            )
        has_more = len(rows) > bounded_limit
        page = rows[:bounded_limit]
        return {
            "items": [
                {
                    "id": d.id,
                    "display_name": d.display_name,
                    "is_own": True,
                    "has_account": True,
                    "suggested": True,
                }
                for d in page
            ],
            "total": total,
            "has_more": has_more,
            "next_offset": (bounded_offset + bounded_limit) if has_more else None,
        }

    suggested_ids: list[int] = []
    with unscoped_reads(db):
        sess_ids = [] if words else list(authorized_session_ids or [])
        if sess_ids:
            table = TrainingSession.__table__
            occ_ids = [
                r[0]
                for r in db.execute(
                    select(table.c.calendar_occurrence_id).where(
                        table.c.id.in_(sess_ids),
                        table.c.calendar_occurrence_id.is_not(None),
                    )
                ).all()
                if r[0] is not None
            ]
            if occ_ids:
                try:
                    from app.models.calendar import (
                        Calendar,
                        CalendarEvent,
                        EventOccurrence,
                        TrainingGroupMembership,
                    )

                    group_ids = [
                        r[0]
                        for r in db.query(Calendar.training_group_id)
                        .join(CalendarEvent, CalendarEvent.calendar_id == Calendar.id)
                        .join(EventOccurrence, EventOccurrence.event_id == CalendarEvent.id)
                        .filter(
                            EventOccurrence.id.in_(occ_ids),
                            Calendar.training_group_id.is_not(None),
                        )
                        .distinct()
                        .limit(50)
                        .all()
                    ]
                    if group_ids:
                        member_user_ids = [
                            r[0]
                            for r in db.query(TrainingGroupMembership.user_id)
                            .filter(
                                TrainingGroupMembership.group_id.in_(group_ids),
                                TrainingGroupMembership.effective_to.is_(None),
                            )
                            .distinct()
                            .limit(100)
                            .all()
                        ]
                        if member_user_ids:
                            group_divers = [
                                r[0]
                                for r in db.query(UserDiverAccess.diver_id)
                                .filter(
                                    UserDiverAccess.user_id.in_(member_user_ids),
                                    UserDiverAccess.access_kind == "OWNER",
                                )
                                .distinct()
                                .limit(100)
                                .all()
                            ]
                            suggested_ids.extend(group_divers)
                except (OperationalError, ProgrammingError):
                    pass

            recent_assigned = [
                r[0]
                for r in db.query(SessionClipCandidate.diver_id)
                .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
                .filter(
                    SessionVideo.session_id.in_(sess_ids),
                    SessionClipCandidate.diver_id.is_not(None),
                )
                .distinct()
                .limit(50)
                .all()
            ]
            suggested_ids.extend(recent_assigned)

        for own_id in own_ids:
            if own_id not in suggested_ids:
                suggested_ids.insert(0, own_id)

        suggested_set = set(suggested_ids)
        base_q = _search_filter(db.query(Diver).filter(Diver.active.is_(True)))
        total = int(base_q.count() or 0)
        own_rank = case((Diver.id.in_(own_ids), 0), else_=1) if own_ids else literal(1)
        sugg_rank = case((Diver.id.in_(suggested_set), 0), else_=1) if suggested_set else literal(1)
        rows = (
            base_q.order_by(
                *name_order,
                own_rank,
                sugg_rank,
                func.lower(Diver.display_name).asc(),
                Diver.id.asc(),
            )
            .offset(bounded_offset)
            .limit(bounded_limit + 1)
            .all()
        )
        has_more = len(rows) > bounded_limit
        page = rows[:bounded_limit]
        page_diver_ids = [d.id for d in page]
        owner_links = (
            {
                r[0]
                for r in db.query(UserDiverAccess.diver_id)
                .filter(
                    UserDiverAccess.diver_id.in_(page_diver_ids),
                    UserDiverAccess.access_kind == "OWNER",
                )
                .distinct()
                .all()
            }
            if page_diver_ids
            else set()
        )

    return {
        "items": [
            {
                "id": d.id,
                "display_name": d.display_name,
                "is_own": d.id in own_ids,
                "has_account": d.id in owner_links,
                "suggested": d.id in suggested_set,
            }
            for d in page
        ],
        "total": total,
        "has_more": has_more,
        "next_offset": (bounded_offset + bounded_limit) if has_more else None,
    }


def _suggested_and_all_divers(
    db: Session,
    user: AppUser,
    authorized_session_ids: list[int],
) -> dict[str, Any]:
    return list_triage_divers(
        db,
        user,
        authorized_session_ids=authorized_session_ids,
        limit=DEFAULT_DIVER_PAGE_LIMIT,
        offset=0,
    )


def _detection_time_s(cand: SessionClipCandidate) -> Optional[float]:
    """Point timestamp the detector fired at (from detector_meta), clamped to the raw window."""
    meta = cand.detector_meta
    if not isinstance(meta, dict):
        return None
    for key in ("t_s", "event_time_s", "time_s", "t"):
        raw = meta.get(key)
        if isinstance(raw, bool) or not isinstance(raw, (int, float)):
            continue
        val = float(raw)
        if math.isfinite(val) and cand.start_s <= val <= cand.end_s:
            return round(val, 3)
    return None


def serialize_candidate(
    cand: SessionClipCandidate,
    *,
    video: SessionVideo,
    session_date: Optional[str],
    session_title: Optional[str],
    diver_name: Optional[str],
    run_info: Optional[tuple[str, str]],
    mask_diver: bool = False,
    sync_partner_name: Optional[str] = None,
) -> dict[str, Any]:
    rotation_key, rotation_offset = _rotation_timeline(video)
    return {
        "id": cand.id,
        "session_video_id": cand.session_video_id,
        "session_id": video.session_id,
        "session_date": session_date,
        "session_title": session_title,
        "video_filename": PurePosixPath(video.object_key).name,
        "video_duration_seconds": video.duration_seconds,
        "video_codec_string": video.codec_string,
        "video_audio_codec_string": video.audio_codec_string,
        "video_color_transfer": video.color_transfer,
        "video_play_url": f"/api/v1/session-videos/{video.id}/play",
        "video_download_url": f"/api/v1/session-videos/{video.id}/download",
        "video_poster_url": f"/api/v1/session-videos/{video.id}/images/poster",
        "start_s": cand.start_s,
        "end_s": cand.end_s,
        "rotation_key": rotation_key,
        "rotation_t": rotation_offset + float(cand.start_s),
        "trimmed_start_s": cand.trimmed_start_s,
        "trimmed_end_s": cand.trimmed_end_s,
        "effective_start_s": cand.effective_start_s,
        "effective_end_s": cand.effective_end_s,
        "duration_s": round(max(0.0, cand.effective_end_s - cand.effective_start_s), 2),
        "detection_s": _detection_time_s(cand),
        **clip_previews.preview_fields(cand),
        "confidence": cand.confidence,
        "detector_label": cand.detector_label,
        "detector_name": run_info[0] if run_info else None,
        "detector_version": run_info[1] if run_info else None,
        "triage_status": cand.triage_status,
        "reject_reason": cand.reject_reason,
        "skipped_at": cand.skipped_at.replace(tzinfo=timezone.utc).isoformat() if cand.skipped_at else None,
        "diver_id": None if mask_diver else cand.diver_id,
        "diver_name": None if mask_diver else diver_name,
        "sync_partner_id": None if mask_diver or sync_partner_name is None else cand.sync_partner_id,
        "sync_partner_name": None if mask_diver else sync_partner_name,
        "dive_code": None if mask_diver else cand.dive_code,
        "height": None if mask_diver else cand.height,
        "platform_type": None if mask_diver or not cand.height else (
            cand.platform_type or DiveCodeParser.HEIGHT_PLATFORM_MAPPING.get(cand.height, "platform")
        ),
        "performance": None if mask_diver else cand.performance,
        "phase1_performance": None if mask_diver else cand.phase1_performance,
        "phase2_performance": None if mask_diver else cand.phase2_performance,
        "partner_performance": None if mask_diver else _candidate_partner_rating(cand),
        "modifiers": [] if mask_diver else _candidate_modifiers(cand),
        "notes": None if mask_diver else cand.notes,
        "visibility": "private" if mask_diver else cand.visibility,
        "metadata_complete": False if mask_diver else is_metadata_complete(cand),
        "auto_assigned": False if mask_diver else candidate_auto_assigned(cand),
        "publish_requested": False
        if mask_diver
        else bool(
            cand.publish_requested_at is not None and cand.publish_requested_by_user_id is not None
        ),
        "extraction_status": cand.extraction_status,
        "extraction_error": cand.extraction_error,
        "cut_revision": cand.cut_revision,
        "dive_id": None if mask_diver else cand.dive_id,
        "published_at": None
        if mask_diver
        else (cand.published_at.replace(tzinfo=timezone.utc).isoformat() if cand.published_at else None),
        "updated_at": cand.updated_at.replace(tzinfo=timezone.utc).isoformat() if cand.updated_at else None,
    }


def _encode_queue_cursor(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_queue_cursor(token: str, expected_tab: str) -> dict[str, Any]:
    def _reject_constant(_val: str):
        raise ValueError("non-finite JSON constant")

    try:
        padded = token + ("=" * ((4 - len(token) % 4) % 4))
        data = json.loads(
            base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"),
            parse_constant=_reject_constant,
        )
        if not isinstance(data, dict) or data.get("t") != expected_tab:
            raise ValueError("tab mismatch")
        return data
    except Exception as exc:
        raise HTTPException(422, "Invalid pagination cursor") from exc


def _parse_cursor_int(val: Any) -> int:
    if isinstance(val, bool) or not isinstance(val, int):
        raise HTTPException(422, "Invalid pagination cursor")
    return val


def _parse_cursor_float(val: Any) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise HTTPException(422, "Invalid pagination cursor")
    fval = float(val)
    if not math.isfinite(fval):
        raise HTTPException(422, "Invalid pagination cursor")
    return fval


def _parse_cursor_dt(val: Any) -> datetime:
    if not isinstance(val, str):
        raise HTTPException(422, "Invalid pagination cursor")
    try:
        return datetime.fromisoformat(val).replace(tzinfo=None)
    except ValueError as exc:
        raise HTTPException(422, "Invalid pagination cursor") from exc


def _keyset_after_clause(terms: list[tuple[Any, str, Any]]):
    """Build exact lexicographic keyset WHERE clause for non-null sort terms.

    Each term is `(sql_expr, 'asc' | 'desc' | 'eq', cursor_value)`.
    `'eq'` pins an already-saturated component (e.g. null-sentinel == 1) without
    emitting an impossible comparison branch.
    """
    branches = []
    eq_prefix = []
    for expr, direction, val in terms:
        if direction != "eq":
            cmp_expr = (expr > val) if direction == "asc" else (expr < val)
            branches.append(and_(*eq_prefix, cmp_expr) if eq_prefix else cmp_expr)
        eq_prefix.append(expr == val)
    return or_(*branches)


ROTATION_WINDOW_S = 900.0
ROTATION_MAX_CLIPS = 1000
_EPOCH = datetime(1970, 1, 1)


def _rotation_timeline(video: SessionVideo) -> tuple[str, float]:
    """Shared clock for one session's videos, so a diving rotation spans recordings."""
    if video.recorded_at is not None and video.session_id is not None:
        return f"s{video.session_id}", (video.recorded_at.replace(tzinfo=None) - _EPOCH).total_seconds()
    return f"v{video.id}", 0.0


def _rotation_context(
    db: Session,
    user: AppUser,
    page: list[SessionClipCandidate],
    videos_by_id: dict[int, SessionVideo],
    visible_diver_ids: Optional[tuple[int, ...]],
) -> list[dict[str, Any]]:
    """Who dived when around the page's clips, grouped by the original clip.

    Divers take turns, so the clip's diver is usually the one who has been out for about one
    round. Only assigned, non-rejected clips within ROTATION_WINDOW_S of the page count.
    """
    spans: dict[str, list[float]] = {}
    for cand in page:
        key, offset = _rotation_timeline(videos_by_id[cand.session_video_id])
        at = offset + float(cand.start_s)
        span = spans.setdefault(key, [math.inf, -math.inf])
        span[0] = min(span[0], at)
        span[1] = max(span[1], at)
    if not spans:
        return []

    session_ids = [int(key[1:]) for key in spans if key.startswith("s")]
    video_ids = [int(key[1:]) for key in spans if key.startswith("v")]
    scopes = []
    if session_ids:
        scopes.append(and_(SessionVideo.session_id.in_(session_ids), SessionVideo.recorded_at.is_not(None)))
    if video_ids:
        scopes.append(SessionVideo.id.in_(video_ids))
    timeline_videos = (
        db.query(SessionVideo).filter(*_manageable_video_filter(user), or_(*scopes)).limit(200).all()
    )
    clauses = []
    video_clock: dict[int, tuple[str, float]] = {}
    for video in timeline_videos:
        key, offset = _rotation_timeline(video)
        if key not in spans:
            continue
        video_clock[video.id] = (key, offset)
        low, high = spans[key]
        clauses.append(and_(
            SessionClipCandidate.session_video_id == video.id,
            SessionClipCandidate.start_s >= low - ROTATION_WINDOW_S - offset,
            SessionClipCandidate.start_s <= high + ROTATION_WINDOW_S - offset,
        ))
    if not clauses:
        return []
    eligible_assignments = [
        SessionClipCandidate.diver_id.is_not(None),
        SessionClipCandidate.triage_status != "rejected",
    ]
    if visible_diver_ids is not None:
        eligible_assignments.append(or_(
            SessionClipCandidate.diver_id.in_(visible_diver_ids),
            SessionClipCandidate.sync_partner_id.in_(visible_diver_ids),
        ))

    root_id = func.coalesce(SessionClipCandidate.assignment_parent_id, SessionClipCandidate.id)
    latest_assignment_id = func.max(SessionClipCandidate.id)
    selected_clips = (
        db.query(root_id.label("id"), latest_assignment_id.label("latest_assignment_id"))
        .filter(or_(*clauses), *eligible_assignments)
        .group_by(root_id)
        .order_by(latest_assignment_id.desc())
        .limit(ROTATION_MAX_CLIPS)
        .subquery()
    )
    root = aliased(SessionClipCandidate)
    # Each selected clip has at most MAX_ASSIGNED_DIVERS assignment rows. Use
    # the original clip's clock even when only a child assignment is visible.
    rows = (
        db.query(
            root.id.label("id"),
            root.session_video_id,
            root.start_s,
            SessionClipCandidate.diver_id,
            SessionClipCandidate.sync_partner_id,
        )
        .select_from(selected_clips)
        .join(root, and_(root.id == selected_clips.c.id, root.session_video_id.in_(video_clock)))
        .join(SessionClipCandidate, and_(
            SessionClipCandidate.session_video_id == root.session_video_id,
            or_(SessionClipCandidate.id == root.id, SessionClipCandidate.assignment_parent_id == root.id),
        ))
        .filter(*eligible_assignments)
        .order_by(selected_clips.c.latest_assignment_id.desc(), SessionClipCandidate.id)
        .all()
    )
    entries: dict[int, dict[str, Any]] = {}
    for row in rows:
        key, offset = video_clock[row.session_video_id]
        entry = entries.setdefault(
            row.id,
            {"id": row.id, "key": key, "t": round(offset + float(row.start_s), 2), "diver_ids": []},
        )
        for diver_id in (row.diver_id, row.sync_partner_id):
            if (
                diver_id is not None
                and (visible_diver_ids is None or diver_id in visible_diver_ids)
                and diver_id not in entry["diver_ids"]
            ):
                entry["diver_ids"].append(diver_id)
    return list(entries.values())


def list_triage_candidates(
    db: Session,
    user: AppUser,
    *,
    tab: str = "pending",
    session_id: Optional[int] = None,
    session_video_id: Optional[int] = None,
    limit: int = DEFAULT_PAGE_LIMIT,
    offset: int = 0,
    exclude_ids: Optional[list[int]] = None,
    cursor: Optional[str] = None,
    diver_id: Optional[int] = None,
    chronological: bool = False,
    group_by_diver: bool = False,
) -> dict[str, Any]:
    """Bounded triage queue with keyset cursor pagination and zero leakage to non-managers."""
    self_triage = False
    manages_scope = (
        _can_manage_session(db, user, session_id)
        if session_id is not None
        else _user_can_manage_any_video(db, user)
    )
    if not manages_scope:
        if session_id is not None and _self_triage_session_allowed(db, user, session_id):
            self_triage = True
        else:
            return {
                "items": [],
                "has_more": False,
                "next_offset": None,
                "next_cursor": None,
                "divers": [],
                "divers_total": 0,
                "divers_has_more": False,
                "rotation": [],
            }

    bounded_limit = max(1, min(limit, MAX_PAGE_LIMIT))
    bounded_offset = max(0, offset)
    bounded_exclude = [int(i) for i in (exclude_ids or []) if int(i) > 0][:100]
    filters = _self_triage_video_filter(session_id) if self_triage else _manageable_video_filter(user)
    if session_id is not None and not self_triage:
        filters.append(SessionVideo.session_id == session_id)
    if session_video_id is not None:
        filters.append(SessionVideo.id == session_video_id)
    if bounded_exclude:
        filters.append(SessionClipCandidate.id.notin_(bounded_exclude))
    visible_diver_ids = None if user.is_admin else owned_diver_ids(db, user.id)
    grouped = tab == "incomplete" and group_by_diver
    review_queue = tab == "incomplete" and (grouped or chronological)
    if diver_id is not None:
        if visible_diver_ids is not None and diver_id not in visible_diver_ids:
            raise HTTPException(404, "Diver not found")
        filters.append(or_(
            SessionClipCandidate.diver_id == diver_id,
            SessionClipCandidate.sync_partner_id == diver_id,
        ))
    if review_queue:
        filters.append(SessionClipCandidate.diver_id.is_not(None))
    if (review_queue or diver_id is not None) and visible_diver_ids is not None:
        filters.extend([
            SessionClipCandidate.diver_id.in_(visible_diver_ids),
            or_(
                SessionClipCandidate.sync_partner_id.is_(None),
                SessionClipCandidate.sync_partner_id.in_(visible_diver_ids),
            ),
        ])

    query = (
        db.query(SessionClipCandidate)
        .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
        .filter(*filters)
    )

    rec_is_null_expr = case((SessionVideo.recorded_at.is_(None), 1), else_=0)

    sort_by_recording = chronological or grouped
    cursor_tab = "incomplete-by-diver" if grouped else "incomplete-chronological" if tab == "incomplete" and chronological else tab
    if diver_id is not None:
        cursor_tab = f"{cursor_tab}:{diver_id}"
    cursor_data = _decode_queue_cursor(cursor, cursor_tab) if cursor else None
    if self_triage:
        own_clause = _own_diver_clause(visible_diver_ids or ())
        if tab == "incomplete":
            query = query.filter(_incomplete_clause(), own_clause)
        elif tab == "pending":
            query = query.filter(_skipped_pool_clause())
        elif tab == "recent":
            query = query.filter(SessionClipCandidate.triage_status == "kept", own_clause)
        else:
            query = query.filter(or_(_skipped_pool_clause(), and_(SessionClipCandidate.triage_status == "kept", own_clause)))
    else:
        if tab == "incomplete":
            query = query.filter(_incomplete_clause())

        if tab == "pending":
            query = query.filter(_pending_assignment_clause())

        if tab == "recent":
            query = query.filter(~_pending_assignment_clause())

    # Exact size of the Assign/Details queue scope (tab + session + diver) for
    # the progress bar, counted once on the first page only.
    first_page = cursor_data is None and not offset
    scope_total = int(query.count()) if tab in ("pending", "incomplete") and first_page else None

    if tab == "recent" or (tab == "incomplete" and not sort_by_recording):
        if cursor_data is not None:
            try:
                u_dt = _parse_cursor_dt(cursor_data.get("u"))
                cid_val = _parse_cursor_int(cursor_data["id"])
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise HTTPException(422, "Invalid pagination cursor") from exc
            query = query.filter(
                _keyset_after_clause(
                    [
                        (SessionClipCandidate.updated_at, "desc", u_dt),
                        (SessionClipCandidate.id, "desc", cid_val),
                    ]
                )
            )
        query = query.order_by(SessionClipCandidate.updated_at.desc(), SessionClipCandidate.id.desc())
    else:
        if cursor_data is not None:
            try:
                rn_flag = _parse_cursor_int(cursor_data["rn"])
                vid_val = _parse_cursor_int(cursor_data["vid"])
                start_val = _parse_cursor_float(cursor_data["s"])
                cid_val = _parse_cursor_int(cursor_data["id"])
                group_val = _parse_cursor_int(cursor_data["d"]) if grouped else None
                if rn_flag not in (0, 1):
                    raise ValueError("invalid bounds")
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise HTTPException(422, "Invalid pagination cursor") from exc
            terms = [(SessionClipCandidate.diver_id, "asc", group_val)] if grouped else []
            terms.append((rec_is_null_expr, "asc" if rn_flag == 0 else "eq", rn_flag))
            if rn_flag == 0:
                terms.append((SessionVideo.recorded_at, "desc", _parse_cursor_dt(cursor_data.get("ra"))))
            terms.extend(
                [
                    (SessionClipCandidate.session_video_id, "desc", vid_val),
                    (SessionClipCandidate.start_s, "asc", start_val),
                    (SessionClipCandidate.id, "asc", cid_val),
                ]
            )
            query = query.filter(_keyset_after_clause(terms))
        query = query.order_by(
            *([SessionClipCandidate.diver_id.asc()] if grouped else []),
            rec_is_null_expr.asc(),
            SessionVideo.recorded_at.desc(),
            SessionClipCandidate.session_video_id.desc(),
            SessionClipCandidate.start_s.asc(),
            SessionClipCandidate.id.asc(),
        )

    effective_offset = 0 if cursor_data is not None else bounded_offset
    rows = query.offset(effective_offset).limit(bounded_limit + 1).all()
    has_more = len(rows) > bounded_limit
    page = rows[:bounded_limit]

    video_ids = list({c.session_video_id for c in page})
    videos_by_id = (
        {
            v.id: v
            for v in db.query(SessionVideo).filter(SessionVideo.id.in_(video_ids)).all()
        }
        if video_ids
        else {}
    )
    # Derive suggested-diver scope strictly from authorized videos (never raw caller session_id).
    authorized_sess_ids = list({v.session_id for v in videos_by_id.values() if v.session_id is not None})

    days: dict[int, Any] = {}
    titles: dict[int, str] = {}
    if authorized_sess_ids:
        table = TrainingSession.__table__
        days = {
            d.id: d
            for d in db.execute(
                select(table.c.id, table.c.date, table.c.calendar_occurrence_id).where(
                    table.c.id.in_(authorized_sess_ids)
                )
            ).all()
        }
        from app.services.session_calendar import session_titles

        titles = session_titles(
            db, [d.calendar_occurrence_id for d in days.values() if d.calendar_occurrence_id]
        )

    run_ids = list({c.latest_run_id or c.first_run_id for c in page if (c.latest_run_id or c.first_run_id)})
    runs_by_id = (
        {
            r.id: (r.detector_name, r.detector_version)
            for r in db.query(SessionClipRun.id, SessionClipRun.detector_name, SessionClipRun.detector_version)
            .filter(SessionClipRun.id.in_(run_ids))
            .all()
        }
        if run_ids
        else {}
    )

    diver_ids = [
        did
        for did in {did for c in page for did in (c.diver_id, c.sync_partner_id)}
        if did is not None and (visible_diver_ids is None or did in visible_diver_ids)
    ]
    with unscoped_reads(db):
        divers_by_id = (
            {
                d.id: d.display_name
                for d in db.query(Diver.id, Diver.display_name).filter(Diver.id.in_(diver_ids)).all()
            }
            if diver_ids
            else {}
        )

    rotation = (
        _rotation_context(db, user, page, videos_by_id, visible_diver_ids)
        if tab == "pending" and not self_triage
        else []
    )
    items = []
    for cand in page:
        video = videos_by_id[cand.session_video_id]
        day = days.get(video.session_id) if video.session_id is not None else None
        mask_diver = visible_diver_ids is not None and any(
            did is not None and did not in visible_diver_ids
            for did in (cand.diver_id, cand.sync_partner_id)
        )
        items.append(
            serialize_candidate(
                cand,
                video=video,
                session_date=day.date.isoformat() if day else (video.recorded_date.isoformat() if video.recorded_date else None),
                session_title=titles.get(day.calendar_occurrence_id) if day else None,
                diver_name=divers_by_id.get(cand.diver_id) if cand.diver_id is not None else None,
                run_info=runs_by_id.get(cand.latest_run_id or cand.first_run_id),
                mask_diver=mask_diver,
                sync_partner_name=divers_by_id.get(cand.sync_partner_id),
            )
        )

    next_cursor: Optional[str] = None
    if has_more and page:
        last_cand = page[-1]
        last_video = videos_by_id[last_cand.session_video_id]
        if tab == "recent" or (tab == "incomplete" and not sort_by_recording):
            next_cursor = _encode_queue_cursor(
                {
                    "t": cursor_tab,
                    "u": (last_cand.updated_at or last_cand.created_at or datetime.utcnow()).isoformat(),
                    "id": last_cand.id,
                }
            )
        else:
            next_cursor = _encode_queue_cursor(
                {
                    "t": cursor_tab,
                    **({"d": last_cand.diver_id} if grouped else {}),
                    "rn": 0 if last_video.recorded_at is not None else 1,
                    "ra": last_video.recorded_at.isoformat() if last_video.recorded_at else None,
                    "vid": last_cand.session_video_id,
                    "s": float(last_cand.start_s),
                    "id": last_cand.id,
                }
            )

    divers_page = _suggested_and_all_divers(db, user, authorized_sess_ids)
    return {
        "items": items,
        "total": scope_total,
        "has_more": has_more,
        "next_offset": (effective_offset + bounded_limit) if has_more else None,
        "next_cursor": next_cursor,
        "divers": divers_page["items"],
        "divers_total": divers_page["total"],
        "divers_has_more": divers_page["has_more"],
        "rotation": rotation,
    }


MAX_TRIAGE_EVENTS_PER_BATCH = 100
MAX_TRIAGE_EVENT_DATA_BYTES = 2048
_EVENT_CLOCK_SKEW = timedelta(days=2)


def review_pace(db: Session, user: AppUser) -> dict[str, dict[str, float]]:
    """Seconds per decision by tab and device from the reviewer's recent activity."""
    if not _user_can_manage_any_video(db, user):
        raise HTTPException(403, "Only clip managers can access review pace")
    try:
        # Walk the user/time index and cap the events before reading JSON.
        rows = (
            db.query(ClipTriageEvent.event, ClipTriageEvent.data)
            .filter(ClipTriageEvent.user_id == user.id)
            .order_by(ClipTriageEvent.occurred_at.desc())
            .limit(600)
            .all()
        )
    except (OperationalError, ProgrammingError):
        # Older installations may have no telemetry table.
        db.rollback()
        return {}

    actions = {"pending": {"assign", "skip", "reject"}, "incomplete": {"publish", "save_draft", "reject"}}
    samples: dict[tuple[str, str], list[float]] = {}
    for event, data in rows:
        if event != "decision" or not isinstance(data, dict):
            continue
        tab, mobile, action, ms = (data.get(key) for key in ("tab", "mobile", "action", "ms"))
        if tab not in ("pending", "incomplete") or type(mobile) is not bool:
            continue
        if not isinstance(action, str) or action not in actions[tab]:
            continue
        if type(ms) not in (int, float) or not 400 <= ms <= 90_000:
            continue
        device = "mobile" if mobile else "desktop"
        samples.setdefault((tab, device), []).append(ms / 1000)
    pace: dict[str, dict[str, float]] = {}
    for (tab, device), times in samples.items():
        if len(times) >= 8:
            pace.setdefault(tab, {})[device] = round(median(times), 1)
    return pace


def record_triage_events(db: Session, user: AppUser, client_session: str, events: list[dict[str, Any]]) -> None:
    """Store reviewer actions; retried batches are idempotent on (client_session, seq)."""
    if not _user_can_manage_any_video(db, user):
        raise HTTPException(403, "Only clip managers record triage events")
    now = datetime.utcnow()
    rows = []
    for event in events[:MAX_TRIAGE_EVENTS_PER_BATCH]:
        data = event.get("data")
        if data is not None and len(json.dumps(data, separators=(",", ":"))) > MAX_TRIAGE_EVENT_DATA_BYTES:
            data = {"truncated": True}
        try:
            occurred = datetime.utcfromtimestamp(event["at"] / 1000)
        except (OverflowError, OSError, ValueError):
            occurred = now
        # A wrong device clock must not scatter events across the timeline.
        if abs(occurred - now) > _EVENT_CLOCK_SKEW:
            occurred = now
        rows.append({
            "user_id": user.id, "client_session": client_session, "seq": event["seq"], "event": event["event"],
            "candidate_id": event.get("candidate_id"), "session_id": event.get("session_id"),
            "data": data, "occurred_at": occurred, "received_at": now,
        })
    if not rows:
        return
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    else:
        from sqlalchemy.dialects.sqlite import insert as dialect_insert
    try:
        db.execute(dialect_insert(ClipTriageEvent).values(rows).on_conflict_do_nothing(
            index_elements=["client_session", "seq"],
        ))
        db.commit()
    except (OperationalError, ProgrammingError):
        # Before add_clip_triage_events.sql is applied, telemetry is dropped and triage keeps working.
        db.rollback()
        logger.warning("clip_triage_events table missing; triage telemetry dropped")


def _published_dive_for_edit(
    db: Session, user: AppUser, cand: SessionClipCandidate, *, lock: bool = False,
) -> Optional[Dive]:
    query = db.query(Dive).filter_by(id=cand.dive_id, diver_id=cand.diver_id)
    if lock:
        query = query.populate_existing().with_for_update()
    dive = query.first()
    if dive is not None and can_manage_dive(db, user, dive):
        return dive
    if not user.is_admin:
        return None

    # The depositor can correct their own triage while the diver has no owner.
    # Once claimed, the regular dive permissions apply.
    has_owner = exists().where(and_(
        UserDiverAccess.diver_id == Dive.diver_id,
        UserDiverAccess.access_kind == "OWNER",
    ))
    with unscoped_reads(db):
        return query.filter_by(deposited_by_user_id=user.id).filter(~has_owner).first()


def ready_triage_previews(db: Session, user: AppUser, ids: list[int]) -> list[dict[str, Any]]:
    """One authorized read for the player window, without the queue or diver metadata."""
    if not user.is_active:
        return []
    candidate = SessionClipCandidate
    own_ids = None if user.is_admin else owned_diver_ids(db, user.id)
    query = (
        db.query(candidate.id, candidate.assignment_parent_id, candidate.start_s, candidate.end_s,
                 candidate.trimmed_start_s, candidate.trimmed_end_s)
        .join(SessionVideo, SessionVideo.id == candidate.session_video_id)
        .filter(SessionVideo.status == "ready", SessionVideo.deleted_at.is_(None), candidate.id.in_(ids))
    )
    if not user.is_admin:
        if own_ids:
            query = query.filter(or_(
                SessionVideo.owner_user_id == user.id,
                and_(
                    SessionVideo.hidden.is_(False),
                    or_(
                        _skipped_pool_clause(),
                        and_(candidate.triage_status == "kept", _own_diver_clause(own_ids)),
                    ),
                ),
            ))
        else:
            query = query.filter(SessionVideo.owner_user_id == user.id)
    rows = query.all()
    result = []
    for row in rows:
        fields = clip_previews.preview_fields(row)
        if fields["preview_url"]:
            result.append({"id": row.id, **fields})
    return result


def get_triage_candidate(db: Session, user: AppUser, candidate_id: int) -> dict[str, Any]:
    """Fetch a single candidate directly under uniform 404 authorization checks."""
    cand = db.get(SessionClipCandidate, candidate_id)
    if cand is None:
        raise HTTPException(404, "Clip candidate not found")
    video = db.get(SessionVideo, cand.session_video_id)
    if video is None or not can_view_candidate(db, user, video, cand):
        raise HTTPException(404, "Clip candidate not found")
    result = _serialize_one_candidate(db, cand, video, viewer=user)
    if result["dive_id"] is not None:
        dive = _published_dive_for_edit(db, user, cand)
        result["can_edit_published_details"] = dive is not None
        if dive is not None:
            ownerless_deposit = not can_manage_dive(db, user, dive)
            result.update({field: getattr(dive, field) for field in PUBLISHED_DETAIL_FIELDS})
            result["visibility"] = dive.visibility
            result["modifiers"] = _dive_drill_modifiers(db, dive, unscoped=ownerless_deposit)
            if cand.sync_partner_id is not None:
                result["partner_performance"] = _pair_partner_rating(db.get(DiveSyncPair, dive.id))
    return result


def _serialize_one_candidate(
    db: Session,
    cand: SessionClipCandidate,
    video: SessionVideo,
    viewer: Optional[AppUser] = None,
) -> dict[str, Any]:
    day = None
    title = None
    if video.session_id is not None:
        table = TrainingSession.__table__
        day = db.execute(
            select(table.c.id, table.c.date, table.c.calendar_occurrence_id).where(
                table.c.id == video.session_id
            )
        ).first()
        if day and day.calendar_occurrence_id:
            from app.services.session_calendar import session_titles

            title = session_titles(db, [day.calendar_occurrence_id]).get(day.calendar_occurrence_id)
    run_id = cand.latest_run_id or cand.first_run_id
    run_info = None
    if run_id:
        r = db.query(SessionClipRun.detector_name, SessionClipRun.detector_version).filter_by(id=run_id).first()
        if r:
            run_info = (r[0], r[1])
    ids = {did for did in (cand.diver_id, cand.sync_partner_id) if did is not None}
    owned_ids = None if viewer is None or viewer.is_admin else set(owned_diver_ids(db, viewer.id))
    visible_ids = ids if owned_ids is None else ids & owned_ids
    with unscoped_reads(db):
        names = dict(db.query(Diver.id, Diver.display_name).filter(Diver.id.in_(visible_ids)).all()) if visible_ids else {}
    return serialize_candidate(
        cand,
        video=video,
        session_date=day.date.isoformat() if day else (video.recorded_date.isoformat() if video.recorded_date else None),
        session_title=title,
        diver_name=names.get(cand.diver_id),
        run_info=run_info,
        mask_diver=visible_ids != ids,
        sync_partner_name=names.get(cand.sync_partner_id),
    )


def _resolve_batch_id_for_diver(db: Session, video_id: int, diver_id: int) -> str:
    """Reuse an active un-sent batch for (video, diver); start a fresh one only after send."""
    base = f"clip-sv-{video_id}"
    rows = (
        db.query(BatchEmailOutbox.batch_id, BatchEmailOutbox.status)
        .filter(
            BatchEmailOutbox.diver_id == diver_id,
            or_(
                BatchEmailOutbox.batch_id == base,
                BatchEmailOutbox.batch_id.like(f"{base}-%"),
            ),
        )
        .order_by(BatchEmailOutbox.id.desc())
        .limit(20)
        .all()
    )
    if not rows:
        return base
    for batch_id, st in rows:
        if st in (BatchEmailOutbox.STATUS_HELD, BatchEmailOutbox.STATUS_PENDING):
            return batch_id
    return f"{base}-{uuid.uuid4().hex[:6]}"


def _queue_batch_email_safe(
    db: Session,
    *,
    batch_id: str,
    diver_id: int,
    exclude_user_id: Optional[int],
) -> None:
    """Conflict-safe held email enqueue that can never abort Dive publication."""
    try:
        db.flush()  # Ensure Dive insert is flushed before opening savepoint.
        with db.begin_nested():
            deposit_batches.queue_batch_email(
                db,
                batch_id=batch_id,
                diver_id=diver_id,
                exclude_user_id=exclude_user_id,
                hold=True,
            )
    except IntegrityError:
        # Concurrent worker created the identical (batch_id, diver_id, user_id) row.
        pass
    except Exception:
        logger.exception("clip triage: batch email queue failed for batch=%s diver=%s", batch_id, diver_id)


def _lock_divers_in_order(db: Session, diver_ids: list[Optional[int]]) -> dict[int, Diver]:
    """Lock Diver rows in ascending id order so ownership checks serialize with admin unbind_diver."""
    ordered = sorted({int(did) for did in diver_ids if did is not None})
    if not ordered:
        return {}
    with unscoped_reads(db):
        rows = (
            db.query(Diver)
            .filter(Diver.id.in_(ordered))
            .order_by(Diver.id.asc())
            .with_for_update()
            .all()
        )
    return {row.id: row for row in rows}


def maybe_publish_candidate(
    db: Session,
    cand: SessionClipCandidate,
    video: SessionVideo,
    actor: Optional[AppUser] = None,
    retired_paths: Optional[list[Path]] = None,
) -> Optional[Dive]:
    """Promote a kept, explicitly publish-confirmed, extracted candidate into a real Dive.

    Requires:
      - live source video (`status == 'ready'`, `deleted_at is None`)
      - `triage_status == 'kept'`, `extraction_status == 'ready'`, `publish_requested_at is not None`
      - `is_metadata_complete(cand)` and `clip_video_uuid`
      - own diver OR admin depositor (matches `dives.py` upload policy)
    """
    def _clear_invalid_confirmation() -> None:
        cand.publish_requested_at = None
        cand.publish_requested_by_user_id = None
        cand.updated_at = datetime.utcnow()

    if cand.dive_id is not None:
        return db.get(Dive, cand.dive_id)
    # If the confirming user was deleted (ON DELETE SET NULL), clear the orphaned timestamp.
    if cand.publish_requested_at is not None and cand.publish_requested_by_user_id is None:
        _clear_invalid_confirmation()
        return None
    if (
        video.status != "ready"
        or video.deleted_at is not None
        or cand.triage_status != "kept"
        or cand.extraction_status != "ready"
        or cand.publish_requested_at is None
        or cand.publish_requested_by_user_id is None
        or not is_metadata_complete(cand)
        or not cand.clip_video_uuid
    ):
        return None

    if not cand.source_etag or not video.etag or cand.source_etag != video.etag:
        # Source ETag missing or changed since cut -> retire stale cut & re-queue fresh extraction
        # against a verified source ETag so the confirmed clip auto-publishes once re-cut.
        stale_paths = _invalidate_cut_lease(db, cand, next_status="queued")
        if retired_paths is not None:
            retired_paths.extend(stale_paths)
        cand.updated_at = datetime.utcnow()
        return None

    with unscoped_reads(db):
        # Serialize both participants' ownership rechecks against account binding changes.
        diver_ids = [did for did in (cand.diver_id, cand.sync_partner_id) if did is not None]
        participants = _lock_divers_in_order(db, diver_ids)
        diver = participants.get(cand.diver_id)
        if diver is None or len(participants) != len(diver_ids):
            _clear_invalid_confirmation()
            return None
        parsed = DiveCodeParser.parse(f"{cand.dive_code} {cand.performance} {cand.height}", allow_lineup=True)
        if not parsed.is_valid:
            _clear_invalid_confirmation()
            return None

        # Revalidate BOTH source-video management rights AND diver ownership/admin role.
        depositor = (
            actor
            if (actor is not None and actor.id == cand.publish_requested_by_user_id)
            else db.get(AppUser, cand.publish_requested_by_user_id)
        )
        if depositor is None:
            _clear_invalid_confirmation()
            return None
        owned_ids = set(owned_diver_ids(db, depositor.id))
        is_own = cand.diver_id in owned_ids
        self_claim_allowed = (
            _candidate_self_claimed(cand)
            and not video.hidden
            and bool(owned_ids)
            and owned_ids.issuperset(diver_ids)
        )
        if not can_manage_video(depositor, video) and not self_claim_allowed:
            _clear_invalid_confirmation()
            return None
        if not depositor.is_admin and not owned_ids.issuperset(diver_ids):
            _clear_invalid_confirmation()
            return None

        session_id = video.session_id
        if video.recorded_at is not None:
            dive_dt = video.recorded_at + timedelta(seconds=cand.effective_start_s)
        else:
            day = video.recorded_date or datetime.utcnow().date()
            dive_dt = datetime(day.year, day.month, day.day, 12, 0, 0) + timedelta(
                seconds=cand.effective_start_s
            )
        if session_id is None:
            from app.services.session_videos import training_session_for

            session_id = training_session_for(db, dive_dt.date()).id

        platform_type = cand.platform_type or parsed.platform_type
        dd_row = (
            db.query(DDLookup)
            .filter_by(dive_code=parsed.dive_code, height=cand.height, platform_type=platform_type)
            .first()
        )
        official_dd = dd_row.dd_value if dd_row else None

        dive_notes = cand.notes if is_own else None
        dive_vis = cand.visibility

        dive = Dive(
            session_id=session_id,
            diver_id=diver.id,
            person_name=diver.display_name,
            visibility=dive_vis,
            club_members_only=True,
            dive_code=parsed.dive_code,
            dive_number=parsed.dive_code[:-1],
            position=parsed.position,
            direction=parsed.direction if parsed.direction in (1, 2, 3, 4, 5) else None,
            is_lineup=parsed.group == 0,
            performance=cand.performance,
            performance_numeric=ORDINAL_SCORE[cand.performance],
            phase1_performance=cand.phase1_performance,
            phase1_numeric=ORDINAL_SCORE[cand.phase1_performance] if cand.phase1_performance else None,
            phase2_performance=cand.phase2_performance,
            phase2_numeric=ORDINAL_SCORE[cand.phase2_performance] if cand.phase2_performance else None,
            height=cand.height,
            platform_type=platform_type,
            is_sync=cand.sync_partner_id is not None,
            notes=dive_notes,
            video_uuid=cand.clip_video_uuid,
            video_filename=f"{parsed.dive_code}_{cand.id}.mp4",
            photos_asset_id=cand.photos_asset_id,
            official_dd=official_dd,
            dive_datetime=dive_dt,
            history_occurred_at=dive_dt,
        )
        db.add(dive)
        db.flush()
        # Sharing a triaged clip with the club does not enter it into reviews.
        from app.models.matchmaking import ReviewExclusion
        db.add(ReviewExclusion(dive_id=dive.id, excluded=True))
        cand_mods = _candidate_modifiers(cand)
        if cand_mods:
            _sync_dive_modifiers(db, dive, cand_mods)
        if cand.sync_partner_id is not None:
            digest = caption_hash(None)
            db.add(DiveSyncPair(
                dive_id=dive.id,
                first_diver_id=diver.id,
                second_diver_id=cand.sync_partner_id,
                source="reviewed",
                complete=True,
                conflict=False,
                caption_sha256=digest,
                latest_caption_sha256=digest,
                evidence={
                    "candidate_id": cand.id,
                    "rating_mode": "per_diver",
                    "first_diver_performance": cand.performance,
                    "second_diver_performance": _candidate_partner_rating(cand),
                },
            ))

        batch_id = _resolve_batch_id_for_diver(db, video.id, diver.id)
        pending_diver = deposit_batches.finalize_synced_dive(
            db,
            dive,
            batch_id=batch_id,
            created=True,
            depositor=depositor,
            raw_caption=cand.notes,
        )
        if pending_diver is not None:
            _queue_batch_email_safe(
                db,
                batch_id=batch_id,
                diver_id=pending_diver,
                exclude_user_id=depositor.id if depositor else None,
            )

        now = datetime.utcnow()
        cand.dive_id = dive.id
        cand.extraction_status = "published"
        cand.published_at = now
        cand.updated_at = now
        invalidate_analysis_cache(db)
        # Flush publication while the already-authorized deposit is unscoped.
        # An unclaimed diver has no account, so its private deposit is accepted on creation.
        db.flush()
        return dive


def _invalidate_cut_lease(
    db: Session,
    cand: SessionClipCandidate,
    *,
    next_status: str,
    rotate_identity: bool = True,
) -> list[Path]:
    """Bump cut_revision, clear active lease, and rotate unpublished clip_video_uuid.

    Rotating `clip_video_uuid` before a re-cut ensures returning to an earlier trim
    (A -> B -> A) gets its own fresh MediaRevision row instead of reusing an older
    revision ID behind B. Returns local cache paths to unlink post-commit.
    """
    retired_paths: list[Path] = []
    if rotate_identity and cand.dive_id is None and cand.photos_asset_id is not None:
        with unscoped_reads(db):
            entries = (
                db.query(MediaCacheEntry)
                .filter(MediaCacheEntry.photos_asset_id == cand.photos_asset_id)
                .all()
            )
            for entry in entries:
                if entry.storage_path:
                    retired_paths.append(Path(entry.storage_path))
                db.delete(entry)
        cand.photos_asset_id = None
    if rotate_identity and cand.dive_id is None:
        cand.clip_video_uuid = str(uuid.uuid4()) if next_status == "queued" else None

    cand.cut_revision += 1
    cand.extraction_status = next_status
    cand.lease_token = None
    cand.claimed_by = None
    cand.claimed_at = None
    cand.claimed_until = None
    cand.extraction_attempts = 0
    cand.extraction_error = None
    cand.source_etag = None
    return retired_paths


def _apply_candidate_metadata(cand: SessionClipCandidate, updates: dict[str, Any]) -> None:
    # Dive code
    if "dive_code" in updates:
        raw_code = updates["dive_code"]
        if raw_code is None or str(raw_code).strip() == "":
            cand.dive_code = None
        else:
            code = str(raw_code).strip().upper()
            parsed = DiveCodeParser.parse(code, allow_lineup=True)
            if not parsed.is_valid or parsed.dive_code != code:
                raise HTTPException(422, parsed.error or "Invalid dive code")
            cand.dive_code = parsed.dive_code

    # Height and apparatus
    if "height" in updates:
        raw_h = updates["height"]
        if raw_h is None or str(raw_h).strip() == "":
            cand.height = None
        else:
            h_val = str(raw_h).strip().lower()
            if h_val not in VALID_HEIGHTS:
                raise HTTPException(422, "Height must be one of 1m, 3m, 5m, 7.5m, 10m")
            cand.height = h_val
        if cand.height is None or (cand.platform_type == "springboard" and cand.height not in SPRINGBOARD_HEIGHTS):
            cand.platform_type = None
    if "platform_type" in updates:
        platform_type = updates["platform_type"]
        if platform_type is not None and (
            not cand.height or platform_type not in ("springboard", "platform")
            or (platform_type == "springboard" and cand.height not in SPRINGBOARD_HEIGHTS)
        ):
            raise HTTPException(422, "Springboard is available at 1m and 3m only")
        cand.platform_type = platform_type

    # Scoring (strictly follows docs/SCORING.md)
    phase_keys = {"phase1_performance", "phase2_performance"} & updates.keys()
    if phase_keys:
        p1 = updates.get("phase1_performance", cand.phase1_performance)
        p2 = updates.get("phase2_performance", cand.phase2_performance)
        p1 = str(p1).strip().upper() if p1 else None
        p2 = str(p2).strip().upper() if p2 else None
        if (p1 is None) != (p2 is None):
            raise HTTPException(422, "Both phases must be rated together")
        if p1 is not None:
            if p1 not in VALID_RATINGS or p2 not in VALID_RATINGS:
                raise HTTPException(422, "Invalid phase rating")
            cand.phase1_performance = p1
            cand.phase2_performance = p2
            cand.performance = PhaseValidator.infer_legacy_score(p1, p2)
        else:
            cand.phase1_performance = None
            cand.phase2_performance = None
            if "performance" in updates:
                perf = str(updates["performance"]).strip().upper() if updates["performance"] else None
                if perf is not None and perf not in VALID_RATINGS:
                    raise HTTPException(422, "Invalid rating")
                cand.performance = perf
            else:
                cand.performance = None
    elif "performance" in updates:
        raw_perf = updates["performance"]
        if raw_perf is None or str(raw_perf).strip() == "":
            cand.performance = None
            cand.phase1_performance = None
            cand.phase2_performance = None
        else:
            perf = str(raw_perf).strip().upper()
            if perf not in VALID_RATINGS:
                raise HTTPException(422, "Invalid rating")
            # Re-sending the same letter (e.g. alongside a partner rating)
            # keeps the diver's flight/entry phases and score unchanged.
            if perf != cand.performance:
                cand.performance = perf
                cand.phase1_performance = None
                cand.phase2_performance = None

    # Synchro: one letter per diver. The primary diver's own letter is
    # `performance` (phases, when the library set them, stay that diver's
    # flight/entry); the partner's letter never enters the primary's score.
    if "partner_performance" in updates:
        raw_partner = updates["partner_performance"]
        partner = str(raw_partner).strip().upper() if raw_partner else None
        if partner is not None and partner not in VALID_RATINGS:
            raise HTTPException(422, "Invalid rating")
        if partner is not None and cand.sync_partner_id is None:
            raise HTTPException(422, "Only synchronized dives have a partner rating")
        _set_candidate_partner_rating(cand, partner)
    elif cand.sync_partner_id is None and _TRIAGE_PARTNER_RATING_KEY in (cand.detector_meta or {}):
        _set_candidate_partner_rating(cand, None)

    # Drill modifiers (DB, HU, SD)
    if "modifiers" in updates:
        _set_candidate_modifiers(cand, _normalize_modifiers(updates["modifiers"]))

    # Notes and visibility
    if "notes" in updates:
        raw_notes = updates["notes"]
        cand.notes = str(raw_notes).strip()[:2000] or None if raw_notes is not None else None
    if "visibility" in updates and updates["visibility"] is not None:
        vis = str(updates["visibility"]).strip().lower()
        if vis not in ("private", "public"):
            raise HTTPException(422, "Visibility must be private or public")
        cand.visibility = vis


def _edit_published_candidate(
    db: Session, user: AppUser, cand: SessionClipCandidate, video: SessionVideo, updates: dict[str, Any],
) -> dict[str, Any]:
    if cand.dive_id is None or cand.dive_id != updates["published_dive_id"]:
        raise HTTPException(409, "The published dive has changed")
    details = {key: val for key, val in updates.items() if key != "published_dive_id"}
    if not details or details.keys() - PUBLISHED_EDITABLE_FIELDS:
        raise HTTPException(422, "Only published dive details can be corrected")

    _lock_divers_in_order(db, [cand.diver_id, cand.sync_partner_id])
    dive = _published_dive_for_edit(db, user, cand, lock=True)
    if dive is None:
        raise HTTPException(404, "Published dive not found")
    ownerless_deposit = not can_manage_dive(db, user, dive)

    # The library may have edited this dive since it was first published.
    for field in PUBLISHED_DETAIL_FIELDS:
        setattr(cand, field, getattr(dive, field))
    _set_candidate_modifiers(cand, _dive_drill_modifiers(db, dive, unscoped=ownerless_deposit))
    pair = db.get(DiveSyncPair, dive.id) if cand.sync_partner_id is not None else None
    _set_candidate_partner_rating(cand, _pair_partner_rating(pair))
    # A synchro dive published before per-diver ratings has no partner letter:
    # unrelated corrections (notes, tags, code) still save; changing its
    # rating then requires both divers' letters.
    legacy_single_synchro = bool(
        pair is not None
        and _pair_partner_rating(pair) is None
        and not (RATING_FIELDS & details.keys())
    )
    _apply_candidate_metadata(cand, details)
    complete = (
        bool(cand.diver_id is not None and cand.dive_code and cand.height and cand.performance)
        if legacy_single_synchro
        else is_metadata_complete(cand)
    )
    if not complete or not cand.platform_type:
        raise HTTPException(422, "Complete the code, apparatus, height and rating")

    code_changed = dive.dive_code != cand.dive_code
    apparatus_changed = (dive.dive_code, dive.height, dive.platform_type) != (
        cand.dive_code, cand.height, cand.platform_type,
    )
    if apparatus_changed:
        dd = db.query(DDLookup).filter_by(
            dive_code=cand.dive_code, height=cand.height, platform_type=cand.platform_type,
        ).first()
        dive.official_dd = dd.dd_value if dd else None
    for field in PUBLISHED_DETAIL_FIELDS:
        setattr(dive, field, getattr(cand, field))
    if "modifiers" in details:
        _sync_dive_modifiers(db, dive, _candidate_modifiers(cand), unscoped=ownerless_deposit)
    if pair is not None and RATING_FIELDS & details.keys():
        _record_pair_ratings(pair, cand.performance, _candidate_partner_rating(cand))
    if code_changed:
        parsed = DiveCodeParser.parse(cand.dive_code, allow_lineup=True)
        dive.dive_number = cand.dive_code[:-1]
        dive.position = parsed.position
        dive.direction = parsed.direction if parsed.direction in (1, 2, 3, 4, 5) else None
        dive.is_lineup = parsed.group == 0
    dive.performance_numeric = ORDINAL_SCORE[cand.performance]
    dive.phase1_numeric = ORDINAL_SCORE.get(cand.phase1_performance)
    dive.phase2_numeric = ORDINAL_SCORE.get(cand.phase2_performance)
    cand.updated_at = datetime.utcnow()
    if ownerless_deposit:
        # This one locked dive was authorized by the depositor check above.
        with unscoped_reads(db):
            db.flush()
    invalidate_analysis_cache(db)
    db.commit()
    return _serialize_one_candidate(db, cand, video, viewer=user)


def update_candidate(
    db: Session,
    user: AppUser,
    candidate_id: int,
    updates: dict[str, Any],
    *,
    precondition: Callable[[SessionClipCandidate, SessionVideo], None] | None = None,
) -> dict[str, Any]:
    """Fast single-request autosave / keep / reject / skip / undo / trim / publish.

    Locks SessionVideo then SessionClipCandidate in consistent order.
    """
    cand_row = db.query(SessionClipCandidate.session_video_id).filter_by(id=candidate_id).first()
    if cand_row is None:
        raise HTTPException(404, "Clip candidate not found")

    video = (
        db.query(SessionVideo)
        .filter(SessionVideo.id == cand_row[0])
        .populate_existing()
        .with_for_update()
        .first()
    )
    if video is None or video.status != "ready" or video.deleted_at is not None:
        raise HTTPException(404, "Clip candidate not found")

    cand = (
        db.query(SessionClipCandidate)
        .filter(SessionClipCandidate.id == candidate_id)
        .populate_existing()
        .with_for_update()
        .first()
    )
    if cand is None:
        raise HTTPException(404, "Clip candidate not found")

    manages_video = can_manage_video(user, video)
    self_triage = False
    if not manages_video:
        pre_owned = set(owned_diver_ids(db, user.id)) if user.is_active else set()
        if not _can_self_triage_candidate(user, video, cand, pre_owned):
            raise HTTPException(404, "Clip candidate not found")
        self_triage = True

    if precondition is not None:
        precondition(cand, video)

    if self_triage:
        if updates.get("auto_assigned") is not None or "auto_op" in updates or "auto_key" in updates:
            raise HTTPException(403, "Automatic assignment is restricted to session managers")
        if updates.get("skip"):
            raise HTTPException(403, "Skipping is local only in self-triage")
        if updates.get("triage_status") == "rejected":
            raise HTTPException(403, "Only session managers can reject clips")
        if (
            cand.triage_status == "pending"
            and "published_dive_id" not in updates
            and updates.get("triage_status") != "kept"
        ):
            raise HTTPException(403, "Claim this clip before editing it")

    if "published_dive_id" in updates:
        return _edit_published_candidate(db, user, cand, video, updates)
    # Names one page's automatic assignment, so that only that page retries it or takes it back.
    auto_op = updates.pop("auto_op", None)
    # The session the page decided in: a recording moved to another one since is left alone.
    auto_key = updates.pop("auto_key", None)
    own = False
    # Before the published check: a clip someone published meanwhile is declined, not an error.
    if updates.get("auto_assigned") is not None:
        from app.services import clip_identity

        own = auto_op is not None and _auto_op(cand) == auto_op
        if updates["auto_assigned"] is True:
            moved = auto_key is not None and _rotation_timeline(video)[0] != auto_key
            if moved or cand.dive_id is not None or not clip_identity.may_auto_assign(db, cand, video, updates):
                out = _serialize_one_candidate(db, cand, video, viewer=user)
                # A retry of the page's own write, whose answer was lost on the way, did land.
                # Otherwise the page learns it did not, so its Undo leaves the clip alone.
                return out if own else {**out, "auto_declined": True}
        elif updates.get("triage_status") == "pending" and not own:
            # Never landed, replaced by a reviewer, or assigned by the server or another page.
            return _serialize_one_candidate(db, cand, video, viewer=user)
    if cand.dive_id is not None:
        raise HTTPException(409, "Clip is already published as a dive")

    now = datetime.utcnow()
    bounds_changed = False
    status_before = cand.triage_status
    before_meta = (
        cand.diver_id,
        cand.sync_partner_id,
        cand.dive_code,
        cand.height,
        cand.platform_type,
        cand.performance,
        cand.phase1_performance,
        cand.phase2_performance,
        tuple(_candidate_modifiers(cand)),
        _candidate_partner_rating(cand),
        cand.notes,
        cand.visibility,
    )

    # 1. Trim bounds (ignore sub-10ms noise; cap at MAX_CLIP_SPAN_S)
    if "trimmed_start_s" in updates or "trimmed_end_s" in updates:
        new_start = updates.get("trimmed_start_s", cand.effective_start_s)
        new_end = updates.get("trimmed_end_s", cand.effective_end_s)
        if new_start is None and new_end is None:
            if cand.trimmed_start_s is not None or cand.trimmed_end_s is not None:
                cand.trimmed_start_s = None
                cand.trimmed_end_s = None
                bounds_changed = True
        else:
            if new_start is None or new_end is None:
                raise HTTPException(422, "Both trimmed_start_s and trimmed_end_s are required")
            s_val, e_val = _validated_span(new_start, new_end)
            if video.duration_seconds is not None:
                e_val = min(e_val, float(video.duration_seconds))
                if e_val - s_val < MIN_CLIP_SPAN_S:
                    raise HTTPException(422, "Invalid clip trim bounds")
            s_val = round(s_val, 2)
            e_val = round(e_val, 2)
            if (
                abs(s_val - cand.effective_start_s) >= TRIM_EPSILON_S
                or abs(e_val - cand.effective_end_s) >= TRIM_EPSILON_S
            ):
                cand.trimmed_start_s = s_val
                cand.trimmed_end_s = e_val
                bounds_changed = True

    # 2. Diver assignment & diver-scoping guard: lock involved Diver rows first so ownership
    # checks serialize against concurrent admin_users.unbind_diver, then verify ORIGINAL assignment.
    next_diver = updates.get("diver_id", cand.diver_id)
    next_partner = updates.get("sync_partner_id", cand.sync_partner_id)
    extra_divers = updates.get("additional_diver_ids") or []
    current_ids = {did for did in (cand.diver_id, cand.sync_partner_id) if did is not None}
    next_ids = {did for did in (next_diver, next_partner, *extra_divers) if did is not None}
    locked_divers = _lock_divers_in_order(db, list(current_ids | next_ids))
    user_owned_divers = None if user.is_admin else set(owned_diver_ids(db, user.id))
    was_other_diver = user_owned_divers is not None and not user_owned_divers.issuperset(current_ids)
    if was_other_diver and not (self_triage and _is_skipped_candidate(cand)) and (
        "diver_id" in updates
        or (DIVER_SCOPED_UPDATE_FIELDS & updates.keys())
        or updates.get("triage_status") == "kept"
    ):
        raise HTTPException(403, "Cannot edit or reassign another diver's clip")

    if {"diver_id", "sync_partner_id", "additional_diver_ids"} & updates.keys():
        next_triage = updates.get("triage_status", cand.triage_status)
        if next_diver is None and (next_triage == "kept" or next_partner is not None):
            raise HTTPException(422, "Choose a primary diver")
        if next_partner is not None and next_partner == next_diver:
            raise HTTPException(422, "Choose two different divers for synchro")
        if user_owned_divers is not None and not user_owned_divers.issuperset(next_ids):
            raise HTTPException(403, "Choose divers you own")
        gone = sorted(did for did in next_ids - current_ids if did not in locked_divers or not locked_divers[did].active)
        if gone:
            # The page forgets exactly these remembered divers.
            raise HTTPException(404, "Diver not found", headers={"X-Missing-Divers": ",".join(map(str, gone))})
        if extra_divers:
            if (
                next_triage != "kept" or next_diver is None or next_partner is not None
                or updates.get("confirm_publish") or cand.assignment_parent_id is not None
                or len(next_ids) != len(extra_divers) + 1 or len(next_ids) > MAX_ASSIGNED_DIVERS
            ):
                raise HTTPException(422, "Multiple dives require distinct divers and a keep action")
            assigned = {
                did for (did,) in db.query(SessionClipCandidate.diver_id)
                .filter(SessionClipCandidate.assignment_parent_id == cand.id)
                .limit(MAX_ASSIGNED_DIVERS)
                .all()
            }
            if assigned:
                if cand.triage_status == "kept" and next_diver == cand.diver_id and assigned == set(extra_divers):
                    return _serialize_one_candidate(db, cand, video, viewer=user)
                raise HTTPException(409, "This clip already has separate assignments")
            # DiverID may have named the clip on screen a moment before this answer.
            if cand.triage_status != "pending" and not candidate_auto_assigned(cand):
                raise HTTPException(422, "Assign multiple dives during clip assignment")
        prev_partner = cand.sync_partner_id
        cand.diver_id = next_diver
        cand.sync_partner_id = next_partner
        # `performance` always rates the clip's primary diver, so it survives a
        # corrected name. The partner's letter belongs to that partner: drop it
        # when the partner changes unless a fresh one arrives in this patch.
        if next_partner != prev_partner and "partner_performance" not in updates:
            _set_candidate_partner_rating(cand, None)

    _apply_candidate_metadata(cand, updates)

    # 7. Ignore an unassigned clip without labelling it as a detector result.
    # DiverID may name the clip on screen just before the reviewer skips it: the skip takes it back.
    skips_auto = bool(updates.get("skip")) and cand.triage_status == "kept" and candidate_auto_assigned(cand) \
        and "triage_status" not in updates
    if skips_auto:
        updates["triage_status"] = "pending"
    elif updates.get("skip"):
        if cand.triage_status != "pending" or "triage_status" in updates:
            raise HTTPException(409, "Only pending clips can be skipped")
        cand.skipped_at = cand.skipped_at or now

    retired_paths: list[Path] = []

    # 8. Every effective trim invalidates prior/in-flight cut (even while pending after Undo!).
    if bounds_changed and cand.extraction_status != "none":
        retired_paths.extend(
            _invalidate_cut_lease(
                db,
                cand,
                next_status="queued" if cand.triage_status == "kept" else "none",
            )
        )
    elif bounds_changed:
        cand.cut_revision += 1

    # 9. Triage status transition (fences in-flight Mac leases on reject/undo!)
    if "triage_status" in updates and updates["triage_status"] is not None:
        next_status = str(updates["triage_status"]).strip().lower()
        if next_status not in ("pending", "kept", "rejected"):
            raise HTTPException(422, "Invalid triage_status")
        if next_status == "kept":
            if cand.diver_id is None:
                raise HTTPException(422, "Assign a diver before keeping a clip")
            if not user.is_admin and cand.diver_id not in owned_diver_ids(db, user.id):
                raise HTTPException(403, "Choose a diver you own")
            cand.triage_status = "kept"
            cand.reject_reason = None
            cand.triaged_by_user_id = user.id
            cand.triaged_at = now
            cand.skipped_at = None
            if self_triage and status_before == "pending":
                _set_self_claimed(cand, True)
            elif not self_triage and status_before != "kept":
                _set_self_claimed(cand, False)
            if cand.clip_video_uuid is None:
                cand.clip_video_uuid = str(uuid.uuid4())
            if cand.extraction_status in ("none", "failed"):
                cand.extraction_status = "queued"
                cand.extraction_attempts = 0
                cand.extraction_error = None
        elif next_status == "rejected":
            reason = str(updates.get("reject_reason") or "false_positive").strip().lower()
            if reason not in VALID_REJECT_REASONS:
                raise HTTPException(422, "Invalid reject_reason")
            cand.triage_status = "rejected"
            cand.reject_reason = reason
            cand.triaged_by_user_id = user.id
            cand.triaged_at = now
            cand.skipped_at = None
            _set_self_claimed(cand, False)
            cand.publish_requested_at = None
            cand.publish_requested_by_user_id = None
            if cand.extraction_status != "none":
                retired_paths.extend(_invalidate_cut_lease(db, cand, next_status="none"))
        else:
            cand.triage_status = "pending"
            cand.reject_reason = None
            cand.triaged_at = None
            cand.skipped_at = now if self_triage else None
            _set_self_claimed(cand, False)
            cand.publish_requested_at = None
            cand.publish_requested_by_user_id = None
            if cand.extraction_status != "none":
                retired_paths.extend(_invalidate_cut_lease(db, cand, next_status="none"))
            # Returning a self-claimed clip puts it cleanly back in the skipped pool
            # without leaving draft details for the next diver or returning it to admin triage.
            if self_triage:
                cand.diver_id = None
                cand.sync_partner_id = None
                cand.dive_code = None
                cand.height = None
                cand.platform_type = None
                cand.performance = None
                cand.phase1_performance = None
                cand.phase2_performance = None
                cand.notes = None
                cand.visibility = "public"
                _set_candidate_modifiers(cand, [])
                _set_candidate_partner_rating(cand, None)
            # An automatic name taken back leaves no trace on the clip.
            if skips_auto or (own and updates.get("auto_assigned") is False):
                cand.diver_id = None
            if skips_auto:
                cand.skipped_at = now

    # A reviewer's own choice of diver, status or publication replaces an automatic one.
    # Saving details as a draft says nothing about the diver: the mark stays until then.
    if (cand.triage_status != status_before or "diver_id" in updates or "sync_partner_id" in updates
            or updates.get("confirm_publish") or updates.get("auto_assigned") is not None):
        was_auto = candidate_auto_assigned(cand)
        _set_auto_assigned(
            cand,
            updates.get("auto_assigned") is True and cand.triage_status == "kept"
            and cand.sync_partner_id is None and not updates.get("confirm_publish"),
            auto_op,
        )
        if was_auto or candidate_auto_assigned(cand):
            from app.services import clip_identity

            clip_identity.record_auto(db, cand, now)

    # 10. Bind publish confirmation strictly to the exact confirmed draft + cut_revision + confirming user.
    after_meta = (
        cand.diver_id,
        cand.sync_partner_id,
        cand.dive_code,
        cand.height,
        cand.platform_type,
        cand.performance,
        cand.phase1_performance,
        cand.phase2_performance,
        tuple(_candidate_modifiers(cand)),
        _candidate_partner_rating(cand),
        cand.notes,
        cand.visibility,
    )
    if after_meta != before_meta or bounds_changed:
        cand.publish_requested_at = None
        cand.publish_requested_by_user_id = None

    if "confirm_publish" in updates:
        if updates["confirm_publish"] is True:
            if cand.triage_status != "kept":
                raise HTTPException(422, "Keep the clip before publishing")
            if not is_metadata_complete(cand):
                raise HTTPException(422, "Complete diver, code, height and rating before publishing")
            if not user.is_admin and cand.diver_id not in owned_diver_ids(db, user.id):
                raise HTTPException(403, "Choose a diver you own")
            cand.publish_requested_at = now
            cand.publish_requested_by_user_id = user.id
        elif updates["confirm_publish"] is False:
            cand.publish_requested_at = None
            cand.publish_requested_by_user_id = None

    cand.updated_at = now
    # Drill modifiers (DB/HU/SD) belong to one diver's dive only; sibling
    # multi-diver assignment copies start without inheriting the primary diver's tags.
    child_meta = _detector_only_meta(cand.detector_meta)
    if self_triage:
        child_meta = {**(child_meta if isinstance(child_meta, dict) else {}), _TRIAGE_SELF_CLAIMED_KEY: True}
    for other_diver_id in extra_divers:
        db.add(SessionClipCandidate(
            assignment_parent_id=cand.id,
            session_video_id=video.id,
            start_s=cand.start_s,
            end_s=cand.end_s,
            trimmed_start_s=cand.trimmed_start_s,
            trimmed_end_s=cand.trimmed_end_s,
            detector_meta=dict(child_meta) if isinstance(child_meta, dict) else child_meta,
            triage_status="kept",
            triaged_by_user_id=user.id,
            triaged_at=now,
            diver_id=other_diver_id,
            clip_video_uuid=str(uuid.uuid4()),
            extraction_status="queued",
        ))
    db.flush()

    maybe_publish_candidate(db, cand, video, actor=user, retired_paths=retired_paths)
    db.commit()
    if retired_paths:
        _unlink_replaced_paths(retired_paths)
    db.refresh(cand)
    return _serialize_one_candidate(db, cand, video, viewer=user)


def retry_candidate_extraction(db: Session, user: AppUser, candidate_id: int) -> dict[str, Any]:
    cand_row = db.query(SessionClipCandidate.session_video_id).filter_by(id=candidate_id).first()
    if cand_row is None:
        raise HTTPException(404, "Clip candidate not found")
    video = db.query(SessionVideo).filter_by(id=cand_row[0]).with_for_update().first()
    if video is None or video.status != "ready" or video.deleted_at is not None:
        raise HTTPException(404, "Clip candidate not found")
    cand = db.query(SessionClipCandidate).filter_by(id=candidate_id).with_for_update().first()
    if cand is None:
        raise HTTPException(404, "Clip candidate not found")
    if not can_manage_video(user, video):
        own_ids = set(owned_diver_ids(db, user.id)) if user.is_active else set()
        if (
            cand.triage_status != "kept"
            or not _can_self_triage_candidate(user, video, cand, own_ids)
        ):
            raise HTTPException(404, "Clip candidate not found")
    if cand.triage_status != "kept":
        raise HTTPException(409, "Only kept clips can be queued for extraction")
    if cand.dive_id is not None:
        raise HTTPException(409, "Clip is already published")
    _lock_divers_in_order(db, [cand.diver_id, cand.sync_partner_id])
    if (
        not user.is_admin
        and not set(owned_diver_ids(db, user.id)).issuperset(
            did for did in (cand.diver_id, cand.sync_partner_id) if did is not None
        )
    ):
        raise HTTPException(403, "Cannot retry extraction for another diver's clip")
    retired_paths = _invalidate_cut_lease(db, cand, next_status="queued")
    cand.updated_at = datetime.utcnow()
    db.commit()
    if retired_paths:
        _unlink_replaced_paths(retired_paths)
    db.refresh(cand)
    return _serialize_one_candidate(db, cand, video, viewer=user)


def _detection_result():
    """User decisions for one detector window, regardless of its dive count."""
    assignment = aliased(SessionClipCandidate)
    has_kept_assignment = select(assignment.id).where(
        assignment.assignment_parent_id == SessionClipCandidate.id,
        assignment.triage_status == "kept",
    ).exists()
    return case(
        (SessionClipCandidate.triage_status == "kept", "kept"),
        (has_kept_assignment, "kept"),
        else_=SessionClipCandidate.triage_status,
    )


def list_video_runs(
    db: Session,
    video: SessionVideo,
    *,
    limit: int = DEFAULT_RUNS_PAGE_LIMIT,
    offset: int = 0,
) -> dict[str, Any]:
    """Paginated detector runs with full-scope count and explicit continuation."""
    bounded_limit = max(1, min(limit, MAX_RUNS_PAGE_LIMIT))
    bounded_offset = max(0, offset)
    result = _detection_result()
    total_runs = int(
        db.query(func.count(SessionClipRun.id))
        .filter(SessionClipRun.session_video_id == video.id)
        .scalar()
        or 0
    )
    rows = (
        db.query(SessionClipRun)
        .filter(SessionClipRun.session_video_id == video.id)
        .order_by(SessionClipRun.created_at.desc(), SessionClipRun.id.desc())
        .offset(bounded_offset)
        .limit(bounded_limit + 1)
        .all()
    )
    has_more = len(rows) > bounded_limit
    runs = rows[:bounded_limit]
    if not runs:
        return {
            "runs": [],
            "total_runs": total_runs,
            "has_more": False,
            "next_offset": None,
        }

    total_kept = (
        db.query(func.count(SessionClipCandidate.id))
        .filter(
            SessionClipCandidate.session_video_id == video.id,
            SessionClipCandidate.assignment_parent_id.is_(None),
            result == "kept",
        )
        .scalar()
        or 0
    )

    run_ids = [r.id for r in runs]
    match_stats = (
        db.query(
            SessionClipRunMatch.run_id,
            func.sum(case((result == "kept", 1), else_=0)),
            func.sum(case((result == "rejected", 1), else_=0)),
            func.sum(case((result == "pending", 1), else_=0)),
        )
        .join(SessionClipCandidate, SessionClipCandidate.id == SessionClipRunMatch.candidate_id)
        .filter(SessionClipRunMatch.run_id.in_(run_ids))
        .group_by(SessionClipRunMatch.run_id)
        .all()
    )
    stats_by_run = {
        int(rid): (int(k or 0), int(rej or 0), int(pend or 0))
        for rid, k, rej, pend in match_stats
    }

    out = []
    for r in runs:
        tp, fp, pend = stats_by_run.get(r.id, (0, 0, 0))
        triaged = tp + fp
        precision = round(tp / triaged, 4) if triaged > 0 else None
        recall = round(tp / total_kept, 4) if total_kept > 0 else None
        out.append(
            {
                "id": r.id,
                "session_video_id": r.session_video_id,
                "detector_name": r.detector_name,
                "detector_version": r.detector_version,
                "submitted_count": r.submitted_count,
                "created_count": r.created_count,
                "deduped_count": r.deduped_count,
                "kept_matches": tp,
                "rejected_matches": fp,
                "pending_matches": pend,
                "precision": precision,
                "recall": recall,
                "created_at": r.created_at.replace(tzinfo=timezone.utc).isoformat(),
            }
        )
    return {
        "runs": out,
        "total_runs": total_runs,
        "has_more": has_more,
        "next_offset": (bounded_offset + bounded_limit) if has_more else None,
    }


def export_video_ground_truth(
    db: Session,
    video: SessionVideo,
    *,
    limit: int = MAX_GT_PAGE_LIMIT,
    offset: int = 0,
    viewer: Optional[AppUser] = None,
) -> dict[str, Any]:
    """Export human-triaged Ground Truth JSON with full-scope counts and explicit pagination."""
    bounded_limit = max(1, min(limit, MAX_GT_PAGE_LIMIT))
    bounded_offset = max(0, offset)
    result = _detection_result()

    # Full-scope counts in one SQL aggregate (never truncated by page window).
    totals = (
        db.query(
            func.sum(case((result == "kept", 1), else_=0)),
            func.sum(case((result == "rejected", 1), else_=0)),
            func.sum(
                case(
                    (
                        and_(
                            result.in_(("kept", "rejected")),
                            or_(
                                SessionClipCandidate.trimmed_start_s.is_not(None),
                                SessionClipCandidate.trimmed_end_s.is_not(None),
                            ),
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
        )
        .filter(
            SessionClipCandidate.session_video_id == video.id,
            SessionClipCandidate.assignment_parent_id.is_(None),
        )
        .one()
    )

    rows = (
        db.query(SessionClipCandidate, result)
        .filter(
            SessionClipCandidate.session_video_id == video.id,
            SessionClipCandidate.assignment_parent_id.is_(None),
            result.in_(("kept", "rejected")),
        )
        .order_by(SessionClipCandidate.start_s.asc(), SessionClipCandidate.id.asc())
        .offset(bounded_offset)
        .limit(bounded_limit + 1)
        .all()
    )
    has_more = len(rows) > bounded_limit
    candidates = rows[:bounded_limit]

    visible_diver_ids = (
        None if (viewer is None or viewer.is_admin) else owned_diver_ids(db, viewer.id)
    )
    diver_ids = [
        did
        for did in {c.diver_id for c, status in candidates if c.triage_status == "kept" and c.diver_id is not None}
        if visible_diver_ids is None or did in visible_diver_ids
    ]
    with unscoped_reads(db):
        divers_by_id = (
            {
                d.id: d.display_name
                for d in db.query(Diver.id, Diver.display_name).filter(Diver.id.in_(diver_ids)).all()
            }
            if diver_ids
            else {}
        )

    positives = []
    negatives = []
    for c, status in candidates:
        was_trimmed = c.trimmed_start_s is not None or c.trimmed_end_s is not None
        entry = {
            "candidate_id": c.id,
            "start_s": c.effective_start_s,
            "end_s": c.effective_end_s,
            "original_start_s": c.start_s,
            "original_end_s": c.end_s,
            "trimmed": was_trimmed,
            "confidence": c.confidence,
        }
        if status == "kept":
            mask_diver = c.triage_status != "kept" or (
                c.diver_id is not None
                and visible_diver_ids is not None
                and c.diver_id not in visible_diver_ids
            )
            entry.update(
                diver_id=None if mask_diver else c.diver_id,
                diver_name=None if mask_diver else (divers_by_id.get(c.diver_id) if c.diver_id is not None else None),
                dive_code=None if mask_diver else c.dive_code,
                height=None if mask_diver else c.height,
                performance=None if mask_diver else c.performance,
                dive_id=None if mask_diver else c.dive_id,
            )
            positives.append(entry)
        else:
            entry["reject_reason"] = c.reject_reason or "false_positive"
            negatives.append(entry)

    runs_page = list_video_runs(db, video, limit=DEFAULT_RUNS_PAGE_LIMIT, offset=0)
    return {
        "schema_version": "session_clip_gt_v1",
        "session_video_id": video.id,
        "session_id": video.session_id,
        "filename": PurePosixPath(video.object_key).name,
        "duration_seconds": video.duration_seconds,
        "counts": {
            "positives": int(totals[0] or 0),
            "negatives": int(totals[1] or 0),
            "trimmed": int(totals[2] or 0),
        },
        "has_more": has_more,
        "next_offset": bounded_offset + bounded_limit if has_more else None,
        "positives": positives,
        "negatives": negatives,
        "runs": runs_page["runs"],
        "runs_total": runs_page["total_runs"],
        "runs_has_more": runs_page["has_more"],
        "runs_next_offset": runs_page["next_offset"],
    }


def _encode_gt_export_cursor(state: dict[str, Any]) -> str:
    raw = json.dumps(state, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_gt_export_cursor(cursor: Optional[str]) -> Optional[dict[str, Any]]:
    """Decode and validate an opaque streaming GT export continuation cursor."""
    if not cursor:
        return None
    try:
        pad = "=" * (-len(cursor) % 4)
        data = json.loads(base64.urlsafe_b64decode(cursor + pad).decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("not a dict")
        section = data.get("s")
        if section not in ("positives", "negatives", "runs"):
            raise ValueError("bad section")
        if section in ("positives", "negatives"):
            if "start_s" in data or "id" in data:
                start_s = float(data["start_s"])
                cid = int(data["id"])
                if not math.isfinite(start_s) or cid < 1:
                    raise ValueError("bad bounds")
                return {"s": section, "start_s": start_s, "id": cid}
            return {"s": section}
        if "created_at" in data or "id" in data:
            created_at = datetime.fromisoformat(str(data["created_at"]))
            rid = int(data["id"])
            if rid < 1:
                raise ValueError("bad run id")
            return {"s": "runs", "created_at": created_at, "id": rid}
        return {"s": "runs"}
    except Exception:
        raise HTTPException(422, "Invalid export cursor") from None


def iter_video_ground_truth_json(
    db: Session,
    video: SessionVideo,
    *,
    viewer: Optional[AppUser] = None,
    cursor_state: Optional[dict[str, Any]] = None,
    max_bytes: int = GT_EXPORT_MAX_BYTES,
) -> Iterator[bytes]:
    """Stream bounded Ground Truth JSON (`session_clip_gt_v1`) with explicit continuation.

    Bounds rows per query (`GT_STREAM_CHUNK_SIZE`), query count (`GT_EXPORT_MAX_CHUNKS`),
    retained memory (O(1 chunk) tuple rows), and total response bytes (`max_bytes`)
    separately, emitting `has_more` and `next_cursor` whenever more data remains.
    """
    video_id = video.id
    session_id = video.session_id
    filename = PurePosixPath(video.object_key).name
    duration_seconds = video.duration_seconds
    visible_diver_ids = (
        None if (viewer is None or viewer.is_admin) else owned_diver_ids(db, viewer.id)
    )
    byte_cap = max(GT_EXPORT_MIN_BYTES, min(int(max_bytes), GT_EXPORT_MAX_BYTES))
    trailer_reserve = 384
    byte_budget = max(512, byte_cap - trailer_reserve)

    result = _detection_result()
    totals = (
        db.query(
            func.sum(case((result == "kept", 1), else_=0)),
            func.sum(case((result == "rejected", 1), else_=0)),
            func.sum(
                case(
                    (
                        and_(
                            result.in_(("kept", "rejected")),
                            or_(
                                SessionClipCandidate.trimmed_start_s.is_not(None),
                                SessionClipCandidate.trimmed_end_s.is_not(None),
                            ),
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
        )
        .filter(
            SessionClipCandidate.session_video_id == video_id,
            SessionClipCandidate.assignment_parent_id.is_(None),
        )
        .one()
    )
    total_positives = int(totals[0] or 0)
    total_negatives = int(totals[1] or 0)
    total_trimmed = int(totals[2] or 0)
    total_runs = int(
        db.query(func.count(SessionClipRun.id))
        .filter(SessionClipRun.session_video_id == video_id)
        .scalar()
        or 0
    )

    def _dumps(obj: Any) -> str:
        return json.dumps(obj, ensure_ascii=False, allow_nan=False)

    start_section = cursor_state["s"] if cursor_state else "positives"
    section_order = {"positives": 0, "negatives": 1, "runs": 2}
    start_rank = section_order[start_section]

    prefix_bytes = (
        '{"schema_version":"session_clip_gt_v1",'
        f'"session_video_id":{_dumps(video_id)},'
        f'"session_id":{_dumps(session_id)},'
        f'"filename":{_dumps(filename)},'
        f'"duration_seconds":{_dumps(duration_seconds)},'
        f'"counts":{{"positives":{total_positives},"negatives":{total_negatives},"trimmed":{total_trimmed}}},'
        '"positives":['
    ).encode("utf-8")
    yield prefix_bytes

    emitted_bytes = len(prefix_bytes)
    emitted_items = 0
    chunks_used = 0
    next_cursor: Optional[str] = None
    runs_has_more = False

    def _budget_reached(extra_bytes: int = 0) -> bool:
        return emitted_items > 0 and (
            (emitted_bytes + extra_bytes) > byte_budget or chunks_used >= GT_EXPORT_MAX_CHUNKS
        )

    # 1. Stream positives (kept) in keyset order (start_s ASC, id ASC)
    if start_rank <= 0 and next_cursor is None:
        first_pos = True
        last_start_s: Optional[float] = (
            float(cursor_state["start_s"])
            if cursor_state and start_section == "positives" and "start_s" in cursor_state
            else None
        )
        last_id: Optional[int] = (
            int(cursor_state["id"])
            if cursor_state and start_section == "positives" and "id" in cursor_state
            else None
        )
        while True:
            if _budget_reached():
                has_any = (
                    db.query(SessionClipCandidate.id)
                    .filter(
                        SessionClipCandidate.session_video_id == video_id,
                        SessionClipCandidate.assignment_parent_id.is_(None),
                        result == "kept",
                        *(
                            [
                                or_(
                                    SessionClipCandidate.start_s > last_start_s,
                                    and_(
                                        SessionClipCandidate.start_s == last_start_s,
                                        SessionClipCandidate.id > last_id,
                                    ),
                                )
                            ]
                            if last_start_s is not None and last_id is not None
                            else []
                        ),
                    )
                    .limit(1)
                    .first()
                    is not None
                )
                if has_any:
                    state = (
                        {"s": "positives", "start_s": last_start_s, "id": last_id}
                        if last_start_s is not None and last_id is not None
                        else {"s": "positives"}
                    )
                    next_cursor = _encode_gt_export_cursor(state)
                break

            q = db.query(
                SessionClipCandidate.id,
                SessionClipCandidate.start_s,
                SessionClipCandidate.end_s,
                SessionClipCandidate.trimmed_start_s,
                SessionClipCandidate.trimmed_end_s,
                SessionClipCandidate.confidence,
                SessionClipCandidate.diver_id,
                SessionClipCandidate.dive_code,
                SessionClipCandidate.height,
                SessionClipCandidate.performance,
                SessionClipCandidate.dive_id,
                SessionClipCandidate.triage_status,
            ).filter(
                SessionClipCandidate.session_video_id == video_id,
                SessionClipCandidate.assignment_parent_id.is_(None),
                result == "kept",
            )
            if last_start_s is not None and last_id is not None:
                q = q.filter(
                    or_(
                        SessionClipCandidate.start_s > last_start_s,
                        and_(
                            SessionClipCandidate.start_s == last_start_s,
                            SessionClipCandidate.id > last_id,
                        ),
                    )
                )
            rows = (
                q.order_by(SessionClipCandidate.start_s.asc(), SessionClipCandidate.id.asc())
                .limit(GT_STREAM_CHUNK_SIZE + 1)
                .all()
            )
            chunks_used += 1
            more_in_db = len(rows) > GT_STREAM_CHUNK_SIZE
            chunk = rows[:GT_STREAM_CHUNK_SIZE]
            if not chunk:
                break
            diver_ids = [
                did
                for did in {row[6] for row in chunk if row[6] is not None}
                if visible_diver_ids is None or did in visible_diver_ids
            ]
            with unscoped_reads(db):
                divers_by_id = (
                    {
                        d.id: d.display_name
                        for d in db.query(Diver.id, Diver.display_name).filter(Diver.id.in_(diver_ids)).all()
                    }
                    if diver_ids
                    else {}
                )
            parts: list[bytes] = []
            stopped_mid_chunk = False
            for (
                cid,
                start_s,
                end_s,
                trimmed_start_s,
                trimmed_end_s,
                confidence,
                diver_id,
                dive_code,
                height,
                performance,
                dive_id,
                triage_status,
            ) in chunk:
                was_trimmed = trimmed_start_s is not None or trimmed_end_s is not None
                mask_diver = triage_status != "kept" or (
                    diver_id is not None
                    and visible_diver_ids is not None
                    and diver_id not in visible_diver_ids
                )
                entry = {
                    "candidate_id": cid,
                    "start_s": trimmed_start_s if trimmed_start_s is not None else start_s,
                    "end_s": trimmed_end_s if trimmed_end_s is not None else end_s,
                    "original_start_s": start_s,
                    "original_end_s": end_s,
                    "trimmed": was_trimmed,
                    "confidence": confidence,
                    "diver_id": None if mask_diver else diver_id,
                    "diver_name": None if mask_diver else (divers_by_id.get(diver_id) if diver_id is not None else None),
                    "dive_code": None if mask_diver else dive_code,
                    "height": None if mask_diver else height,
                    "performance": None if mask_diver else performance,
                    "dive_id": None if mask_diver else dive_id,
                }
                encoded = (("" if first_pos else ",") + _dumps(entry)).encode("utf-8")
                if emitted_items > 0 and (emitted_bytes + len(encoded)) > byte_budget:
                    state = (
                        {"s": "positives", "start_s": last_start_s, "id": last_id}
                        if last_start_s is not None and last_id is not None
                        else {"s": "positives"}
                    )
                    next_cursor = _encode_gt_export_cursor(state)
                    stopped_mid_chunk = True
                    break
                parts.append(encoded)
                emitted_bytes += len(encoded)
                emitted_items += 1
                first_pos = False
                last_start_s = float(start_s)
                last_id = int(cid)
            if parts:
                yield b"".join(parts)
            if stopped_mid_chunk or not more_in_db:
                break

    sep_neg = b'],"negatives":['
    yield sep_neg
    emitted_bytes += len(sep_neg)

    # 2. Stream negatives (rejected) in keyset order (start_s ASC, id ASC)
    if start_rank <= 1 and next_cursor is None:
        first_neg = True
        last_start_s = (
            float(cursor_state["start_s"])
            if cursor_state and start_section == "negatives" and "start_s" in cursor_state
            else None
        )
        last_id = (
            int(cursor_state["id"])
            if cursor_state and start_section == "negatives" and "id" in cursor_state
            else None
        )
        while True:
            if _budget_reached():
                has_any = (
                    db.query(SessionClipCandidate.id)
                    .filter(
                        SessionClipCandidate.session_video_id == video_id,
                        SessionClipCandidate.assignment_parent_id.is_(None),
                        result == "rejected",
                        *(
                            [
                                or_(
                                    SessionClipCandidate.start_s > last_start_s,
                                    and_(
                                        SessionClipCandidate.start_s == last_start_s,
                                        SessionClipCandidate.id > last_id,
                                    ),
                                )
                            ]
                            if last_start_s is not None and last_id is not None
                            else []
                        ),
                    )
                    .limit(1)
                    .first()
                    is not None
                )
                if has_any:
                    state = (
                        {"s": "negatives", "start_s": last_start_s, "id": last_id}
                        if last_start_s is not None and last_id is not None
                        else {"s": "negatives"}
                    )
                    next_cursor = _encode_gt_export_cursor(state)
                break

            q = db.query(
                SessionClipCandidate.id,
                SessionClipCandidate.start_s,
                SessionClipCandidate.end_s,
                SessionClipCandidate.trimmed_start_s,
                SessionClipCandidate.trimmed_end_s,
                SessionClipCandidate.confidence,
                SessionClipCandidate.reject_reason,
            ).filter(
                SessionClipCandidate.session_video_id == video_id,
                SessionClipCandidate.assignment_parent_id.is_(None),
                result == "rejected",
            )
            if last_start_s is not None and last_id is not None:
                q = q.filter(
                    or_(
                        SessionClipCandidate.start_s > last_start_s,
                        and_(
                            SessionClipCandidate.start_s == last_start_s,
                            SessionClipCandidate.id > last_id,
                        ),
                    )
                )
            rows = (
                q.order_by(SessionClipCandidate.start_s.asc(), SessionClipCandidate.id.asc())
                .limit(GT_STREAM_CHUNK_SIZE + 1)
                .all()
            )
            chunks_used += 1
            more_in_db = len(rows) > GT_STREAM_CHUNK_SIZE
            chunk = rows[:GT_STREAM_CHUNK_SIZE]
            if not chunk:
                break
            parts = []
            stopped_mid_chunk = False
            for cid, start_s, end_s, trimmed_start_s, trimmed_end_s, confidence, reject_reason in chunk:
                was_trimmed = trimmed_start_s is not None or trimmed_end_s is not None
                entry = {
                    "candidate_id": cid,
                    "start_s": trimmed_start_s if trimmed_start_s is not None else start_s,
                    "end_s": trimmed_end_s if trimmed_end_s is not None else end_s,
                    "original_start_s": start_s,
                    "original_end_s": end_s,
                    "trimmed": was_trimmed,
                    "confidence": confidence,
                    "reject_reason": reject_reason or "false_positive",
                }
                encoded = (("" if first_neg else ",") + _dumps(entry)).encode("utf-8")
                if emitted_items > 0 and (emitted_bytes + len(encoded)) > byte_budget:
                    state = (
                        {"s": "negatives", "start_s": last_start_s, "id": last_id}
                        if last_start_s is not None and last_id is not None
                        else {"s": "negatives"}
                    )
                    next_cursor = _encode_gt_export_cursor(state)
                    stopped_mid_chunk = True
                    break
                parts.append(encoded)
                emitted_bytes += len(encoded)
                emitted_items += 1
                first_neg = False
                last_start_s = float(start_s)
                last_id = int(cid)
            if parts:
                yield b"".join(parts)
            if stopped_mid_chunk or not more_in_db:
                break

    sep_runs = b'],"runs":['
    yield sep_runs
    emitted_bytes += len(sep_runs)

    # 3. Stream runs in keyset order (created_at DESC, id DESC)
    if next_cursor is None:
        first_run = True
        last_created_at: Optional[datetime] = (
            cursor_state["created_at"]
            if cursor_state and start_section == "runs" and "created_at" in cursor_state
            else None
        )
        last_run_id: Optional[int] = (
            int(cursor_state["id"])
            if cursor_state and start_section == "runs" and "id" in cursor_state
            else None
        )
        while True:
            if _budget_reached():
                has_any = (
                    db.query(SessionClipRun.id)
                    .filter(
                        SessionClipRun.session_video_id == video_id,
                        *(
                            [
                                or_(
                                    SessionClipRun.created_at < last_created_at,
                                    and_(
                                        SessionClipRun.created_at == last_created_at,
                                        SessionClipRun.id < last_run_id,
                                    ),
                                )
                            ]
                            if last_created_at is not None and last_run_id is not None
                            else []
                        ),
                    )
                    .limit(1)
                    .first()
                    is not None
                )
                if has_any:
                    state = (
                        {
                            "s": "runs",
                            "created_at": last_created_at.isoformat(),
                            "id": last_run_id,
                        }
                        if last_created_at is not None and last_run_id is not None
                        else {"s": "runs"}
                    )
                    next_cursor = _encode_gt_export_cursor(state)
                    runs_has_more = True
                break

            rq = db.query(
                SessionClipRun.id,
                SessionClipRun.session_video_id,
                SessionClipRun.detector_name,
                SessionClipRun.detector_version,
                SessionClipRun.submitted_count,
                SessionClipRun.created_count,
                SessionClipRun.deduped_count,
                SessionClipRun.created_at,
            ).filter(SessionClipRun.session_video_id == video_id)
            if last_created_at is not None and last_run_id is not None:
                rq = rq.filter(
                    or_(
                        SessionClipRun.created_at < last_created_at,
                        and_(
                            SessionClipRun.created_at == last_created_at,
                            SessionClipRun.id < last_run_id,
                        ),
                    )
                )
            run_rows = (
                rq.order_by(SessionClipRun.created_at.desc(), SessionClipRun.id.desc())
                .limit(GT_STREAM_RUN_CHUNK_SIZE + 1)
                .all()
            )
            chunks_used += 1
            more_runs_in_db = len(run_rows) > GT_STREAM_RUN_CHUNK_SIZE
            run_chunk = run_rows[:GT_STREAM_RUN_CHUNK_SIZE]
            if not run_chunk:
                break
            run_ids = [int(r[0]) for r in run_chunk]
            match_stats = (
                db.query(
                    SessionClipRunMatch.run_id,
                    func.sum(case((result == "kept", 1), else_=0)),
                    func.sum(case((result == "rejected", 1), else_=0)),
                    func.sum(case((result == "pending", 1), else_=0)),
                )
                .join(SessionClipCandidate, SessionClipCandidate.id == SessionClipRunMatch.candidate_id)
                .filter(SessionClipRunMatch.run_id.in_(run_ids))
                .group_by(SessionClipRunMatch.run_id)
                .all()
            )
            stats_by_run = {
                int(rid): (int(k or 0), int(rej or 0), int(pend or 0))
                for rid, k, rej, pend in match_stats
            }
            parts = []
            stopped_mid_chunk = False
            for (
                rid,
                sv_id,
                det_name,
                det_ver,
                sub_cnt,
                cre_cnt,
                ded_cnt,
                created_at,
            ) in run_chunk:
                tp, fp, pend = stats_by_run.get(int(rid), (0, 0, 0))
                triaged = tp + fp
                precision = round(tp / triaged, 4) if triaged > 0 else None
                recall = round(tp / total_positives, 4) if total_positives > 0 else None
                run_obj = {
                    "id": rid,
                    "session_video_id": sv_id,
                    "detector_name": det_name,
                    "detector_version": det_ver,
                    "submitted_count": sub_cnt,
                    "created_count": cre_cnt,
                    "deduped_count": ded_cnt,
                    "kept_matches": tp,
                    "rejected_matches": fp,
                    "pending_matches": pend,
                    "precision": precision,
                    "recall": recall,
                    "created_at": created_at.replace(tzinfo=timezone.utc).isoformat(),
                }
                encoded = (("" if first_run else ",") + _dumps(run_obj)).encode("utf-8")
                if emitted_items > 0 and (emitted_bytes + len(encoded)) > byte_budget:
                    state = (
                        {
                            "s": "runs",
                            "created_at": last_created_at.isoformat(),
                            "id": last_run_id,
                        }
                        if last_created_at is not None and last_run_id is not None
                        else {"s": "runs"}
                    )
                    next_cursor = _encode_gt_export_cursor(state)
                    runs_has_more = True
                    stopped_mid_chunk = True
                    break
                parts.append(encoded)
                emitted_bytes += len(encoded)
                emitted_items += 1
                first_run = False
                last_created_at = created_at
                last_run_id = int(rid)
            if parts:
                yield b"".join(parts)
            if stopped_mid_chunk or not more_runs_in_db:
                break
    elif total_runs > 0:
        runs_has_more = True

    has_more = next_cursor is not None
    yield (
        f'],"runs_total":{total_runs},'
        f'"runs_has_more":{"true" if runs_has_more else "false"},'
        '"runs_next_offset":null,'
        f'"has_more":{"true" if has_more else "false"},'
        '"next_offset":null,'
        f'"next_cursor":{_dumps(next_cursor)}}}\n'
    ).encode("utf-8")


# ----------------------------------------- Durable orphan B2 object ledger ---


def record_staging_b2_object(
    db: Session,
    *,
    bucket: str,
    object_key: str,
    blob_sha256: str,
    byte_size: int,
    candidate_id: Optional[int] = None,
) -> None:
    """Durably track a staged B2 clip object before DB commit so failed finalizations can be reclaimed.

    Serializes against `reclaim_orphan_clip_objects` via `FOR UPDATE` on `(bucket, object_key)`.
    If a durable delete claim (`status == 'deleting'`) is in flight for this exact object,
    rejects with a retryable 503 so no publisher uploads or commits into a key being deleted.
    """
    now = datetime.utcnow()
    eligible_after = now + ORPHAN_B2_GRACE_PERIOD
    existing = (
        db.query(SessionClipOrphanObject)
        .filter_by(bucket=bucket, object_key=object_key)
        .with_for_update()
        .first()
    )
    if existing is not None:
        if existing.status == "deleting":
            db.rollback()
            raise HTTPException(
                503,
                "Storage object reclamation in progress; retry shortly",
                headers={"Retry-After": "5"},
            )
        if existing.status != "retained":
            existing.blob_sha256 = blob_sha256
            existing.byte_size = max(0, int(byte_size))
            existing.candidate_id = candidate_id
            existing.status = "pending"
            existing.eligible_after = eligible_after
            existing.reclaimed_at = None
            existing.last_error = None
            db.commit()
        else:
            db.rollback()
        return

    row = SessionClipOrphanObject(
        bucket=bucket,
        object_key=object_key,
        blob_sha256=blob_sha256,
        byte_size=max(0, int(byte_size)),
        candidate_id=candidate_id,
        status="pending",
        created_at=now,
        eligible_after=eligible_after,
    )
    try:
        with db.begin_nested():
            db.add(row)
            db.flush()
    except IntegrityError:
        existing = (
            db.query(SessionClipOrphanObject)
            .filter_by(bucket=bucket, object_key=object_key)
            .with_for_update()
            .first()
        )
        if existing is not None:
            if existing.status == "deleting":
                db.rollback()
                raise HTTPException(
                    503,
                    "Storage object reclamation in progress; retry shortly",
                    headers={"Retry-After": "5"},
                ) from None
            if existing.status != "retained":
                existing.blob_sha256 = blob_sha256
                existing.byte_size = max(0, int(byte_size))
                existing.candidate_id = candidate_id
                existing.status = "pending"
                existing.eligible_after = eligible_after
                existing.reclaimed_at = None
                existing.last_error = None
    db.commit()


def claim_b2_object_retained(
    db: Session,
    *,
    bucket: str,
    object_key: str,
    fail_open_missing_table: bool = False,
    uploaded_after: Optional[datetime] = None,
) -> None:
    """Serialize publication against orphan reclamation by locking `(bucket, object_key)` `FOR UPDATE`.

    Called inside the publisher's commit transaction BEFORE writing `MediaBlobLocation`/`MediaRevision`.
    If the reclaimer already holds a durable `'deleting'` claim (or already `'reclaimed'` the object),
    raises retryable HTTP 503 so no published dive can ever reference deleted B2 bytes.
    """
    if not bucket or not object_key:
        return
    try:
        with db.begin_nested():
            row = (
                db.query(SessionClipOrphanObject)
                .filter_by(bucket=bucket, object_key=object_key)
                .with_for_update()
                .first()
            )
    except (OperationalError, ProgrammingError):
        if fail_open_missing_table:
            return
        raise
    if row is None:
        return
    # A finished reclaim does not block a publisher whose upload started after the
    # B2 delete completed: those bytes are a fresh copy, not the deleted ones.
    fresh_upload = (
        row.status == "reclaimed"
        and uploaded_after is not None
        and row.reclaimed_at is not None
        and row.reclaimed_at < uploaded_after
    )
    if row.status == "deleting" or (row.status == "reclaimed" and not fresh_upload):
        raise HTTPException(
            503,
            "Storage object was reclaimed or is being deleted; retry upload",
            headers={"Retry-After": "5"},
        )
    if row.status != "retained":
        row.status = "retained"
        row.reclaimed_at = datetime.utcnow()
        row.last_error = None
        db.flush()


def _b2_object_is_referenced(db: Session, bucket: str, object_key: str, blob_sha256: str) -> bool:
    """Return True if any committed media backbone record still references this object or content SHA."""
    if (
        db.query(MediaBlobLocation.id)
        .filter(
            or_(
                and_(
                    MediaBlobLocation.bucket == bucket,
                    MediaBlobLocation.object_key == object_key,
                ),
                and_(
                    MediaBlobLocation.bucket == bucket,
                    MediaBlobLocation.blob_sha256 == blob_sha256,
                ),
            )
        )
        .limit(1)
        .first()
        is not None
    ):
        return True
    if (
        db.query(MediaRevision.id)
        .filter(MediaRevision.blob_sha256 == blob_sha256)
        .limit(1)
        .first()
        is not None
    ):
        return True
    if (
        db.query(MediaBlob.sha256)
        .filter(MediaBlob.sha256 == blob_sha256)
        .limit(1)
        .first()
        is not None
    ):
        return True
    return False


def reclaim_orphan_clip_objects(
    db: Session,
    *,
    limit: int = MAX_ORPHAN_RECLAIM_BATCH,
    delete_fn=None,
) -> dict[str, int]:
    """Reclaim uncommitted staged B2 clip objects past their grace period using a durable delete claim.

    Protocol (zero TOCTOU between reclaimer and publishers):
    1. Lock the `(bucket, object_key)` row `FOR UPDATE`, verify due grace + zero references,
       and commit `status = 'deleting'` BEFORE releasing the DB transaction.
    2. While `status == 'deleting'`, every publisher (`record_staging_b2_object`,
       `complete_clip_cut`, `browser_upload.persist_original`) refuses to commit references
       to that object (retryable 503).
    3. Execute remote B2 `delete_object` with no DB lock held.
    4. Commit `status = 'reclaimed'` on success; on transient error keep `status = 'deleting'`
       and push `eligible_after` by retry backoff so the delete completes on a later tick.
    """
    bounded = max(1, min(int(limit), 50))
    now = datetime.utcnow()
    stats = {"reclaimed": 0, "retained": 0, "failed": 0}
    try:
        due_rows = (
            db.query(
                SessionClipOrphanObject.id,
                SessionClipOrphanObject.bucket,
                SessionClipOrphanObject.object_key,
                SessionClipOrphanObject.blob_sha256,
            )
            .filter(
                SessionClipOrphanObject.status.in_(("pending", "deleting")),
                SessionClipOrphanObject.eligible_after <= now,
            )
            .order_by(SessionClipOrphanObject.eligible_after.asc(), SessionClipOrphanObject.id.asc())
            .limit(bounded)
            .all()
        )
    except (OperationalError, ProgrammingError):
        db.rollback()
        return stats

    deleter = delete_fn or browser_upload.delete_b2_object
    for row_id, bucket, object_key, blob_sha256 in due_rows:
        check_time = datetime.utcnow()
        # Step 1: Lock row FOR UPDATE, verify grace & references, and commit durable 'deleting' claim.
        live = (
            db.query(SessionClipOrphanObject)
            .filter(
                SessionClipOrphanObject.id == row_id,
                SessionClipOrphanObject.status.in_(("pending", "deleting")),
                SessionClipOrphanObject.eligible_after <= check_time,
            )
            .with_for_update()
            .first()
        )
        if live is None:
            db.rollback()
            continue
        if _b2_object_is_referenced(db, bucket, object_key, blob_sha256):
            live.status = "retained"
            live.reclaimed_at = check_time
            live.last_error = None
            db.commit()
            stats["retained"] += 1
            continue

        live.status = "deleting"
        live.eligible_after = check_time + ORPHAN_DELETE_CLAIM_TTL
        live.last_error = None
        db.commit()

        # Step 2: Remote B2 DELETE runs with NO DB lock held, fenced by durable 'deleting' claim.
        try:
            deleter(bucket, object_key)
        except Exception as exc:
            err_msg = sanitize_worker_error(str(exc))
            (
                db.query(SessionClipOrphanObject)
                .filter(
                    SessionClipOrphanObject.id == row_id,
                    SessionClipOrphanObject.status == "deleting",
                )
                .update(
                    {
                        SessionClipOrphanObject.eligible_after: datetime.utcnow() + ORPHAN_B2_RETRY_BACKOFF,
                        SessionClipOrphanObject.last_error: err_msg,
                    },
                    synchronize_session=False,
                )
            )
            db.commit()
            stats["failed"] += 1
            continue

        # Step 3: Finalize durable 'reclaimed' state.
        (
            db.query(SessionClipOrphanObject)
            .filter(
                SessionClipOrphanObject.id == row_id,
                SessionClipOrphanObject.status == "deleting",
            )
            .update(
                {
                    SessionClipOrphanObject.status: "reclaimed",
                    SessionClipOrphanObject.reclaimed_at: datetime.utcnow(),
                    SessionClipOrphanObject.last_error: None,
                },
                synchronize_session=False,
            )
        )
        db.commit()
        stats["reclaimed"] += 1

    return stats


def _b2_backed_delete_conditions(cutoff):
    """Full eligibility for evicting a local session-clip original, as SQL.

    The local file may go only when NO candidate on the asset is still working
    (extraction finalized, no active lease) AND the exact bytes of this row
    have a verified PROD B2 replica (entry checksum — evaluated atomically
    inside the DELETE, so a concurrent revision change can only match zero
    rows, never evict an unverified file).
    """
    cand = aliased(SessionClipCandidate)
    entry_bytes_backed = (
        select(MediaBlobLocation.id)
        .select_from(MediaBlobLocation)
        .join(MediaRevision, MediaRevision.blob_sha256 == MediaBlobLocation.blob_sha256)
        .where(
            MediaRevision.video_uuid == cand.clip_video_uuid,
            MediaBlobLocation.blob_sha256 == MediaCacheEntry.checksum_sha256,
            MediaCacheEntry.checksum_sha256.is_not(None),
            MediaBlobLocation.verified.is_(True),
            MediaBlobLocation.environment == "prod",
            func.lower(MediaBlobLocation.storage_backend) == "b2",
        )
        .exists()
    )
    finalized = (
        select(cand.id)
        .where(
            cand.photos_asset_id == MediaCacheEntry.photos_asset_id,
            cand.extraction_status.in_(("ready", "published")),
            cand.lease_token.is_(None),
            cand.clip_video_uuid.is_not(None),
        )
        .exists()
    )
    in_flight = (
        select(cand.id)
        .where(
            cand.photos_asset_id == MediaCacheEntry.photos_asset_id,
            or_(
                ~cand.extraction_status.in_(("ready", "published")),
                cand.lease_token.is_not(None),
            ),
        )
        .exists()
    )
    return [
        MediaCacheEntry.rendition == "original",
        MediaCacheEntry.status == "ready",
        MediaCacheEntry.pinned.is_(False),
        MediaCacheEntry.storage_path.like("%/session-clips/%"),
        MediaCacheEntry.created_at < cutoff,
        finalized,
        ~in_flight,
        entry_bytes_backed,
    ]


def reclaim_b2_backed_clip_originals(
    db: Session,
    *,
    grace_days: int = 3,
    limit: int = MAX_B2_BACKED_RECLAIM_BATCH,
) -> dict[str, int]:
    """Evict local session-clip originals whose bytes are durable in B2.

    Every cut is roundtrip-verified into B2 before publication, and published
    dives play from the revision-addressed B2 original — the local
    ``session-clips/*/original.mp4`` is a playback cache, not a sole copy.
    Deletes are atomic per row (candidate state and the verified B2 replica
    re-checked inside the DELETE itself) and files are unlinked only after
    the commit, so a crash leaks a file but never loses a byte. Bounded per
    pass; the scan rotates past ineligible heads so every row is eventually
    examined. Returns ``{removed_entries, removed_bytes}``.
    """
    global _reclaim_scan_after_id
    from app.services.browser_upload import remote_playback_configured

    stats = {"removed_entries": 0, "removed_bytes": 0}
    if not remote_playback_configured():
        return stats
    bounded = max(1, min(int(limit), MAX_B2_BACKED_RECLAIM_BATCH))
    cutoff = datetime.utcnow() - timedelta(days=max(0, grace_days))
    try:
        candidates = (
            db.query(
                MediaCacheEntry.id,
                MediaCacheEntry.storage_path,
                MediaCacheEntry.size_bytes,
            )
            .filter(
                MediaCacheEntry.rendition == "original",
                MediaCacheEntry.status == "ready",
                MediaCacheEntry.pinned.is_(False),
                MediaCacheEntry.storage_path.like("%/session-clips/%"),
                MediaCacheEntry.created_at < cutoff,
                MediaCacheEntry.id > _reclaim_scan_after_id,
            )
            .order_by(MediaCacheEntry.id.asc())
            .limit(bounded)
            .all()
        )
        if not candidates:
            # Wrapped past the end: restart from the head on the next pass.
            _reclaim_scan_after_id = 0
            return stats
    except (OperationalError, ProgrammingError):
        db.rollback()
        return stats
    db.rollback()
    _reclaim_scan_after_id = max(c[0] for c in candidates)

    # No selection-side B2 lookup: the atomic DELETE below re-checks the
    # exact bytes against verified PROD B2 replicas itself, so there is no
    # unbounded uuid/materialization step between selection and deletion.
    removed_paths: list[Path] = []
    conditions = _b2_backed_delete_conditions(cutoff)
    for entry_id, storage_path, size_bytes in candidates:
        if stats["removed_entries"] >= bounded:
            break
        try:
            result = db.execute(
                delete(MediaCacheEntry).where(MediaCacheEntry.id == entry_id, *conditions)
            )
        except (OperationalError, ProgrammingError):
            # A failed statement poisons the transaction: roll everything
            # back (no file has been unlinked yet) and retry next pass.
            db.rollback()
            removed_paths.clear()
            stats["removed_entries"] = 0
            stats["removed_bytes"] = 0
            break
        if (result.rowcount or 0) != 1:
            # Zero rows: a concurrent re-trim/lease changed eligibility after
            # selection. The statement itself is a no-op — keep the
            # transaction (and earlier deletes) intact and move on.
            continue
        # Safety note: the candidate + B2 gates above are evaluated inside the
        # DELETE's snapshot. A concurrent re-trim rotates clip_video_uuid and
        # deletes these same rows via _invalidate_cut_lease (already gone here
        # → zero rows → skip); dives reference the B2-backed video_uuid, never
        # the local path, so no stale dive can point at an evicted file.
        removed_paths.append(Path(storage_path))
        stats["removed_entries"] += 1
        stats["removed_bytes"] += int(size_bytes or 0)
    db.commit()
    for path in removed_paths:
        try:
            path.unlink(missing_ok=True)
            parent = path.parent
            if parent.name.startswith("cand-"):
                parent.rmdir()
        except OSError:
            pass
    if stats["removed_entries"]:
        logger.info(
            "clip triage: evicted %d B2-backed local original(s) (%d bytes)",
            stats["removed_entries"], stats["removed_bytes"],
        )
    return stats


def reclaim_orphan_clip_folders(
    db: Session,
    *,
    limit: int = MAX_ORPHAN_FOLDER_RECLAIM_BATCH,
    min_age: timedelta = ORPHAN_FOLDER_MIN_AGE,
) -> dict[str, int]:
    """Delete crashed-upload staging folders tracked in the upload journal.

    The API records every in-flight cut folder in ``.upload-journal.json``
    and discards the entry on commit or cleanup — so only a process crash
    between the two leaves an entry behind. Each pass examines at most
    ORPHAN_FOLDER_JOURNAL_BATCH journaled names (oldest first, unprocessed
    entries rotate to the back): no directory walk at all. A name is
    dropped when its folder is gone (nothing to do) or referenced by a
    cache row (committed after all); folders older than ``min_age`` with no
    row are removed (deletions capped at ``limit`` per pass). A folder
    hitting the ORPHAN_FOLDER_RGLOB_CAP walk cap is quarantined, not
    deleted — a crash leftover cannot be that large — and an error is
    logged for the operator. No DB writes.
    Returns ``{removed_folders, removed_bytes}``.
    """
    import shutil as _shutil

    from app.config import get_settings

    stats = {"removed_folders": 0, "removed_bytes": 0}
    bounded = max(1, min(int(limit), MAX_ORPHAN_FOLDER_RECLAIM_BATCH))
    try:
        root = Path(get_settings().media_cache_root).resolve() / "session-clips"
    except Exception:
        return stats
    if root.is_symlink() or not root.is_dir():
        return stats
    journal = _staging_journal_read()
    if not journal:
        return stats
    batch, rest = journal[:ORPHAN_FOLDER_JOURNAL_BATCH], journal[ORPHAN_FOLDER_JOURNAL_BATCH:]
    # Liveness is checked only for this batch: one query with a bounded OR
    # of path prefixes. Names come from our own journal, but LIKE wildcards
    # are still escaped (an over-broad match can only skip a deletion,
    # never cause one).
    def _like_prefix(name: str):
        safe = name.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return MediaCacheEntry.storage_path.like(f"%/session-clips/{safe}/%", escape="\\")

    try:
        like_clauses = [_like_prefix(name) for name in batch if name.startswith("cand-")]
        referenced: set[str] = set()
        if like_clauses:
            or_clause = like_clauses[0]
            for clause in like_clauses[1:]:
                or_clause = or_(or_clause, clause)
            referenced = {
                Path(row[0]).parent.name
                for row in db.execute(
                    select(MediaCacheEntry.storage_path).where(or_clause)
                ).all()
                if row[0]
            }
    except (OperationalError, ProgrammingError):
        db.rollback()
        return stats
    db.rollback()
    now = datetime.now(timezone.utc).timestamp()
    keep: list[str] = []
    for name in batch:
        if stats["removed_folders"] >= bounded:
            keep.append(name)
            continue
        folder = root / name
        try:
            if not name.startswith("cand-") or folder.is_symlink() or not folder.exists():
                continue  # stale journal entry: nothing on disk
            if name in referenced:
                continue  # committed after all: DB-tracked, drop the entry
            if not folder.is_dir():
                continue
            if now - folder.stat().st_mtime < min_age.total_seconds():
                keep.append(name)  # possibly still in flight: retry next pass
                continue
            # One bounded walk counts bytes and detects bloat. A crash
            # leftover holds two files; anything over the cap is
            # quarantined (logged, journal entry dropped, folder left for
            # the operator) instead of auto-deleted.
            total = 0
            bloated = False
            for _i, p in enumerate(folder.rglob("*")):
                if _i >= ORPHAN_FOLDER_RGLOB_CAP:
                    bloated = True
                    break
                try:
                    if p.is_file():
                        total += p.stat().st_size
                except OSError:
                    continue
            if bloated:
                logger.error(
                    "clip triage: quarantined oversized orphan folder %s; manual review required",
                    name,
                )
                continue
            _shutil.rmtree(folder, ignore_errors=True)
            stats["removed_folders"] += 1
            stats["removed_bytes"] += total
        except OSError:
            keep.append(name)
            continue
    _staging_journal_write(keep + rest)
    if stats["removed_folders"]:
        logger.info(
            "clip triage: reclaimed %d orphan clip folder(s) (%d bytes)",
            stats["removed_folders"], stats["removed_bytes"],
        )
    return stats


# --------------------------------------------------- Mac-agent clip cut lease ---


def lease_clip_cuts(db: Session, *, agent_id: str, limit: int = 1) -> list[dict[str, Any]]:
    """Atomically lease queued (or expired-lease) kept clips for Mac-agent ffmpeg cut."""
    bounded = max(1, min(limit, 4))
    now = datetime.utcnow()
    lease_until = now + CUT_LEASE_TTL

    # 1. Bounded sweep: fail expired leases that exhausted MAX_EXTRACTION_ATTEMPTS
    # so they never stay stuck in claimed/extracting forever.
    exhausted_ids = [
        r[0]
        for r in db.query(SessionClipCandidate.id)
        .filter(
            SessionClipCandidate.extraction_status.in_(("claimed", "extracting")),
            SessionClipCandidate.claimed_until < now,
            SessionClipCandidate.extraction_attempts >= MAX_EXTRACTION_ATTEMPTS,
        )
        .limit(50)
        .all()
    ]
    if exhausted_ids:
        (
            db.query(SessionClipCandidate)
            .filter(
                SessionClipCandidate.id.in_(exhausted_ids),
                SessionClipCandidate.extraction_status.in_(("claimed", "extracting")),
                SessionClipCandidate.claimed_until < now,
            )
            .update(
                {
                    SessionClipCandidate.extraction_status: "failed",
                    SessionClipCandidate.extraction_error: "Cut lease expired after max attempts",
                    SessionClipCandidate.lease_token: None,
                    SessionClipCandidate.claimed_by: None,
                    SessionClipCandidate.claimed_until: None,
                    SessionClipCandidate.updated_at: now,
                },
                synchronize_session=False,
            )
        )

    # 2. Lease up to `bounded` ready jobs whose source video has a verified non-empty ETag.
    # Joining SessionVideo here prevents missing-ETag or deleted videos from starving valid clips.
    query = (
        db.query(SessionClipCandidate)
        .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
        .filter(
            SessionVideo.status == "ready",
            SessionVideo.deleted_at.is_(None),
            SessionVideo.etag.is_not(None),
            SessionVideo.etag != "",
            SessionClipCandidate.triage_status == "kept",
            SessionClipCandidate.dive_id.is_(None),
            SessionClipCandidate.extraction_attempts < MAX_EXTRACTION_ATTEMPTS,
            or_(
                SessionClipCandidate.extraction_status == "queued",
                and_(
                    SessionClipCandidate.extraction_status.in_(("claimed", "extracting")),
                    SessionClipCandidate.claimed_until < now,
                ),
            ),
        )
        .order_by(SessionClipCandidate.updated_at.asc(), SessionClipCandidate.id.asc())
        .limit(bounded)
    )
    if db.get_bind().dialect.name == "postgresql":
        query = query.with_for_update(of=SessionClipCandidate, skip_locked=True)
    else:
        query = query.with_for_update()

    candidates = query.all()
    if not candidates:
        if exhausted_ids:
            db.commit()
        return []

    video_ids = list({c.session_video_id for c in candidates})
    videos = {
        v.id: v
        for v in db.query(SessionVideo)
        .filter(
            SessionVideo.id.in_(video_ids),
            SessionVideo.status == "ready",
            SessionVideo.deleted_at.is_(None),
            SessionVideo.etag.is_not(None),
            SessionVideo.etag != "",
        )
        .all()
    }

    # Snapshot plain job dicts BEFORE db.commit() so no post-commit ORM reloads run.
    snapshots: list[dict[str, Any]] = []
    for cand in candidates:
        video = videos.get(cand.session_video_id)
        if video is None or not (video.etag or "").strip():
            continue
        if cand.clip_video_uuid is None:
            cand.clip_video_uuid = str(uuid.uuid4())
        token = str(uuid.uuid4())
        cand.extraction_status = "claimed"
        cand.lease_token = token
        cand.claimed_by = agent_id[:100]
        cand.claimed_at = now
        cand.claimed_until = lease_until
        cand.extraction_attempts += 1
        cand.extraction_error = None
        cand.source_etag = video.etag
        snapshots.append(
            {
                "candidate_id": cand.id,
                "session_video_id": video.id,
                "clip_video_uuid": cand.clip_video_uuid,
                "cut_revision": cand.cut_revision,
                "lease_token": token,
                "claimed_until": lease_until.replace(tzinfo=timezone.utc).isoformat(),
                "start_s": cand.effective_start_s,
                "end_s": cand.effective_end_s,
                "source_filename": PurePosixPath(video.object_key).name,
                "color_transfer": video.color_transfer,
                "video_width": video.width,
                "video_height": video.height,
                "source_etag": video.etag,
                "_bucket": video.bucket,
                "_object_key": video.object_key,
            }
        )

    db.commit()

    # Presign B2 URLs AFTER releasing the DB transaction (bound to source_etag via If-Match when present).
    # If B2 storage is temporarily unavailable, defer the lease without consuming an attempt and omit
    # the job so workers never fail it against a missing presigned URL.
    jobs = []
    deferred_leases: list[tuple[int, str]] = []
    for snap in snapshots:
        bucket = snap.pop("_bucket")
        key = snap.pop("_object_key")
        etag = snap.get("source_etag")
        try:
            source_url = sv_service.presign_get(
                bucket,
                key,
                CUT_SOURCE_URL_TTL_SECONDS,
                if_match=etag,
            )
        except sv_service.SessionsStorageUnavailable:
            logger.warning(
                "Deferring clip cut lease for candidate %s: session video storage unavailable",
                snap["candidate_id"],
            )
            deferred_leases.append((int(snap["candidate_id"]), str(snap["lease_token"])))
            continue
        snap["source_url"] = source_url
        jobs.append(snap)

    if deferred_leases:
        for cid, token in deferred_leases:
            (
                db.query(SessionClipCandidate)
                .filter(
                    SessionClipCandidate.id == cid,
                    SessionClipCandidate.extraction_status == "claimed",
                    SessionClipCandidate.lease_token == token,
                )
                .update(
                    {
                        SessionClipCandidate.extraction_status: "queued",
                        SessionClipCandidate.extraction_attempts: case(
                            (
                                SessionClipCandidate.extraction_attempts > 0,
                                SessionClipCandidate.extraction_attempts - 1,
                            ),
                            else_=0,
                        ),
                        SessionClipCandidate.lease_token: None,
                        SessionClipCandidate.claimed_by: None,
                        SessionClipCandidate.claimed_at: None,
                        SessionClipCandidate.claimed_until: None,
                    },
                    synchronize_session=False,
                )
            )
        db.commit()
    return jobs


def require_valid_lease_context(
    db: Session,
    candidate_id: int,
    agent_id: str,
    lease_token: str,
    cut_revision: int,
) -> tuple[SessionVideo, SessionClipCandidate]:
    """Lock SessionVideo then SessionClipCandidate in consistent order and verify lease."""
    vid_row = db.query(SessionClipCandidate.session_video_id).filter_by(id=candidate_id).first()
    if vid_row is None:
        raise HTTPException(404, "Clip cut job not found")

    video = db.query(SessionVideo).filter_by(id=vid_row[0]).with_for_update().first()
    cand = db.query(SessionClipCandidate).filter_by(id=candidate_id).with_for_update().first()
    if cand is None or video is None or video.status != "ready" or video.deleted_at is not None:
        raise HTTPException(409, "Source session video is no longer available")
    if (
        cand.triage_status != "kept"
        or cand.extraction_status not in ("claimed", "extracting")
        or cand.claimed_by != agent_id
        or cand.lease_token != lease_token
        or cand.cut_revision != cut_revision
    ):
        raise HTTPException(409, "Clip cut lease expired or superseded")
    if cand.claimed_until is not None and cand.claimed_until < datetime.utcnow():
        raise HTTPException(409, "Clip cut lease expired")
    if not cand.source_etag or not video.etag or cand.source_etag != video.etag:
        raise HTTPException(409, "Source session video ETag missing or changed during cut")
    return video, cand


def heartbeat_clip_cut(
    db: Session,
    *,
    candidate_id: int,
    agent_id: str,
    lease_token: str,
    cut_revision: int,
) -> dict[str, Any]:
    _, cand = require_valid_lease_context(db, candidate_id, agent_id, lease_token, cut_revision)
    now = datetime.utcnow()
    cand.extraction_status = "extracting"
    cand.claimed_until = now + CUT_LEASE_TTL
    db.commit()
    return {
        "candidate_id": cand.id,
        "status": cand.extraction_status,
        "claimed_until": cand.claimed_until.replace(tzinfo=timezone.utc).isoformat(),
    }


def fail_clip_cut(
    db: Session,
    *,
    candidate_id: int,
    agent_id: str,
    lease_token: str,
    cut_revision: int,
    error: str,
    defer: bool = False,
) -> dict[str, Any]:
    """Release a cut lease. `defer=True` is storage contention (server busy, delete
    claim in flight): requeue and refund the attempt charged at lease time."""
    _, cand = require_valid_lease_context(db, candidate_id, agent_id, lease_token, cut_revision)
    now = datetime.utcnow()
    if defer:
        cand.extraction_attempts = max(0, int(cand.extraction_attempts or 0) - 1)
    retryable = defer or cand.extraction_attempts < MAX_EXTRACTION_ATTEMPTS
    cand.extraction_status = "queued" if retryable else "failed"
    cand.extraction_error = sanitize_worker_error(error)
    cand.lease_token = None
    cand.claimed_by = None
    cand.claimed_until = None
    cand.updated_at = now
    db.commit()
    return {
        "candidate_id": cand.id,
        "status": cand.extraction_status,
        "attempts": cand.extraction_attempts,
    }


def _unlink_replaced_paths(paths: list[Path]) -> None:
    for p in paths:
        try:
            p.unlink(missing_ok=True)
            parent = p.parent
            if parent.name.startswith("cand-"):
                parent.rmdir()
        except OSError:
            pass


def complete_clip_cut(
    db: Session,
    *,
    candidate_id: int,
    agent_id: str,
    lease_token: str,
    cut_revision: int,
    mp4_path: Path,
    mp4_sha256: str,
    mp4_size_bytes: int,
    b2_manifest: dict[str, Any],
    poster_path: Optional[Path] = None,
    poster_sha256: Optional[str] = None,
    poster_size_bytes: Optional[int] = None,
    width: Optional[int] = None,
    height: Optional[int] = None,
    duration_seconds: Optional[float] = None,
) -> dict[str, Any]:
    """Verify fenced lease + B2 durability, register asset/cache, and publish if confirmed."""
    video, cand = require_valid_lease_context(db, candidate_id, agent_id, lease_token, cut_revision)

    now = datetime.utcnow()
    clip_uuid = cand.clip_video_uuid
    if not clip_uuid:
        raise HTTPException(409, "Clip identity missing")

    replaced_paths: list[Path] = []
    remote_ok = browser_upload.remote_playback_configured()

    with unscoped_reads(db):
        asset = db.query(PhotosAsset).filter_by(video_uuid=clip_uuid).first()
        if asset is None:
            clip_dt = (
                video.recorded_at + timedelta(seconds=cand.effective_start_s)
                if video.recorded_at
                else now
            )
            asset = PhotosAsset(
                video_uuid=clip_uuid,
                original_filename=f"session_{video.id}_clip_{cand.id}.mp4",
                media_type="video",
                file_size_bytes=mp4_size_bytes,
                photos_created_at=clip_dt,
            )
            db.add(asset)
            db.flush()

        # Serialize publication against orphan reclamation BEFORE committing MediaBlobLocation/MediaRevision!
        if b2_manifest.get("bucket") and b2_manifest.get("object_key"):
            claim_b2_object_retained(
                db,
                bucket=str(b2_manifest["bucket"]),
                object_key=str(b2_manifest["object_key"]),
            )
        # Commit durable verified B2 original revision before publishing!
        commit_verified_ingest(db, **b2_manifest, commit=False)

        def _upsert_cache(
            rendition: str,
            path: Path,
            content_type: str,
            size: int,
            sha: str,
            pinned: bool,
            expires_at: Optional[datetime],
        ):
            media_key = build_media_key(clip_uuid, rendition)
            entry = db.query(MediaCacheEntry).filter_by(media_key=media_key).first()
            if entry is None:
                entry = MediaCacheEntry(
                    photos_asset_id=asset.id,
                    media_key=media_key,
                    rendition=rendition,
                    storage_backend="local_fs",
                    storage_path=str(path),
                    content_type=content_type,
                    size_bytes=size,
                    checksum_sha256=sha,
                    width=width,
                    height=height,
                    duration_seconds=duration_seconds,
                    status="ready",
                    pinned=pinned,
                    expires_at=expires_at,
                )
                db.add(entry)
            else:
                old = Path(entry.storage_path)
                if old != path:
                    replaced_paths.append(old)
                entry.storage_path = str(path)
                entry.size_bytes = size
                entry.checksum_sha256 = sha
                entry.width = width
                entry.height = height
                entry.duration_seconds = duration_seconds
                entry.status = "ready"
                entry.pinned = pinned
                entry.expires_at = expires_at

        _upsert_cache(
            "original",
            mp4_path,
            "video/mp4",
            mp4_size_bytes,
            mp4_sha256,
            pinned=not remote_ok,
            expires_at=now + CLIP_ORIGINAL_LOCAL_TTL,
        )
        if poster_path is not None and poster_sha256 and poster_size_bytes:
            _upsert_cache(
                "poster",
                poster_path,
                "image/jpeg",
                poster_size_bytes,
                poster_sha256,
                pinned=True,
                expires_at=None,
            )

    cand.photos_asset_id = asset.id
    cand.extraction_status = "ready"
    cand.extraction_error = None
    cand.lease_token = None
    cand.claimed_by = None
    cand.claimed_at = None
    cand.claimed_until = None
    cand.updated_at = now
    db.flush()

    dive = None
    try:
        with db.begin_nested():
            dive = maybe_publish_candidate(db, cand, video, retired_paths=replaced_paths)
    except Exception:
        logger.exception(
            "clip triage: deferred publish failed for candidate=%s; keeping verified cut ready",
            cand.id,
        )
        cand.publish_requested_at = None
        cand.publish_requested_by_user_id = None
        cand.updated_at = datetime.utcnow()
    result = {
        "candidate_id": cand.id,
        "extraction_status": cand.extraction_status,
        "clip_video_uuid": cand.clip_video_uuid,
        "photos_asset_id": cand.photos_asset_id,
        "dive_id": dive.id if dive else cand.dive_id,
    }
    db.commit()

    # Clean superseded local files ONLY after commit succeeded.
    _unlink_replaced_paths(replaced_paths)
    return result
