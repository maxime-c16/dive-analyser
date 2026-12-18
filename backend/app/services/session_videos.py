"""Shared sessions: B2 inbox -> session video (docs/features/SHARED_SESSIONS.md).

Arrival comes from B2 Event Notifications and from a periodic reconciliation
of the inbox prefix. Both call `ingest_object`, which is idempotent: the
(bucket, key) unique row is the identity, a conditional UPDATE claims the
probe, and another conditional UPDATE sends the owner notification once.

Metadata comes from ffprobe reading a short-lived presigned GET (range reads,
nothing is copied to the server). No SQL transaction is open while ffprobe or
B2 run. GPS tags are never read or stored. Signed URLs are never logged.
"""
from __future__ import annotations

import json
import logging
import subprocess
import threading
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from pathlib import PurePosixPath
from typing import Optional
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models.session import Session as TrainingSession
from app.models.session_video import SessionVideo
from app.models.user_auth import AppUser

logger = logging.getLogger(__name__)

LOCAL_TZ = ZoneInfo("Europe/Paris")
VIDEO_SUFFIXES = (".mov", ".mp4", ".m4v")
MAX_ATTEMPTS = 5
PROBE_STALE_AFTER = timedelta(minutes=15)
PROBE_TIMEOUT_SECONDS = 180
PROBE_URL_TTL_SECONDS = 600
# Bounds per reconciliation pass: listed keys and probes started.
RECONCILE_MAX_KEYS = 2000
RECONCILE_MAX_INGESTS = 20
# Rotation cursor across passes: inbox objects are never removed, so a pass
# that stops at the key budget resumes after the last listed key instead of
# re-scanning the head forever. Reset (wrap to the head) once a pass reaches
# the end of the listing. Process-local: overlapping processes converge
# through the idempotent ingest claim.
_reconcile_start_after: Optional[str] = None
_probe_slots = threading.BoundedSemaphore(2)
_download_checks = threading.BoundedSemaphore(4)


class SessionsStorageUnavailable(Exception):
    """The sessions bucket credential is missing or the provider failed."""


class SessionDownloadBusy(Exception):
    """All attachment probes in this worker are occupied."""


# --------------------------------------------------------------------- B2 ---

_client_lock = threading.Lock()
_client = None
_client_fingerprint = None


def _fingerprint():
    s = get_settings()
    key_id, secret = s.sessions_b2_key_id.strip(), s.sessions_b2_key_secret.strip()
    region = s.sessions_b2_region.strip()
    if not (key_id and secret and region and s.sessions_b2_bucket.strip()):
        return None
    endpoint = (s.sessions_b2_endpoint_url or f"https://s3.{region}.backblazeb2.com").strip()
    return key_id, secret, region, endpoint


def storage_client():
    """Cached S3 client for the sessions bucket (separate from media keys)."""
    global _client, _client_fingerprint
    fingerprint = _fingerprint()
    if fingerprint is None:
        raise SessionsStorageUnavailable("sessions bucket credential not configured")
    with _client_lock:
        if _client is None or _client_fingerprint != fingerprint:
            import boto3
            from botocore.config import Config

            key_id, secret, region, endpoint = fingerprint
            _client = boto3.client(
                "s3", endpoint_url=endpoint, region_name=region,
                aws_access_key_id=key_id, aws_secret_access_key=secret,
                config=Config(connect_timeout=5, read_timeout=30, retries={"total_max_attempts": 3},
                              signature_version="s3v4"),
            )
            _client_fingerprint = fingerprint
    return _client


def presign_get(bucket: str, key: str, ttl: int, *, content_type: str | None = None,
                download_name: str | None = None, if_match: str | None = None) -> str:
    params = {"Bucket": bucket, "Key": key}
    if content_type:
        params["ResponseContentType"] = content_type
    if download_name:
        params["ResponseContentDisposition"] = f'attachment; filename="{_safe_filename(download_name)}"'
    if if_match:
        clean_etag = if_match.strip().strip('"')
        if clean_etag:
            params["IfMatch"] = f'"{clean_etag}"'
    try:
        return storage_client().generate_presigned_url("get_object", Params=params, ExpiresIn=int(ttl))
    except SessionsStorageUnavailable:
        raise
    except Exception as exc:  # never include the URL or credential
        raise SessionsStorageUnavailable(type(exc).__name__) from None


