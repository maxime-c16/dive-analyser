"""Small review previews for clip candidates awaiting triage.

The triage player used to range-seek the untouched session original on B2
(1080p60 10-bit HEVC, ~17 Mbit/s, GBs per session): every clip switch and
every loop restart paid a B2 round trip plus a keyframe decode, which showed
up as pauses and black frames. The Mac agent instead renders one 720p H.264
preview per candidate window (hardware decode, ~10 s, a few MB, keyframe every
0.5 s) and uploads it here; nginx serves it from the media cache.

Previews are tiered derivatives: the local file under ``_root()`` is the hot
cache (budgeted, LRU-evicted), and a best-effort copy in the backbone B2
bucket (``session-previews/`` prefix, same file name) is the warm tier. The
local budget caps deb-serv disk, not preview availability: a cold preview
redirects to a short-lived B2 presigned URL, and the triage UI already falls
back to the session video when no preview exists at all. There is no database
state, file presence is the status, and the file name binds the candidate's
review window (see ``preview_window``) so a changed window never plays stale
video. Disk use is capped by PREVIEW_DISK_BUDGET_BYTES; previews of
triaged-and-finished candidates are removed from both tiers by
``cleanup_previews``.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple, Optional

from sqlalchemy import and_, or_, select
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.orm import Session, aliased

from app.config import get_settings
from app.models.session_clip_triage import SessionClipCandidate
from app.models.session_video import SessionVideo

logger = logging.getLogger(__name__)

# v3: 540p H.264 near 1 Mbit/s (about 0.7 MB per window; v2 was 3.5 MB), so a
# phone on a weak link downloads clips faster than the reviewer decides them.
PREVIEW_VERSION = 3
# Served, and kept by cleanup, until the current version replaces them.
LEGACY_PREVIEW_VERSIONS = (2,)
# The current rendition's long side. A heavier upload (an agent that predates
# the version) is kept under the legacy name, so a server deployed before the
# Mac agent keeps previews flowing and later upgrades them.
PREVIEW_MAX_LONG_SIDE = 960
MAX_PREVIEW_BYTES = 40 * 1024 * 1024
# Hot-cache budget on deb-serv disk. The B2 warm tier (below) carries
# availability, so this caps disk rather than triage coverage.
PREVIEW_DISK_BUDGET_BYTES = 1 * 1024 * 1024 * 1024
# Without a warm tier the disk cache provides all review coverage. At roughly
# 3.5 MiB per window, the 1 GiB hot tier held fewer than 300 of 1,200 open clips.
LOCAL_PREVIEW_DISK_BUDGET_BYTES = 8 * 1024 * 1024 * 1024
MIN_FREE_DISK_BYTES = 1024 * 1024 * 1024
# B2 warm tier: same file names under this prefix in the preview bucket.
# Best effort: when the tier is unavailable the module behaves exactly as
# before (local-only previews, range-seek fallback in the UI). The tier uses
# a DEDICATED least-privilege credential (PREVIEW_B2_*): the backbone upload
# key is prefix-locked to blobs/sha256/ and cannot write anywhere else.
PREVIEW_B2_PREFIX = "session-previews"
PREVIEW_B2_GRACE_S = 24 * 3600
PREVIEW_B2_BACKFILL_BATCH = 20
PREVIEW_B2_BACKFILL_CHECKS = 100
PREVIEW_B2_BACKFILL_PAGE = 50
PREVIEW_B2_BACKFILL_PAGE_MAX = 200
PREVIEW_B2_RECLAIM_BATCH = 100
PREVIEW_B2_LIST_MAX_KEYS = 500
PREVIEW_SERVE_TTL_S = 300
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
_scan_offset = 0
_b2_upload_client = None
_b2_upload_fingerprint = None
_b2_client_lock = threading.Lock()
# Rotation cursor for warm-tier reclaim listings: resumes after the last
# listed key so a capped page never starves later keys; wraps on completion.
_preview_reclaim_start_after: Optional[str] = None
# Rotation cursor for the DB-driven backfill sweep: last examined candidate
# id; wraps to the head when a page comes back short.
_backfill_candidate_after: int = 0
# LRU window bounds: rotating fixed-stride shard subsets (hash sharding
# keeps shards uniform; the 1 GiB budget caps the total corpus regardless).
_SHARD_COUNT = 256
PREVIEW_LRU_SHARDS_PER_PASS = 16
PREVIEW_LRU_PER_SHARD = 64
PREVIEW_LRU_WINDOW = 512
_lru_shard_cursor: int = 0


def _root() -> Path:
    return Path(get_settings().media_cache_root).resolve() / "session-clip-previews"


def _ms(seconds: float) -> int:
    return int(round(float(seconds) * 1000))


# A reviewer can move a clip's bounds outside the detected window. The preview
# then widens to cover the trim, so the clip keeps playing from it instead of
# range-seeking the session original (GBs of HEVC that phones often cannot
# start). A trim inside the detected window keeps the same file name.
PREVIEW_TRIM_PAD_S = 1.0
PREVIEW_MAX_SPAN_S = 60.0  # The Mac agent renders at most 60 s.
_WINDOW_SLOP_S = 0.05  # Same tolerance as the triage player.


def preview_window(
    start_s: float,
    end_s: float,
    trimmed_start_s: Optional[float] = None,
    trimmed_end_s: Optional[float] = None,
) -> tuple[float, float]:
    """Source seconds a candidate's preview covers: its window plus any trim beyond it."""
    start, end = float(start_s), float(end_s)
    if trimmed_start_s is None or trimmed_end_s is None:
        return start, end
    trim_start, trim_end = float(trimmed_start_s), float(trimmed_end_s)
    low = start if trim_start >= start - _WINDOW_SLOP_S else max(0.0, trim_start - PREVIEW_TRIM_PAD_S)
    high = end if trim_end <= end + _WINDOW_SLOP_S else trim_end + PREVIEW_TRIM_PAD_S
    if high - low > PREVIEW_MAX_SPAN_S:
        low, high = max(0.0, trim_start - PREVIEW_TRIM_PAD_S), trim_end + PREVIEW_TRIM_PAD_S
        if high - low > PREVIEW_MAX_SPAN_S:
            low, high = trim_start, trim_end
    return low, high