def prepare_download(bucket: str, key: str, ttl: int) -> str:
    """Check the actual attachment URL without reading the original."""
    import requests

    if not _download_checks.acquire(blocking=False):
        raise SessionDownloadBusy
    try:
        url = presign_get(bucket, key, ttl, download_name=PurePosixPath(key).name)
        with requests.get(url, headers={"Range": "bytes=0-0"}, stream=True,
                          timeout=(3, 4), allow_redirects=False) as response:
            if (response.status_code != 206 or response.headers.get("Content-Length") != "1"
                    or not response.headers.get("Content-Range", "").startswith("bytes 0-0/")):
                raise SessionsStorageUnavailable("Attachment unavailable")
        return url
    except (requests.RequestException, OSError) as exc:
        raise SessionsStorageUnavailable(type(exc).__name__) from None
    finally:
        _download_checks.release()


def _safe_filename(name: str) -> str:
    cleaned = "".join(c for c in PurePosixPath(name).name if c.isalnum() or c in "._- ")
    return cleaned[:120] or "session.mov"


def is_session_video_key(key: str) -> bool:
    prefix = get_settings().sessions_b2_inbox_prefix
    return (
        bool(key)
        and key.startswith(prefix)
        and len(key) > len(prefix)
        and not key.endswith("/")
        and key.lower().endswith(VIDEO_SUFFIXES)
    )


# ------------------------------------------------------------------ probe ---

@dataclass
class ProbeResult:
    duration_seconds: Optional[float]
    recorded_at: Optional[datetime]  # aware
    video_codec: Optional[str]
    video_profile: Optional[str]
    codec_string: Optional[str]
    audio_codec_string: Optional[str]
    pix_fmt: Optional[str]
    color_transfer: Optional[str]
    width: Optional[int]
    height: Optional[int]
    fps: Optional[float]
    bit_rate: Optional[int]