def candidate_window(cand: SessionClipCandidate) -> tuple[float, float]:
    return preview_window(cand.start_s, cand.end_s, cand.trimmed_start_s, cand.trimmed_end_s)


# Current version first: a legacy rendition serves until the current one replaces it.
SERVED_VERSIONS = (PREVIEW_VERSION, *LEGACY_PREVIEW_VERSIONS)


def preview_identity(start_s: float, end_s: float, version: int) -> str:
    """One rendition of one window: the ``w`` of a preview URL and the tail of its file name."""
    return f"{_ms(start_s)}-{_ms(end_s)}-v{int(version)}"


def _preview_name(candidate_id: int, start_s: float, end_s: float, version: int) -> tuple[str, str]:
    return f"{int(candidate_id) % 256:02x}", f"{int(candidate_id)}-{preview_identity(start_s, end_s, version)}.mp4"


def preview_path(
    candidate_id: int, start_s: float, end_s: float, version: int = PREVIEW_VERSION
) -> Path:
    shard, name = _preview_name(candidate_id, start_s, end_s, version)
    return _root() / shard / name


def window_files(
    candidate_id: int, start_s: float, end_s: float, versions: tuple[int, ...] = SERVED_VERSIONS
) -> list[Path]:
    """Every acceptable file for a window, current version first."""
    return [preview_path(candidate_id, start_s, end_s, version) for version in versions]


class PreviewTarget(NamedTuple):
    """What a preview request may serve: one window of one file owner, in these versions."""

    candidate_id: int
    owner_id: int
    start_s: float
    end_s: float
    versions: tuple[int, ...]


def preview_target(cand: SessionClipCandidate, w: Optional[str] = None) -> PreviewTarget:
    """The renditions a request may serve.

    ``w`` (from ``preview_fields``) pins the window and version the client
    timed its playback against: a URL from before a retrim or a re-render
    names nothing current and must not serve other bytes under that URL.
    A request without ``w`` (older links) takes the current window.
    """
    start_s, end_s = candidate_window(cand)
    versions = SERVED_VERSIONS if w is None else tuple(
        version for version in SERVED_VERSIONS if w == preview_identity(start_s, end_s, version)
    )
    return PreviewTarget(cand.id, cand.assignment_parent_id or cand.id, start_s, end_s, versions)


def _local_preview(target: PreviewTarget) -> Optional[tuple[int, Path]]:
    for version in target.versions:
        path = preview_path(target.owner_id, target.start_s, target.end_s, version)
        if path.is_file() and not path.is_symlink():
            return version, path
    return None


def existing_preview(cand: SessionClipCandidate) -> Optional[Path]:
    """The preview file for the candidate's current window, if rendered.

    A legacy-version file serves until the current version replaces it.
    """
    found = _local_preview(preview_target(cand))
    return found[1] if found else None


def _tier_manifest_path() -> Path:
    return _root() / ".b2tier.json"


_manifest_cache: dict = {"stat": None, "data": {}}


def _tier_manifest_load() -> dict[str, float]:
    """Warm-tier presence manifest: B2 key -> upload epoch. Best effort.

    Returns the shared cached mapping, NOT a copy: callers must treat it as
    read-only (all updates go through _tier_manifest_store, which atomically
    swaps in a new object — safe for concurrent readers).
    """
    try:
        st = _tier_manifest_path().stat()
        stat = (st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if stat == _manifest_cache["stat"]:
        return _manifest_cache["data"]
    try:
        raw = _tier_manifest_path().read_text()
    except OSError:
        return {}
    try:
        data = json.loads(raw or "{}")
    except ValueError:
        return {}
    out: dict[str, float] = {}
    if isinstance(data, dict):
        for key, value in data.items():
            if isinstance(key, str) and key.startswith(PREVIEW_B2_PREFIX + "/") and isinstance(value, (int, float)):
                out[key] = float(value)
    _manifest_cache["stat"] = stat
    _manifest_cache["data"] = out
    return out


def _tier_manifest_store(manifest: dict[str, float]) -> None:
    try:
        _root().mkdir(parents=True, exist_ok=True)
        tmp = _tier_manifest_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(manifest))
        os.replace(tmp, _tier_manifest_path())
        try:
            st = _tier_manifest_path().stat()
            _manifest_cache["stat"] = (st.st_mtime_ns, st.st_size)
            _manifest_cache["data"] = dict(manifest)
        except OSError:
            pass
    except OSError:
        pass


def _tier_manifest_add(key: str) -> None:
    try:
        with open(_root() / ".b2tier.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            # Copy-on-write: readers may hold the cached object.
            manifest = dict(_tier_manifest_load())
            if key in manifest:
                return  # already recorded; skip the rewrite
            manifest[key] = time.time()
            _tier_manifest_store(manifest)
    except OSError:
        pass


def _tier_manifest_drop_candidate(candidate_id: int) -> None:
    """Forget every warm-tier key of a finished candidate. Best effort."""
    try:
        with open(_root() / ".b2tier.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            manifest = _tier_manifest_load()
            prefix = f"{PREVIEW_B2_PREFIX}/{int(candidate_id) % 256:02x}/{int(candidate_id)}-"
            pruned = {k: v for k, v in manifest.items() if not k.startswith(prefix)}
            if len(pruned) != len(manifest):
                _tier_manifest_store(pruned)
    except OSError:
        pass


def _tier_manifest_has(key: str) -> bool:
    return key in _tier_manifest_load()


def preview_b2_key(
    candidate_id: int, start_s: float, end_s: float, version: int = PREVIEW_VERSION
) -> str:
    """B2 warm-tier key for a candidate window (same sharding as local)."""
    shard, name = _preview_name(candidate_id, start_s, end_s, version)
    return f"{PREVIEW_B2_PREFIX}/{shard}/{name}"


def window_b2_keys(
    candidate_id: int, start_s: float, end_s: float, versions: tuple[int, ...] = SERVED_VERSIONS
) -> list[str]:
    """Every acceptable warm-tier key for a window, current version first.

    A legacy-version copy keeps serving until the current version replaces it.
    """
    return [preview_b2_key(candidate_id, start_s, end_s, version) for version in versions]


def warm_preview_key(
    candidate_id: int, start_s: float, end_s: float, versions: tuple[int, ...] = SERVED_VERSIONS
) -> Optional[str]:
    """The recorded warm-tier copy for a window, if any (manifest only, no network)."""
    manifest = _tier_manifest_load()
    return next((key for key in window_b2_keys(candidate_id, start_s, end_s, versions) if key in manifest), None)


def _b2_client():
    """Preview-tier S3 client (dedicated least-privilege credential), or None.

    Cached by credential fingerprint; returns None (tier inactive) when the
    PREVIEW_B2_* credential or bucket is not configured. Never raises.
    """
    global _b2_upload_client, _b2_upload_fingerprint
    try:
        settings = get_settings()
        if (
            not settings.preview_b2_key_id
            or not settings.preview_b2_key_secret
            or not settings.preview_b2_region
            or not settings.preview_b2_bucket
        ):
            return None
        fingerprint = (
            settings.preview_b2_key_id,
            settings.preview_b2_region,
            settings.preview_b2_endpoint_url or "",
            settings.preview_b2_bucket.strip().lower(),
        )
    except Exception:
        return None
    try:
        with _b2_client_lock:
            if _b2_upload_client is None or _b2_upload_fingerprint != fingerprint:
                import boto3
                from botocore.config import Config

                _, region, _, bucket = fingerprint
                endpoint = settings.preview_b2_endpoint_url or f"https://s3.{region}.backblazeb2.com"
                _b2_upload_client = boto3.client(
                    "s3",
                    endpoint_url=endpoint,
                    region_name=region,
                    aws_access_key_id=settings.preview_b2_key_id,
                    aws_secret_access_key=settings.preview_b2_key_secret,
                    config=Config(connect_timeout=10, read_timeout=120, retries={"total_max_attempts": 2}),
                )
                _b2_upload_fingerprint = fingerprint
        return _b2_upload_client
    except Exception as exc:
        logger.warning("clip previews: B2 client unavailable (%s)", type(exc).__name__)
        return None


def _preview_bucket() -> str:
    bucket = (get_settings().preview_b2_bucket or "").strip().lower()
    if not bucket:
        raise ValueError("preview B2 bucket not configured")
    return bucket


def b2_tier_enabled() -> bool:
    """True when previews can be tiered to (and served from) B2.

    Same gate as durable playback (remote playback must be configured), plus
    the dedicated preview credential — so a local-only deployment, or one
    whose upload key cannot cover this prefix, never depends on the tier.
    """
    try:
        from app.services.browser_upload import remote_playback_configured

        if not remote_playback_configured():
            return False
        _preview_bucket()
        return _b2_client() is not None
    except Exception:
        return False


def b2_copy_exists(key: str) -> Optional[bool]:
    """HEAD the warm-tier copy. None when the tier is inactive/unreachable.

    A hit is recorded in the presence manifest (heals a manifest lost
    out-of-band); callers must still handle a presign failure or a copy
    deleted between HEAD and GET via their normal fallback.
    """
    client = _b2_client()
    if client is None:
        return None
    try:
        bucket = _preview_bucket()
        client.head_object(Bucket=bucket, Key=key)
        _tier_manifest_add(key)
        return True
    except Exception as exc:
        if type(exc).__name__ in ("ClientError", "NoSuchKey", "404") or "404" in str(exc):
            return False
        logger.warning("clip previews: B2 HEAD failed (%s)", type(exc).__name__)
        return None


def ensure_b2_copy(path: Path, key: str) -> bool:
    """Upload a local preview to the warm tier unless already present.

    Best effort: returns False (never raises) when the tier is inactive or
    the provider fails, so local serving is never held hostage by B2.
    """
    present = b2_copy_exists(key)
    if present is not False:
        if present:
            _tier_manifest_add(key)
        return bool(present)
    client = _b2_client()
    if client is None:
        return False
    try:
        bucket = _preview_bucket()
        size = path.stat().st_size
        if size <= 0 or size > MAX_PREVIEW_BYTES:
            return False
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        client.upload_file(
            str(path), bucket, key,
            ExtraArgs={"ContentType": "video/mp4", "Metadata": {"sha256": digest}},
        )
        _tier_manifest_add(key)
        return True
    except Exception as exc:
        logger.warning("clip previews: B2 upload failed for %s (%s)", key, type(exc).__name__)
        return False


def presigned_b2_preview(key: str) -> Optional[str]:
    """Short-lived GET URL for a warm-tier copy, signed by the tier credential."""
    client = _b2_client()
    if client is None:
        return None
    try:
        bucket = _preview_bucket()
        url = client.generate_presigned_url(
            "get_object",
            Params={"Bucket": bucket, "Key": key},
            ExpiresIn=min(PREVIEW_SERVE_TTL_S, 300),
        )
        return url or None
    except Exception as exc:
        logger.warning("clip previews: B2 presign failed (%s)", type(exc).__name__)
        return None


def delete_b2_copy(key: str) -> bool:
    """Delete a warm-tier copy. Best effort, never raises."""
    client = _b2_client()
    if client is None:
        return False
    try:
        bucket = _preview_bucket()
        client.delete_object(Bucket=bucket, Key=key)
        return True
    except Exception as exc:
        logger.warning("clip previews: B2 delete failed for %s (%s)", key, type(exc).__name__)
        return False


class FoundPreview(NamedTuple):
    version: int
    path: Optional[Path]  # hot copy on local disk
    b2_key: Optional[str]  # else the warm-tier copy


def find_preview(target: PreviewTarget, *, verify_warm: bool = False) -> Optional[FoundPreview]:
    """The copy that serves ``target``: the local file, else the warm-tier copy.

    The presence manifest gates the warm tier, so only recorded copies are
    advertised or signed. ``verify_warm`` adds one HEAD per version on a
    manifest miss (heals a manifest lost out-of-band). Needs no database.
    """
    local = _local_preview(target)
    if local is not None:
        return FoundPreview(local[0], local[1], None)
    if not target.versions or not b2_tier_enabled():
        return None
    window = (target.owner_id, target.start_s, target.end_s)
    key = warm_preview_key(*window, target.versions)
    if key is None and verify_warm:
        key = next((k for k in window_b2_keys(*window, target.versions) if b2_copy_exists(k) is True), None)
    if key is None:
        return None
    return FoundPreview(int(_NAME_RE.match(PurePosixPath(key).name)[4]), None, key)


def preview_url(target: PreviewTarget, version: int) -> str:
    return (
        f"/api/v1/clip-triage/candidates/{target.candidate_id}/preview"
        f"?w={preview_identity(target.start_s, target.end_s, version)}"
    )


def preview_fields(cand: SessionClipCandidate) -> dict[str, Any]:
    """API fields: the preview covers [preview_start_s, preview_end_s] of the source timeline.

    The URL names the window and rendition it plays, and the serve route
    answers only for that pair: a client that keeps previews by URL (or a
    stale queue page) never times a new window's bytes against old seconds.
    """
    target = preview_target(cand)
    found = find_preview(target)
    if found is None:
        return {"preview_url": None, "preview_start_s": None, "preview_end_s": None}
    return {
        "preview_url": preview_url(target, found.version),
        "preview_start_s": target.start_s,
        "preview_end_s": target.end_s,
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


def _disk_budget(tier_on: bool) -> int:
    return PREVIEW_DISK_BUDGET_BYTES if tier_on else LOCAL_PREVIEW_DISK_BUDGET_BYTES


def _render_threshold(budget: int) -> int:
    # Leave room for a render before claiming work. Cleanup uses the same
    # threshold so the warm tier starts rotating before publication is blocked.
    return budget - min(MAX_PREVIEW_BYTES, budget // 16)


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


def _claims_dir() -> Path:
    return _root() / ".claims"  # dot-prefixed: never swept as a preview shard


@contextmanager
def _claims_locked():
    """Every read-modify-write of a lease happens under this one flock."""
    with open(_root() / ".claims.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _claim(candidate_id: int, now: float) -> Optional[str]:
    """Lease one window's render for JOB_CLAIM_TTL_S (wall-clock now).

    Leases are files on the volume both uvicorn workers share, taken under
    one flock, so a poll served by either worker sees the other's lease.
    Returns the lease's token (kept in the file), or None when it is taken.
    """
    claims = _claims_dir()
    claims.mkdir(parents=True, exist_ok=True)
    path = claims / str(int(candidate_id))
    with _claims_locked():
        try:
            if path.stat().st_mtime + JOB_CLAIM_TTL_S > now:
                return None
        except FileNotFoundError:
            pass
        token = secrets.token_hex(16)
        path.write_text(token)
        os.utime(path, (now, now))
        return token


def _release(candidate_id: int, token: Optional[str]) -> None:
    """Drop the lease if it is still the one `token` names.

    A render that outlived its lease must not drop the lease another render
    took over since. No token (an agent that predates lease tokens) releases
    nothing; the lease expires on its own. Best effort, like expiry.
    """
    if not token:
        return
    path = _claims_dir() / str(int(candidate_id))
    try:
        with _claims_locked():
            if path.read_text() == token:
                path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        logger.warning("Preview lease %s not released; it expires on its own", candidate_id)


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
    renders_current: bool = False,
) -> list[dict[str, Any]]:
    """Unfinished review windows without a preview, newest recording first.

    Only an agent that renders the current version also gets windows that
    still hold a legacy-version file: an older agent would just redo them.
    """
    from app.services import session_videos as sv_service

    global _scan_offset
    limit = max(1, min(int(limit), MAX_JOBS_PER_POLL))
    # Avoid spending a full render on a file the upload route cannot stage.
    root = _root()
    volume = root
    while not volume.exists() and volume != volume.parent:
        volume = volume.parent
    if shutil.disk_usage(volume).free < MIN_FREE_DISK_BYTES:
        return []
    tier_on = b2_tier_enabled()
    threshold = _render_threshold(_disk_budget(tier_on))
    if disk_bytes(threshold) >= threshold:
        return []
    query = (
        select(
            SessionClipCandidate.id,
            SessionClipCandidate.start_s,
            SessionClipCandidate.end_s,
            SessionClipCandidate.trimmed_start_s,
            SessionClipCandidate.trimmed_end_s,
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
    # Windows served only by a legacy-version file are re-rendered once no
    # scanned window lacks a preview altogether.
    upgrades: list[Any] = []
    manifest = _tier_manifest_load() if tier_on else {}

    def available(cid: int, start: float, end: float, version: int) -> bool:
        shard, name = _preview_name(cid, start, end, version)
        return f"{PREVIEW_B2_PREFIX}/{shard}/{name}" in manifest or (root / shard / name).is_file()

    wrapped = _scan_offset == 0
    try:
        for _ in range(JOB_SCAN_PAGES):
            rows = db.execute(query.offset(_scan_offset)).all()
            db.rollback()  # no connection held while presigning
            if not rows:
                if wrapped:
                    break
                _scan_offset, wrapped = 0, True
                continue
            for raw in rows:
                if len(jobs) >= limit:
                    break
                # Review window: the detected window plus any trim beyond it.
                cid, raw_start, raw_end, trim_start, trim_end, *rest = raw
                row = (cid, *preview_window(raw_start, raw_end, trim_start, trim_end), *rest)
                if available(cid, row[1], row[2], PREVIEW_VERSION):
                    continue
                if any(available(cid, row[1], row[2], v) for v in LEGACY_PREVIEW_VERSIONS):
                    # Served by a legacy copy, local or evicted to the warm tier.
                    if renders_current and len(upgrades) < limit:
                        upgrades.append(row)
                    continue
                job = _preview_job(row, now, personal_target)
                if job is not None:
                    jobs.append(job)
            if jobs:
                break  # stay on this page: it may still hold unrendered rows
            _scan_offset += len(rows)
        for row in upgrades[: limit - len(jobs)]:
            job = _preview_job(row, now, personal_target)
            if job is not None:
                jobs.append(job)
    except sv_service.SessionsStorageUnavailable:
        pass
    return jobs


def _preview_job(
    row: Any, now: float, personal_target: dict[str, int] | None
) -> Optional[dict[str, Any]]:
    """Claim one scanned window and describe its render; None when not needed now.

    Raises SessionsStorageUnavailable (claim released) when the source cannot be signed.
    """
    from app.services import session_videos as sv_service

    cid, start_s, end_s, bucket, key, etag, transfer, video_id, revision, meta, status, diver_id = row
    lease = _claim(cid, now)
    if lease is None:
        return None
    try:
        url = sv_service.presign_get(bucket, key, SOURCE_URL_TTL_S, if_match=etag or None)
    except sv_service.SessionsStorageUnavailable:
        _release(cid, lease)
        raise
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
    return {
        "candidate_id": cid,
        "start_s": start_s,
        "end_s": end_s,
        "color_transfer": transfer,
        "source_etag": etag,
        "source_url": url,
        "lease": lease,  # echoed on upload so only this render releases it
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


def staging_dir() -> Path:
    path = _root() / ".staging"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _probe_h264(path: Path) -> int:
    """Validate a staged preview; returns its long side in pixels."""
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
    long_side = max(int(stream.get("width") or 0), int(stream.get("height") or 0))
    if long_side > 1920:
        raise ValueError("Preview resolution too large")
    return long_side


def publish_preview(
    db: Session, *, candidate_id: int, start_s: float, end_s: float, staged: Path,
    lease: Optional[str] = None,
) -> Optional[Path]:
    """Validate a staged upload and atomically publish it for the candidate's window.

    Returns the file now serving the window, or None when a current-version
    copy in the warm tier already serves it (a heavy upload is then dropped).
    Raises LookupError when the candidate is gone or its window changed (the
    render is stale), ValueError when the file is not a usable preview, and
    OSError (ENOSPC) when the disk budget is exhausted. The staged file is
    always consumed.
    """
    try:
        cand = db.get(SessionClipCandidate, candidate_id)
        window = candidate_window(cand) if cand is not None else None
        db.rollback()
        if window is None or _ms(window[0]) != _ms(start_s) or _ms(window[1]) != _ms(end_s):
            raise LookupError("Candidate window changed")
        light = _probe_h264(staged) <= PREVIEW_MAX_LONG_SIDE
        version = PREVIEW_VERSION if light else LEGACY_PREVIEW_VERSIONS[0]
        size = staged.stat().st_size
        target = preview_path(candidate_id, start_s, end_s, version)
        target.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(staged, 0o644)  # nginx re-serves it via X-Accel-Redirect
        # Budget check + publish are one critical section across threads and
        # worker processes, so concurrent uploads cannot both slip under the cap.
        tier_on = b2_tier_enabled()
        budget = _disk_budget(tier_on)
        with open(_root() / ".publish.lock", "a") as lock:  # never swept by cleanup
            fcntl.flock(lock, fcntl.LOCK_EX)
            # Checked under the lock: a concurrent light upload may have just landed.
            # Never trade a light file for a heavy one, even one evicted to the warm tier.
            current = preview_path(candidate_id, start_s, end_s)
            if not light and current.is_file():
                return current
            if not light and tier_on and _tier_manifest_has(preview_b2_key(candidate_id, start_s, end_s)):
                return None
            replacing = sum(
                p.stat().st_size for p in target.parent.glob(f"{int(candidate_id)}-*.mp4") if p.is_file()
            )
            if disk_bytes(budget) - replacing + size > budget:
                raise OSError(28, "Preview disk budget exhausted")
            os.replace(staged, target)
            for sibling in target.parent.glob(f"{int(candidate_id)}-*.mp4"):
                if sibling != target:
                    sibling.unlink(missing_ok=True)
        return target
    finally:
        staged.unlink(missing_ok=True)
        _release(candidate_id, lease)


def cleanup_previews(db: Session, *, limit: int = CLEANUP_BATCH) -> int:
    """Remove previews nobody will review again; bounded per pass. Returns files removed.

    Kept: candidates still pending, or kept but not yet published as a dive
    (the incomplete tab reviews them too), whose review window still matches.

    When the hot cache is still over budget afterwards, the oldest local
    files are evicted by mtime. A configured warm tier also frees render
    headroom before reaching the cap and retains a copy of each evicted
    preview.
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
    claims = _claims_dir()  # leases a crashed render never released
    if claims.is_dir() and not claims.is_symlink():
        for entry in os.scandir(claims):
            try:
                if entry.is_file(follow_symlinks=False) and now - entry.stat().st_mtime > JOB_CLAIM_TTL_S:
                    with _claims_locked():
                        # Re-read under the lock: another worker may have taken
                        # the lease over since the scan, and its lease must stay.
                        if now - os.stat(entry.path).st_mtime > JOB_CLAIM_TTL_S:
                            os.unlink(entry.path)
            except FileNotFoundError:
                pass
    batch: list[tuple[int, Path]] = []

    def _flush() -> int:
        ids = list({cid for cid, _ in batch})
        live = {
            cid: preview_window(start_s, end_s, trim_start, trim_end)
            for cid, start_s, end_s, trim_start, trim_end in db.execute(
                select(
                    SessionClipCandidate.id, SessionClipCandidate.start_s, SessionClipCandidate.end_s,
                    SessionClipCandidate.trimmed_start_s, SessionClipCandidate.trimmed_end_s,
                )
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
            if window is None or path not in window_files(cid, *window):
                try:
                    path.unlink()
                    gone += 1
                except FileNotFoundError:
                    pass
                else:
                    _drop_finished_b2_copy(cid)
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
    if removed < limit:
        removed += _evict_over_budget_lru(limit - removed)
    return removed


def _drop_finished_b2_copy(candidate_id: int) -> None:
    """Best-effort delete of every warm-tier key for a finished candidate."""
    if not b2_tier_enabled():
        return
    _tier_manifest_drop_candidate(candidate_id)
    client = _b2_client()
    if client is None:
        return
    try:
        bucket = _preview_bucket()
    except ValueError:
        return
    shard = f"{int(candidate_id) % 256:02x}"
    prefix = f"{PREVIEW_B2_PREFIX}/{shard}/{int(candidate_id)}-"
    try:
        token = None
        while True:
            kwargs = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": 100}
            if token:
                kwargs["ContinuationToken"] = token
            page = client.list_objects_v2(**kwargs)
            for obj in page.get("Contents") or []:
                try:
                    client.delete_object(Bucket=bucket, Key=obj["Key"])
                except Exception:
                    pass
            token = page.get("NextContinuationToken")
            if not page.get("IsTruncated") or not token:
                break
    except Exception as exc:
        logger.warning("clip previews: B2 finished-copy delete failed (%s)", type(exc).__name__)


def _evict_over_budget_lru(limit: int) -> int:
    """Keep room for new renders by evicting a bounded window of old previews.

    With a warm tier, every eviction requires a confirmed copy. With local
    storage alone, only evict if the hard cap has already been exceeded.
    """
    global _lru_shard_cursor
    tier_on = b2_tier_enabled()
    budget = _disk_budget(tier_on)
    threshold = _render_threshold(budget) if tier_on else budget + 1
    used = disk_bytes(budget + MAX_PREVIEW_BYTES)
    if used < threshold:
        return 0
    root = _root()
    if root.is_symlink() or not root.is_dir():
        return 0
    # Rotating window: S consecutive shards per pass (wrap), streaming
    # readdir-order take capped per shard and in total. No sorting of
    # listings; only the bounded window is sorted, by mtime.
    window: list[tuple[float, int, Path]] = []
    try:
        for i in range(PREVIEW_LRU_SHARDS_PER_PASS):
            if len(window) >= PREVIEW_LRU_WINDOW:
                break
            shard = f"{(_lru_shard_cursor + i) % _SHARD_COUNT:02x}"
            shard_dir = root / shard
            try:
                it = os.scandir(shard_dir)
            except OSError:
                continue
            with it:
                taken = 0
                for entry in it:
                    if taken >= PREVIEW_LRU_PER_SHARD or len(window) >= PREVIEW_LRU_WINDOW:
                        break
                    try:
                        if not entry.is_file(follow_symlinks=False):
                            continue
                        name = entry.name
                        if not _NAME_RE.match(name):
                            continue
                        st = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    window.append((st.st_mtime, st.st_size, shard_dir / name))
                    taken += 1
    except OSError:
        return 0
    _lru_shard_cursor = (_lru_shard_cursor + PREVIEW_LRU_SHARDS_PER_PASS) % _SHARD_COUNT
    evicted = 0
    evicted_bytes = 0
    # Failed copies also count against the pass, so a provider outage cannot
    # turn one maintenance tick into hundreds of network attempts.
    attempts = min(limit, PREVIEW_B2_BACKFILL_BATCH) if tier_on else limit
    for _, size, path in sorted(window, key=lambda item: item[0])[:attempts]:
        if used - evicted_bytes < threshold:
            break
        match = _NAME_RE.match(path.name)
        if tier_on and match is not None:
            key = f"{PREVIEW_B2_PREFIX}/{path.parent.name}/{path.name}"
            if not ensure_b2_copy(path, key):
                continue
        try:
            path.unlink()
            evicted += 1
            evicted_bytes += size
        except FileNotFoundError:
            continue
    if evicted:
        logger.info(
            "clip previews: LRU-evicted %d local preview(s) (%d bytes) to free render capacity",
            evicted, evicted_bytes)
    return evicted


def backfill_missing_b2_previews(
    db: Session,
    *,
    limit: int = PREVIEW_B2_BACKFILL_BATCH,
    max_checks: int = PREVIEW_B2_BACKFILL_CHECKS,
    page_size: int = PREVIEW_B2_BACKFILL_PAGE,
) -> int:
    """Upload local previews of live candidates missing a warm-tier copy.

    DB-driven: one id-ordered candidate page per pass (cursor with wrap), so
    examined rows, retained rows, the single candidate query, local file
    checks and provider calls (max_checks HEADs) are all capped per pass —
    no directory walk at all. The manifest skips already-tiered files
    without a HEAD. Uploads stop at ``limit``.
    Returns the number of copies uploaded.
    """
    global _backfill_candidate_after
    if not b2_tier_enabled():
        return 0
    manifest = _tier_manifest_load()
    bounded = max(1, min(int(page_size), PREVIEW_B2_BACKFILL_PAGE_MAX))
    # DB-driven page: the id cursor rotates with wrap, so examined rows,
    # retained rows, the single candidate query and local file checks stay
    # capped per pass while every live candidate is eventually examined.
    try:
        rows = list(
            db.execute(
                select(
                    SessionClipCandidate.id,
                    SessionClipCandidate.assignment_parent_id,
                    SessionClipCandidate.start_s,
                    SessionClipCandidate.end_s,
                    SessionClipCandidate.trimmed_start_s,
                    SessionClipCandidate.trimmed_end_s,
                )
                .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
                .where(
                    SessionClipCandidate.id > _backfill_candidate_after,
                    SessionVideo.deleted_at.is_(None),
                    _needs_preview(SessionClipCandidate),
                )
                .order_by(SessionClipCandidate.id.asc())
                .limit(bounded)
            ).all()
        )
    except (OperationalError, ProgrammingError):
        db.rollback()
        return 0
    db.rollback()
    if not rows:
        _backfill_candidate_after = 0
        return 0
    _backfill_candidate_after = max(r[0] for r in rows)
    if len(rows) < bounded:
        # Last page of the sweep: restart from the head next time.
        _backfill_candidate_after = 0
    uploaded = 0
    checked = 0
    for cand_id, parent_id, start_s, end_s, trim_start, trim_end in rows:
        if uploaded >= limit or checked >= max_checks:
            break
        pid = parent_id or cand_id
        path = preview_path(pid, *preview_window(start_s, end_s, trim_start, trim_end))
        if not path.is_file() or path.is_symlink():
            continue
        key = f"{PREVIEW_B2_PREFIX}/{path.parent.name}/{path.name}"
        if key in manifest:
            continue
        checked += 1
        try:
            if ensure_b2_copy(path, key):
                uploaded += 1
        except Exception:
            pass
    return uploaded


def reclaim_finished_b2_previews(db: Session, *, limit: int = PREVIEW_B2_RECLAIM_BATCH) -> int:
    """Delete warm-tier copies whose candidate no longer needs a preview.

    Only copies last modified beyond PREVIEW_B2_GRACE_S are deleted, so a
    just-finished triage still replays from the edge cache. Bounded per pass.
    Listings rotate via a StartAfter cursor (wrapping on completion), so a
    capped page can never starve later keys. Returns the number deleted.
    """
    global _preview_reclaim_start_after
    if not b2_tier_enabled():
        return 0
    client = _b2_client()
    if client is None:
        return 0
    try:
        bucket = _preview_bucket()
        kwargs: dict = {
            "Bucket": bucket,
            "Prefix": PREVIEW_B2_PREFIX + "/",
            "MaxKeys": PREVIEW_B2_LIST_MAX_KEYS,
        }
        if _preview_reclaim_start_after is not None:
            kwargs["StartAfter"] = _preview_reclaim_start_after
        page = client.list_objects_v2(**kwargs)
    except Exception as exc:
        logger.warning("clip previews: B2 reclaim listing failed (%s)", type(exc).__name__)
        return 0
    contents = page.get("Contents") or []
    if contents:
        _preview_reclaim_start_after = contents[-1].get("Key")
    if not page.get("IsTruncated"):
        _preview_reclaim_start_after = None
    now = time.time()
    keys: list[tuple[str, float]] = []
    for obj in page.get("Contents") or []:
        key = obj.get("Key") or ""
        match = _NAME_RE.match(PurePosixPath(key).name) if "/" in key else None
        if match is None:
            continue
        try:
            mtime = obj["LastModified"].timestamp()
        except (KeyError, AttributeError, TypeError):
            continue
        if now - mtime >= PREVIEW_B2_GRACE_S:
            keys.append((key, mtime))
        if len(keys) >= limit * 5:
            break
    if not keys:
        return 0
    ids = sorted({int(_NAME_RE.match(PurePosixPath(k).name).group(1)) for k, _ in keys})
    live_ids = {
        row[0]
        for row in db.execute(
            select(SessionClipCandidate.id)
            .join(SessionVideo, SessionVideo.id == SessionClipCandidate.session_video_id)
            .where(
                SessionClipCandidate.id.in_(ids),
                SessionVideo.deleted_at.is_(None),
                _needs_preview(SessionClipCandidate),
            )
        ).all()
    }
    db.rollback()
    deleted = 0
    dropped: set[int] = set()
    for key, _ in keys:
        if deleted >= limit:
            break
        cid = int(_NAME_RE.match(PurePosixPath(key).name).group(1))
        if cid in live_ids:
            continue
        try:
            client.delete_object(Bucket=bucket, Key=key)
            deleted += 1
            dropped.add(cid)
        except Exception:
            pass
    for cid in dropped:
        _tier_manifest_drop_candidate(cid)
    return deleted