def run_ffprobe(url: str) -> dict:
    """ffprobe over HTTP range reads. Errors never echo the signed URL."""
    with _probe_slots:
        try:
            completed = subprocess.run(
                ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", url],
                capture_output=True, text=True, timeout=PROBE_TIMEOUT_SECONDS, check=False,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError("ffprobe timed out") from None
        except OSError:
            raise RuntimeError("ffprobe unavailable") from None
    if completed.returncode != 0:
        raise RuntimeError(f"ffprobe exited {completed.returncode}")
    try:
        return json.loads(completed.stdout or "{}")
    except ValueError:
        raise RuntimeError("ffprobe output unreadable") from None


def _int(value) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _float(value) -> Optional[float]:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number and number >= 0 else None


def _rate(value) -> Optional[float]:
    try:
        fraction = Fraction(str(value))
    except (ValueError, ZeroDivisionError):
        return None
    return round(float(fraction), 3) if fraction > 0 else None


def parse_recorded_at(tags: dict) -> Optional[datetime]:
    """Apple's local creation date first (carries the offset), then UTC."""
    apple = (tags or {}).get("com.apple.quicktime.creationdate")
    if apple:
        try:
            return datetime.strptime(apple, "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            pass
    generic = (tags or {}).get("creation_time")
    if generic:
        try:
            parsed = datetime.fromisoformat(generic.replace("Z", "+00:00"))
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return None


_H264_PROFILES = {"Baseline": 66, "Constrained Baseline": 66, "Main": 77, "Extended": 88, "High": 100,
                  "High 10": 110, "High 4:2:2": 122, "High 4:4:4 Predictive": 244}
_HEVC_PROFILES = {"Main": (1, 6), "Main 10": (2, 4), "Main Still Picture": (3, 8), "Rext": (4, 16)}


def codec_string(stream: dict) -> Optional[str]:
    """RFC 6381 codecs value for MediaCapabilities/canPlayType."""
    name = stream.get("codec_name")
    profile = stream.get("profile") or ""
    level = _int(stream.get("level"))
    if name == "hevc":
        tag = stream.get("codec_tag_string") if stream.get("codec_tag_string") in ("hvc1", "hev1") else "hvc1"
        idc, compat = _HEVC_PROFILES.get(profile, (1, 6))
        return f"{tag}.{idc}.{compat}.L{level or 120}.B0"
    if name == "h264":
        idc = _H264_PROFILES.get(profile, 100)
        return f"avc1.{idc:02X}00{(level or 40):02X}"
    if name == "aac":
        return "mp4a.40.5" if profile == "HE-AAC" else "mp4a.40.2"
    if name == "av1":
        return "av01.0.08M.08"
    return None


def parse_probe(data: dict) -> ProbeResult:
    """Keep playback-relevant fields only; location tags are never read."""
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    video = next((s for s in streams if s.get("codec_type") == "video" and s.get("codec_name")), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio" and s.get("codec_name")), {})
    duration = _float(fmt.get("duration")) or _float(video.get("duration"))
    return ProbeResult(
        duration_seconds=round(duration, 3) if duration else None,
        recorded_at=parse_recorded_at(fmt.get("tags") or {}) or parse_recorded_at(video.get("tags") or {}),
        video_codec=(video.get("codec_name") or None),
        video_profile=(video.get("profile") or None),
        codec_string=codec_string(video) if video else None,
        audio_codec_string=codec_string(audio) if audio else None,
        pix_fmt=video.get("pix_fmt") or None,
        color_transfer=video.get("color_transfer") or None,
        width=_int(video.get("width")),
        height=_int(video.get("height")),
        fps=_rate(video.get("avg_frame_rate")) or _rate(video.get("r_frame_rate")),
        bit_rate=_int(fmt.get("bit_rate")),
    )


def local_day(recorded_at: Optional[datetime], fallback: datetime) -> tuple[datetime, date]:
    """UTC naive timestamp + Europe/Paris training day."""
    aware = recorded_at or (fallback if fallback.tzinfo else fallback.replace(tzinfo=timezone.utc))
    return aware.astimezone(timezone.utc).replace(tzinfo=None), aware.astimezone(LOCAL_TZ).date()


# ------------------------------------------------------------- ingestion ---

def resolve_owner(db: Session) -> Optional[AppUser]:
    email = get_settings().shared_sessions_owner_email.strip().lower()
    if not email:
        return None
    user = db.query(AppUser).filter(AppUser.email == email).first()
    return user if user is not None and user.is_active else None


def _get_or_create_row(db: Session, bucket: str, key: str, owner_id: int, size: Optional[int]) -> SessionVideo:
    row = db.query(SessionVideo).filter_by(bucket=bucket, object_key=key).first()
    if row is not None:
        return row
    row = SessionVideo(bucket=bucket, object_key=key, owner_user_id=owner_id, size_bytes=size, status="pending")
    db.add(row)
    try:
        db.commit()
    except IntegrityError:  # concurrent event/reconciliation created it
        db.rollback()
        row = db.query(SessionVideo).filter_by(bucket=bucket, object_key=key).one()
    return row


def _claim(db: Session, video_id: int) -> bool:
    now = datetime.utcnow()
    result = db.execute(
        update(SessionVideo)
        .where(
            SessionVideo.id == video_id,
            or_(
                SessionVideo.status == "pending",
                and_(SessionVideo.status == "probing", SessionVideo.claimed_at < now - PROBE_STALE_AFTER),
                and_(SessionVideo.status == "failed", SessionVideo.attempts < MAX_ATTEMPTS),
            ),
        )
        .values(status="probing", claimed_at=now, attempts=SessionVideo.attempts + 1, updated_at=now)
        .execution_options(synchronize_session=False)
    )
    db.commit()
    db.expire_all()  # Core UPDATE: never trust identity-map copies afterwards
    return result.rowcount == 1


def training_session_for(db: Session, day: date, recorded_at=None) -> TrainingSession:
    # Day identity is shared; callers authorize writes before entering here.
    from app.services.dive_access import unscoped_reads
    with unscoped_reads(db):
        return _training_session_for(db, day, recorded_at)


def _training_session_for(db: Session, day: date, recorded_at=None) -> TrainingSession:
    from app.services.session_calendar import matching_occurrence
    occurrence = matching_occurrence(db, recorded_at) if recorded_at else None
    # Lock the occurrence before creating its one shared session.
    if occurrence is not None:
        from app.models.calendar import EventOccurrence
        occurrence = db.query(EventOccurrence).filter_by(id=occurrence.id).with_for_update().one()
    criteria = dict(calendar_occurrence_id=occurrence.id) if occurrence else dict(date=day, calendar_occurrence_id=None)
    existing = db.query(TrainingSession).filter_by(**criteria).first()
    if existing is None:
        try:
            with db.begin_nested():
                existing = TrainingSession(date=day, calendar_occurrence_id=occurrence.id if occurrence else None,
                                           total_dives=0, total_personal_dives=0)
                db.add(existing)
                db.flush()
        except IntegrityError:
            existing = db.query(TrainingSession).filter_by(**criteria).one()
    if occurrence is not None:
        occurrence.filmed_session_id = existing.id
    return existing


def _recheck_detection_settlement(db: Session, video_id: int) -> None:
    """A video that settles without a detection job re-checks its session's
    "triage ready" alert (idempotent; the alert is otherwise sent only when a
    scan finishes). Never raises into ingestion."""
    try:
        from app.services import notification_service, session_detection
        video = db.get(SessionVideo, video_id)
        if video is None or video.session_id is None:
            return
        rows = session_detection.notify_session_ready_if_settled(
            db, session_id=video.session_id, owner_user_id=video.owner_user_id, recorded_date=video.recorded_date,
        )
        if rows:
            notification_service.fanout_in_background([row.id for row in rows])
    except Exception as exc:
        logger.warning("shared sessions: detection alert re-check skipped for video %s (%s)", video_id, type(exc).__name__)
        db.rollback()


def _mark_enqueue_retry(db: Session, video_id: int) -> None:
    """Persist an auto-detection retry marker after a transient enqueue failure.

    Called before the `ready` commit so the marker lands atomically with the
    transition. Only marks when a retry could succeed: auto-start enabled, the
    video eligible, and no job already tracked for this original (a tracked or
    deliberately failed job must never auto-retry). Never raises into ingestion.
    """
    from app.services import session_detection

    try:
        if not session_detection._auto_start_enabled():
            return
        video = db.get(SessionVideo, video_id)
        if video is None or video.status != "ready" or video.deleted_at is not None:
            return
        if not session_detection.eligible(video):
            return
        from app.models.session_clip_triage import SessionDetectionJob
        job = db.get(SessionDetectionJob, video_id)
        if job is not None and job.source_etag == video.etag:
            return
        video.detection_retry_at = datetime.utcnow()
    except Exception as exc:
        logger.warning("shared sessions: detection retry marker skipped for video %s (%s)",
                       video_id, type(exc).__name__)
        db.rollback()


def ingest_object(db: Session, key: str, *, size: Optional[int] = None,
                  event_time: Optional[datetime] = None) -> Optional[SessionVideo]:
    """Idempotently turn one inbox object into a ready session video.

    Returns the row (ready, failed or claimed by someone else), or None when
    the key is not a session video or no owner is configured.
    """
    settings = get_settings()
    bucket = settings.sessions_b2_bucket
    if not is_session_video_key(key):
        return None
    existing = db.query(SessionVideo).filter_by(bucket=bucket, object_key=key).first()
    if existing is not None and existing.status == "ready":
        try:
            from app.services import session_detection
            session_detection.auto_queue(db, existing.id)
        except Exception as exc:
            logger.warning("shared sessions: auto-detection reconcile skipped for video %s (%s)", existing.id, type(exc).__name__)
            db.rollback()
            # A transient failure here strands the video exactly like the
            # initial-enqueue failure below; the bounded retry pass recovers it.
            _mark_enqueue_retry(db, existing.id)
            db.commit()
        _notify_once(db, existing.id)
        return existing
    owner = resolve_owner(db)
    if owner is None:
        logger.warning("shared sessions: owner account missing; ingestion skipped")
        return None
    row = existing or _get_or_create_row(db, bucket, key, owner.id, size)
    video_id = row.id
    if not _claim(db, video_id):
        db.refresh(row)
        return row
    try:
        client = storage_client()
        head = client.head_object(Bucket=bucket, Key=key)
        url = presign_get(bucket, key, PROBE_URL_TTL_SECONDS)
        probe = parse_probe(run_ffprobe(url))
        if not probe.video_codec:
            raise RuntimeError("no video stream")
    except Exception as exc:
        message = str(exc) if isinstance(exc, (RuntimeError, SessionsStorageUnavailable)) else type(exc).__name__
        db.rollback()
        db.execute(update(SessionVideo).where(SessionVideo.id == video_id)
                   .values(status="failed", last_error=message[:200], updated_at=datetime.utcnow())
                   .execution_options(synchronize_session=False))
        db.commit()
        db.expire_all()
        logger.warning("shared sessions: probe failed for video %s (%s)", video_id, message[:80])
        _recheck_detection_settlement(db, video_id)
        return db.get(SessionVideo, video_id)

    fallback = head.get("LastModified") or event_time or datetime.now(timezone.utc)
    recorded_at, day = local_day(probe.recorded_at, fallback)
    row = db.get(SessionVideo, video_id)
    training = training_session_for(db, day, recorded_at)
    db.flush()
    # Lock order shared with detection: training session, then video, then job.
    from app.services import session_detection
    session_detection.lock_training_session(db, training.id)
    for field in ("duration_seconds", "video_codec", "video_profile", "codec_string", "audio_codec_string",
                  "pix_fmt", "color_transfer", "width", "height", "fps", "bit_rate"):
        setattr(row, field, getattr(probe, field))
    row.size_bytes = _int(head.get("ContentLength")) or size or row.size_bytes
    row.etag = (head.get("ETag") or "").strip('"')[:80] or None
    row.recorded_at, row.recorded_date = recorded_at, day
    row.session_id = training.id
    row.status, row.last_error, row.claimed_at = "ready", None, None
    queued = None
    try:
        with db.begin_nested():
            queued = session_detection.enqueue_in_transaction(db, row)
    except Exception as exc:
        logger.warning("shared sessions: auto-detection queue skipped for video %s (%s)", video_id, type(exc).__name__)
        # Ingestion stays resilient (`ready` still commits), but the missing
        # job is recorded atomically with that transition so the bounded
        # reconciliation pass can recover it without another B2 event.
        _mark_enqueue_retry(db, video_id)
    db.commit()
    logger.info("shared sessions: video %s ready (session %s)", video_id, training.id)
    if queued is None:
        # No scan for this video: it no longer holds back the session's alert.
        _recheck_detection_settlement(db, video_id)
    _notify_once(db, video_id)
    try:
        from app.services.session_images import extract_images
        from types import SimpleNamespace
        source = db.get(SessionVideo, video_id)
        snapshot = SimpleNamespace(**{key:getattr(source,key) for key in ('id','bucket','object_key','duration_seconds','color_transfer')})
        db.rollback()
        extract_images(snapshot)
    except Exception:
        logger.warning("Session images unavailable for video %s", video_id)
    return db.get(SessionVideo, video_id)


def ingest_in_background(key: str, size: Optional[int] = None, event_time: Optional[datetime] = None) -> None:
    """Webhook/reconciliation entry: own DB session, never raises."""
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        ingest_object(db, key, size=size, event_time=event_time)
    except Exception as exc:
        logger.error("shared sessions: ingestion failed (%s)", type(exc).__name__)
        db.rollback()
    finally:
        db.close()


def reconcile(db: Session) -> int:
    """List the inbox and ingest objects that are not ready. Bounded."""
    global _reconcile_start_after
    # First, and without storage: a "ready to triage" alert held for vectors is
    # released here even when no worker polls and the bucket cannot be reached.
    from app.services import notification_service, session_detection

    held: list = []
    session_detection.sweep_settlements(db, notifications=held)
    if held:
        notification_service.fanout_in_background([row.id for row in held])
    settings = get_settings()
    bucket, prefix = settings.sessions_b2_bucket, settings.sessions_b2_inbox_prefix
    client = storage_client()
    candidates: list[tuple[str, int, datetime]] = []
    token, listed = None, 0
    last_key, reached_end = None, False
    start_after = _reconcile_start_after
    while listed < RECONCILE_MAX_KEYS:
        kwargs = {"Bucket": bucket, "Prefix": prefix, "MaxKeys": 1000}
        if token:
            kwargs["ContinuationToken"] = token
        elif start_after is not None:
            kwargs["StartAfter"] = start_after
        page = client.list_objects_v2(**kwargs)
        objects = page.get("Contents") or []
        listed += len(objects)
        if objects:
            last_key = objects[-1]["Key"]
        keys = [o["Key"] for o in objects if is_session_video_key(o["Key"])]
        done = set()
        if keys:
            done = {k for (k,) in db.query(SessionVideo.object_key).filter(
                SessionVideo.bucket == bucket, SessionVideo.object_key.in_(keys),
                or_(SessionVideo.status == "ready",
                    and_(SessionVideo.status == "failed", SessionVideo.attempts >= MAX_ATTEMPTS)))}
        db.rollback()
        candidates += [(o["Key"], o.get("Size"), o.get("LastModified")) for o in objects
                       if is_session_video_key(o["Key"]) and o["Key"] not in done]
        token = page.get("NextContinuationToken")
        if not page.get("IsTruncated") or not token:
            reached_end = True
            break
    # Rotate: resume after the last listed key while the keyspace continues,
    # wrap back to the head once a pass reaches the end.
    _reconcile_start_after = None if reached_end else last_key
    started = 0
    for key, size, modified in candidates[:RECONCILE_MAX_INGESTS]:
        row = ingest_object(db, key, size=size, event_time=modified)
        started += 1 if row is not None else 0
    started += _resume_pending_session_notifications(db)
    return started


def _resume_pending_session_notifications(db: Session, limit: int = 3) -> int:
    """Resume group fan-out left incomplete by a capped notify pass.

    Sessions with a ready video whose notification never completed still
    hold a persisted account cursor; each pass advances a few of them.
    Bounded: at most `limit` sessions, each through the capped notify path.
    """
    from app.models.session import Session as TrainingSession
    from app.models.session_video import SessionVideo
    ids = [row[0] for row in db.query(TrainingSession.id).join(
        SessionVideo, SessionVideo.session_id == TrainingSession.id).filter(
        SessionVideo.status == 'ready',
        TrainingSession.calendar_occurrence_id.is_not(None),
        TrainingSession.calendar_notified_at.is_(None)).distinct().order_by(
        TrainingSession.id).limit(limit).all()]
    db.rollback()
    resumed = 0
    for session_id in ids:
        video = db.query(SessionVideo).filter_by(session_id=session_id, status='ready').order_by(
            SessionVideo.id).first()
        if video is None:
            continue
        try:
            from app.services.session_calendar import notify_session
            notify_session(db, video)
            resumed += 1
        except Exception as exc:
            db.rollback()
            logger.error("shared sessions: resume failed (%s)", type(exc).__name__)
    return resumed


_worker_stop: Optional[threading.Event] = None


def start_reconciler() -> Optional[threading.Event]:
    """Every SESSIONS_RECONCILE_SECONDS while the feature is on."""
    settings = get_settings()
    if not settings.shared_sessions_enabled:
        return None
    stop = threading.Event()

    def loop():
        if stop.wait(15):  # let startup finish first
            return
        while True:
            _reconcile_tick_exclusive()
            if stop.wait(max(60, settings.sessions_reconcile_seconds)):
                return

    threading.Thread(target=loop, name="session-reconciler", daemon=True).start()
    return stop


# Each uvicorn worker starts a reconciler; only one may run a pass at a time,
# or both would list the inbox and extract the same images with ffmpeg.
_RECONCILE_ADVISORY_KEY = 834929


def _reconcile_tick_exclusive() -> bool:
    """One reconciliation pass, skipped while another process holds the lock."""
    from sqlalchemy import text
    from app.database import engine

    connection = None
    try:
        if engine.dialect.name == "postgresql":
            connection = engine.connect()
            locked = bool(connection.execute(
                text("SELECT pg_try_advisory_lock(:key)"), {"key": _RECONCILE_ADVISORY_KEY}).scalar())
            connection.commit()
            if not locked:
                return False
            # A session-level lock survives commits; the unlock below ends it.
        _reconcile_tick()
        return True
    except Exception as exc:
        logger.error("shared sessions: reconciliation lock unavailable (%s)", type(exc).__name__)
        return False
    finally:
        if connection is not None:
            try:
                connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": _RECONCILE_ADVISORY_KEY})
                connection.commit()
            except Exception:
                pass
            connection.close()


def _reconcile_tick() -> None:
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        count = reconcile(db)
        if count:
            logger.info("shared sessions: reconciliation handled %s object(s)", count)
    except SessionsStorageUnavailable as exc:
        logger.warning("shared sessions: reconciliation skipped (%s)", str(exc)[:80])
    except Exception as exc:
        logger.error("shared sessions: reconciliation failed (%s)", type(exc).__name__)
    finally:
        db.rollback()
        try:
            from app.services import session_detection
            recovered = session_detection.retry_pending_auto_starts(db)
            if recovered:
                logger.info("shared sessions: detection retry queued %s video(s)", recovered)
        except Exception as exc:
            logger.warning("Detection retry skipped (%s)", type(exc).__name__)
        finally:
            db.rollback()
        try:
            from app.services.session_images import retry_missing_images
            retry_missing_images(db)
        except Exception as exc:
            logger.warning("Session image retries skipped (%s)", type(exc).__name__)
        finally:
            db.rollback()
        try:
            from app.services.session_clip_triage import reclaim_orphan_clip_objects
            reclaim_orphan_clip_objects(db)
        except Exception as exc:
            logger.warning("Clip orphan B2 reclaim skipped (%s)", type(exc).__name__)
        finally:
            db.rollback()
        try:
            from app.services.clip_previews import cleanup_previews
            cleanup_previews(db)
        except Exception as exc:
            logger.warning("Clip preview cleanup skipped (%s)", type(exc).__name__)
        finally:
            db.rollback()
        try:
            from app.services import clip_previews as _clip_previews

            # Warm-tier backfill keeps LRU-evicted previews playable from B2;
            # finished-copy reclaim drops B2 keys nobody will review again.
            _clip_previews.backfill_missing_b2_previews(db)
            _clip_previews.reclaim_finished_b2_previews(db)
        except Exception as exc:
            logger.warning("Clip preview B2 tiering skipped (%s)", type(exc).__name__)
        finally:
            db.rollback()
        try:
            from app.services.session_clip_triage import (
                reclaim_b2_backed_clip_originals,
                reclaim_orphan_clip_folders,
            )

            # Local session-clip originals are a cache of verified B2 bytes;
            # orphan staging folders are crash leftovers. Both bounded.
            reclaim_b2_backed_clip_originals(db)
            reclaim_orphan_clip_folders(db)
        except Exception as exc:
            logger.warning("Clip local-storage reclaim skipped (%s)", type(exc).__name__)
        finally:
            db.rollback()
            db.close()


# ---------------------------------------------------------- notification ---

def _format_size(size: Optional[int]) -> str:
    if not size:
        return ""
    gb = size / 1_000_000_000
    return f"{gb:.1f} Go".replace(".", ",") if gb >= 1 else f"{round(size / 1_000_000)} Mo"


def describe(video: SessionVideo) -> str:
    parts = [video.recorded_date.strftime("%d/%m/%Y") if video.recorded_date else ""]
    if video.duration_seconds:
        parts.append(f"{round(video.duration_seconds / 60)} min")
    parts.append(_format_size(video.size_bytes))
    return " · ".join(p for p in parts if p)


def _notify_once(db: Session, video_id: int) -> None:
    """Group fan-out once per session plus the owner one-shot per video.

    An attending member gets the session notification; the configured owner
    additionally gets their own arrival alert for every video (inbox + push
    unless already covered as a member, Telegram guest link always), even
    when they attend no group at all.
    """
    video = db.get(SessionVideo, video_id)
    covered = False
    if video and video.session_id:
        from app.services.session_calendar import notify_session
        notify_session(db, video)
        covered = _owner_covered_as_member(db, video)
    if covered:
        try:
            notify_owner_telegram(db, video)
        except Exception as exc:
            logger.error("shared sessions: owner telegram failed (%s)", type(exc).__name__)
            db.rollback()
        return
    result = db.execute(
        update(SessionVideo)
        .where(SessionVideo.id == video_id, SessionVideo.status == "ready", SessionVideo.notified_at.is_(None))
        .values(notified_at=datetime.utcnow())
        .execution_options(synchronize_session=False)
    )
    db.commit()
    db.expire_all()
    if result.rowcount != 1:
        return
    video = db.get(SessionVideo, video_id)
    try:
        notify_owner(db, video)
    except Exception as exc:
        logger.error("shared sessions: owner notification failed (%s)", type(exc).__name__)
        db.rollback()


def _owner_covered_as_member(db: Session, video: SessionVideo) -> bool:
    """Whether the owner already got this session's member notification.

    Asked against live membership (not notification rows) so owner rows —
    which now carry their session for deep-linking — can never masquerade
    as member coverage.
    """
    from app.models.session import Session as TrainingSession
    from app.models.user_auth import AppUser
    from app.services.session_calendar import occurrence_members
    training = db.get(TrainingSession, video.session_id)
    if training is None or training.calendar_occurrence_id is None:
        return False
    return occurrence_members(db, training.calendar_occurrence_id).filter(
        AppUser.id == video.owner_user_id).first() is not None


def notify_owner(db: Session, video: SessionVideo) -> None:
    from app.services import notification_service, push_service

    member_path = f"/sessions/shared/{video.session_id}"
    summary = describe(video)
    row = notification_service.create(
        db, user_id=video.owner_user_id, type="session_video", title="Nouvelle séance en ligne",
        body=summary, defer_push=True, session_id=video.session_id,
    )
    if row is not None:
        row._push_payload = {"title": row.title, "body": row.body or "", "url": member_path}
        push_service.fanout_for_rows(db, [row])
    notify_owner_telegram(db, video)


def notify_owner_telegram(db: Session, video: SessionVideo) -> None:
    """Telegram guest link on every ingest, independent of inbox coverage."""
    from app.services import telegram

    settings = get_settings()
    base = settings.app_public_url.rstrip("/")
    member_path = f"/sessions/shared/{video.session_id}"
    if not telegram.configured():
        return
    # The guest secret exists only in this message (only its hash is stored).
    from app.api.v1.session_videos import issue_share

    path = issue_share(db, video, video.owner_user_id)
    telegram.send("\n".join([
        f'Nouvelle séance : {describe(video)}',
        f'Lien invité : {base}{path}',
        f"Dans l'app : {base}{member_path}",
    ]))
