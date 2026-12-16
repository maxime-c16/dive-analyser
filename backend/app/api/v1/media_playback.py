"""P6 authenticated B2-default playback grant route.

GET /api/v1/media/revisions/{revision_id}/play

Flow (P6 default-playback architecture; authorization ALWAYS first):

    authenticated session
      → central authorization policy (can_user_access_media)
      → storage source decision (below)
      → either
          (a) B2: verified PROD location + healthy provider
              → presigned GET (short TTL) → HTTP 302 to presigned URL, or
          (b) authenticated legacy fallback: server-side resolution of the
              legacy source (cache rendition or legacy file) streamed from
              the backend with HTTP Range support — the browser NEVER
              receives a legacy URL.

Failure semantics (P6 §13, exact policy):

    AUTH_DENIED (flags off / unauthenticated / wrong owner / unknown
    revision / no diver chain)
        → 401/404. NEVER falls back to legacy. No media-existence
        disclosure.

    NO_PROD_B2_REPLICA (zero verified PROD locations)
        → authorized legacy fallback if a legacy source resolves, else
        uniform 404.

    B2_TEMPORARY_FAILURE (presign unavailable with a verified location)
        → authorized legacy fallback if a legacy source resolves, else
        explicit 503 B2_PROVIDER_FAILURE. Never a redirect.

    B2_INTEGRITY / AUTHORITY_AMBIGUITY (more than one verified PROD
    location, or the single one is not the PROD B2 bucket)
        → FAIL CLOSED 404. No legacy fallback, no signing of an ambiguous
        object.

Authorization denials NEVER reach source selection: wrong owner gets the
same 404 whether the media exists in B2, in legacy storage, or nowhere.

The presigned URL is returned ONLY as a redirect Location — never a JSON
body, never persisted, never logged. Grant ledger rows (privacy-safe:
ids/outcomes/TTL only) plus the in-process playback metrics feed the P6
cohort observation.
"""

import threading
from collections import OrderedDict
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select, text, union_all
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models.dive import Dive
from app.models.media import MediaCacheEntry
from app.models.media_backbone import MediaBlobLocation, MediaRevision
from app.models.photos_asset import PhotosAsset
from app.models.user_auth import AppUser, MediaPlaybackGrant
from app.api.v1.auth import get_current_user
from app.services import b2_presign, hls_index, legacy_media, playback_metrics
from app.services.user_access import (
    batch_dive_decisions,
    can_user_access_media,
)

router = APIRouter(prefix="/media", tags=["media-playback"])

OUTCOME_ALLOWED = "ALLOWED"
OUTCOME_DENIED = "DENIED"
OUTCOME_PROVIDER_FAILURE = "PROVIDER_FAILURE"
OUTCOME_LEGACY_FALLBACK = "LEGACY_FALLBACK"

DENY_STORAGE_NOT_FOUND = "storage_not_found"
DENY_STORAGE_AMBIGUOUS = "storage_ambiguous"
DENY_STORAGE_UNVERIFIED = "storage_unverified"

metrics = playback_metrics.get_playback_metrics()


def _secure_headers(response) -> None:
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Content-Type-Options"] = "nosniff"


def _flags_enabled() -> bool:
    settings = get_settings()
    return bool(
        settings.user_auth_enabled and settings.b2_playback_canary_enabled
    )


def _record_grant(
    db: Session,
    user_id: int,
    outcome: str,
    media_revision_id=None,
    storage_location_id=None,
    denial_reason=None,
    ttl_seconds=None,
) -> None:
    db.add(
        MediaPlaybackGrant(
            user_id=user_id,
            media_revision_id=media_revision_id,
            storage_location_id=storage_location_id,
            outcome=outcome,
            denial_reason=denial_reason,
            ttl_seconds=ttl_seconds,
        )
    )
    if db.get_bind().dialect.name == "postgresql":
        # The grant ledger is an audit/metrics trail, not an authority: a
        # crash may lose the last few rows, but playback no longer waits on
        # a WAL fsync (deb-serv's disk) for every grant.
        db.execute(text("SET LOCAL synchronous_commit TO OFF"))
    db.commit()


def _resolve_verified_prod_location(
    db: Session, revision: MediaRevision
):
    """P4.3 storage authority: one trusted verified PROD replica or deny.

    - zero verified PROD locations → (None, storage_not_found)
    - any verified PROD replica outside b2/diveanalyzer-prod-media, or one
      without a key → (None, storage_not_found)
    - more replicas than the bounded probe → (None, storage_ambiguous)
    - several trusted replicas of the same verified bytes → the oldest
      (deterministic; see ``media_backbone.trusted_prod_location``)
    """
    from app.services.media_backbone import trusted_prod_location

    settings = get_settings()
    location, deny = trusted_prod_location(db, revision.blob_sha256, settings.media_backbone_prod_bucket)
    if deny == "ambiguous":
        return None, DENY_STORAGE_AMBIGUOUS
    if deny is not None:
        return None, DENY_STORAGE_NOT_FOUND
    return location, None


def _canary_chunks(seq: list, size: int):
    for i in range(0, len(seq), size):
        yield seq[i : i + size]


# SQLite caps compound selects (~500 branches) and bound variables (~999);
# Postgres caps parameters too. Keep every canary statement far below both
# so the listing never builds a catalog-sized statement.
_CANARY_SQL_BATCH = 50


def _batched_prod_locations(db: Session, shas: list[str], bucket: str, environment: str = "prod"):
    """Bounded probes per fixed-size SHA batch, judged by the shared trust rule."""
    from app.services.media_backbone import TRUSTED_REPLICA_PROBE, evaluate_trusted_replicas

    uniq = list(dict.fromkeys(s for s in shas if s))
    if not uniq:
        return {}
    out = {}
    for chunk in _canary_chunks(sorted(uniq), _CANARY_SQL_BATCH):
        per_blob = [
            select(MediaBlobLocation.id)
            .where(
                MediaBlobLocation.blob_sha256 == sha,
                MediaBlobLocation.environment == environment,
                MediaBlobLocation.verified.is_(True),
            )
            .order_by(MediaBlobLocation.id.asc())
            .limit(TRUSTED_REPLICA_PROBE + 1)
            .subquery()
            for sha in chunk
        ]
        bounded_ids = union_all(*(select(sub.c.id) for sub in per_blob)).subquery()
        by_sha: dict[str, list] = {}
        for location in (
            db.query(MediaBlobLocation)
            .filter(MediaBlobLocation.id.in_(select(bounded_ids.c.id)))
            .order_by(MediaBlobLocation.id.asc())
            .all()
        ):
            by_sha.setdefault(location.blob_sha256, []).append(location)
        for sha in chunk:
            location, deny = evaluate_trusted_replicas(by_sha.get(sha, []), bucket)
            if deny == "ambiguous":
                out[sha] = (None, DENY_STORAGE_AMBIGUOUS)
            elif deny is not None:
                out[sha] = (None, DENY_STORAGE_NOT_FOUND)
            else:
                out[sha] = (location, None)
    return out


def _cache_top1_probe(asset_id: int, rendition: str):
    """Newest ready playable generation for one (asset, rendition).

    Equality on the leading ``ix_media_cache_playback_lookup`` columns with
    ``ORDER BY created_at DESC, id DESC LIMIT 1`` resolves as a bounded index
    scan (backward) that stops at the first match — per-UUID work does not
    grow with refresh history. The caller tries renditions in the legacy
    resolver's preference order, so the bulk path picks exactly what the
    single-item path would pick.
    """
    return (
        select(MediaCacheEntry.id)
        .where(
            MediaCacheEntry.photos_asset_id == asset_id,
            MediaCacheEntry.rendition == rendition,
            MediaCacheEntry.status == "ready",
            MediaCacheEntry.storage_path.is_not(None),
            MediaCacheEntry.storage_path != "",
        )
        .order_by(MediaCacheEntry.created_at.desc(), MediaCacheEntry.id.desc())
        .limit(1)
        .scalar_subquery()
    )


def _batched_legacy_availability(db: Session, allowed: list, dives_by_uuid: dict) -> dict:
    """Same contract as resolve_legacy_media_source, without per-revision queries.

    Each UUID rides one correlated top-one scalar probe per statement (at most
    50 UUIDs per statement, well under SQLite/PG parameter limits), so
    per-UUID work stops at the newest qualifying generation instead of
    ranking that UUID's whole refresh history. Renditions are probed lazily in
    the single-item resolver's preference order (original, then proxy_720p,
    then proxy_360p), so the per-revision and bulk lookups cannot disagree.
    Legacy file candidates reuse the already-loaded dives (no Dive re-query).
    Filesystem existence checks stay per revision: they are local IO, not SQL.
    Scalar probes keep both dialects portable.
    """
    import os

    uuids = list(dict.fromkeys(r.video_uuid for r in allowed if r.video_uuid))
    entry_ids: dict[str, int] = {}
    for chunk in _canary_chunks(uuids, _CANARY_SQL_BATCH):
        if not chunk:
            continue
        asset_by_uuid = {
            video_uuid: asset_id
            for asset_id, video_uuid in db.execute(
                select(PhotosAsset.id, PhotosAsset.video_uuid).where(
                    PhotosAsset.video_uuid.in_(chunk)
                )
            ).all()
        }
        remaining = {uuid: asset_by_uuid[uuid] for uuid in chunk if uuid in asset_by_uuid}
        for rendition in ("original", "proxy_720p", "proxy_360p"):
            if not remaining:
                break
            wanted = list(remaining.items())
            probes = [
                _cache_top1_probe(asset_id, rendition).label(f"u{index}")
                for index, (_uuid, asset_id) in enumerate(wanted)
            ]
            for (uuid, _asset_id), entry_id in zip(wanted, db.execute(select(*probes)).one()):
                if entry_id is not None:
                    entry_ids[uuid] = entry_id
                    del remaining[uuid]
    entries_by_uuid: dict[str, object] = {}
    if entry_ids:
        by_id = {
            entry.id: entry
            for entry in db.query(MediaCacheEntry)
            .filter(MediaCacheEntry.id.in_(list(set(entry_ids.values()))))
            .all()
        }
        for uuid, entry_id in entry_ids.items():
            if entry_id in by_id:
                entries_by_uuid[uuid] = by_id[entry_id]
    try:
        cache_root = Path(get_settings().media_cache_root).resolve()
    except Exception:
        cache_root = None
    out: dict = {}
    for revision in allowed:
        uuid = revision.video_uuid
        found = False
        # At most one SQL-selected candidate per UUID (preferred playable
        # rendition, newest first — same choice as the single-item resolver);
        # re-check playability defensively before the filesystem probe.
        entry = entries_by_uuid.get(uuid)
        if (
            entry is not None
            and (entry.rendition or "") not in ("poster", "animated")
            and bool(entry.storage_path)
        ):
            try:
                candidate = Path(entry.storage_path).resolve()
                if cache_root is not None:
                    try:
                        candidate.relative_to(cache_root)
                    except ValueError:
                        candidate = None
                if candidate is not None and candidate.exists():
                    found = True
            except Exception:
                found = False
        if not found:
            dive = dives_by_uuid.get(uuid)
            video_path = getattr(dive, "video_path", None) if dive is not None else None
            for alt in filter(
                None,
                [
                    f"/videos/{uuid}.mp4",
                    f"/videos/{os.path.basename(video_path)}" if video_path else None,
                    video_path if video_path and os.path.isabs(video_path) else None,
                    f"/photos_library/Masters/{video_path}" if video_path else None,
                    f"/photos_library/{video_path}" if video_path else None,
                ],
            ):
                if os.path.exists(alt):
                    real_path = os.path.realpath(alt)
                    if not any(
                        real_path.startswith(root + os.sep) or real_path == root
                        for root in legacy_media._ALLOWED_ROOTS
                    ):
                        continue
                    found = True
                    break
        out[revision.id] = found
    return out


@router.get("/playback/canary/revisions")
def list_canary_revisions(
    db: Session = Depends(get_db),
    user: AppUser = Depends(get_current_user),
    after: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=200),
):
    """Paged canary listing: media revisions the current user may access.

    Privacy-safe: ids, source availability booleans and coarse ids only.
    ``b2_ready`` reports a single verified PROD B2 location (the P5 cohort
    rule); ``legacy_available`` reports whether an authorized legacy
    source resolves — used by the P6 default-playback cohort to record the
    per-revision source decision without exposing storage identities.

    Explicit continuation: order is ``id DESC``; pass ``next_after`` as
    ``after`` to fetch the next page. ``next_after`` null means complete.
    Auth + storage run in fixed-size batches per page so no statement grows
    with the catalog (``_CANARY_SQL_BATCH``).
    """
    if not _flags_enabled():
        raise HTTPException(404, "Not found")
    page_query = db.query(MediaRevision).order_by(MediaRevision.id.desc())
    if after:
        page_query = page_query.filter(MediaRevision.id < after)
    page = page_query.limit(limit + 1).all()
    revisions = page[:limit]
    next_after = revisions[-1].id if len(page) > limit else None
    # Auth + storage in fixed-size batches so no statement grows with the
    # catalog (``_CANARY_SQL_BATCH``). Each page retains at most
    # ``limit`` rows; callers follow ``next_after`` for the complete set.
    # Filesystem existence probes stay per allowed revision (local IO, not SQL).
    video_uuids = list(dict.fromkeys(r.video_uuid for r in revisions if r.video_uuid))
    dives_by_uuid: dict[str, Dive] = {}
    for chunk in _canary_chunks(video_uuids, _CANARY_SQL_BATCH):
        if not chunk:
            continue
        for dive in db.query(Dive).filter(Dive.video_uuid.in_(chunk)).all():
            dives_by_uuid[dive.video_uuid] = dive
    decisions = batch_dive_decisions(
        db, user, {uuid: dives_by_uuid.get(uuid) for uuid in video_uuids}
    )
    allowed = [
        r for r in revisions if (decisions.get(r.video_uuid) is not None and decisions[r.video_uuid].allowed)
    ]
    settings = get_settings()
    prod_map = _batched_prod_locations(
        db,
        [r.blob_sha256 for r in allowed if r.blob_sha256],
        settings.media_backbone_prod_bucket,
    )
    legacy_map = _batched_legacy_availability(db, allowed, dives_by_uuid)
    out = []
    for revision in allowed:
        location, _deny = prod_map.get(revision.blob_sha256, (None, DENY_STORAGE_NOT_FOUND))
        legacy_available = legacy_map.get(revision.id, False)
        out.append(
            {
                "media_revision_id": revision.id,
                "video_uuid": revision.video_uuid,
                "storage_location_id": location.id if location else None,
                "b2_ready": location is not None,
                "legacy_available": legacy_available,
            }
        )
    return {"revisions": out, "next_after": next_after}


def _deny(db: Session, user_id: int, revision_id: int | None, reason: str):
    _record_grant(
        db,
        user_id=user_id,
        outcome=OUTCOME_DENIED,
        media_revision_id=revision_id,
        denial_reason=reason,
    )
    metrics.denied.inc()
    raise HTTPException(404, "Not found")


def _is_derivative_revision(revision: MediaRevision | None) -> bool:
    """Whether this revision carries durable-derivative bytes (D5).

    Derived revisions are served ONLY from their verified PROD B2
    replica. Falling back to a legacy cache file would hand the browser
    mislabeled bytes (e.g. a 720p proxy at an HQ URL), so the legacy
    fallback never applies to them: missing storage is a uniform 404,
    a presign failure an explicit 503.
    """
    from app.services.media_backbone import is_derived_rendition_semantics

    return revision is not None and is_derived_rendition_semantics(
        getattr(revision, "rendition_semantics", None)
    )


def _has_current_derivative_proof(db: Session, revision: MediaRevision) -> bool:
    """Authoritative current-source/version/ready PROD proof (D5).

    A derived revision is servable ONLY when the shared resolver reports
    the SAME revision id as ready for the clip's CURRENT canonical
    camera-original source SHA + current transform version with exactly
    one verified PROD location. A direct request for a known revision
    whose source has since drifted, whose transform version is stale, or
    whose ledger row left ``ready`` (verifying/stale/superseded) fails
    here even though the revision row itself still carries bytes and may
    still have a verified location: the status contract would no longer
    advertise this URL, so the play route must not honor it either.

    Runs AFTER authorization but BEFORE any location signing or ALLOWED
    grant: denials are uniform 404 with zero presign calls. Posters and
    the small-source HQ alias are covered the same way (the alias shares
    the light revision id, so it passes exactly when light is provable).
    A pre-D1 database (no ledger table) yields no proof and fails closed.
    """
    from app.services.derivative_read import safe_resolve_clip_derivatives
    from app.services.derivative_publisher import MissingSourceError

    try:
        clip = safe_resolve_clip_derivatives(db, revision.video_uuid)
    except (MissingSourceError, ValueError):
        return False
    if clip is None:
        return False
    return any(
        decision.state == "ready" and decision.revision_id == revision.id
        for decision in clip.roles.values()
    )


def _is_current_hls_revision(db: Session, revision: MediaRevision) -> bool:
    """The revision is a current ready Light/HQ package in an HLS version.

    Same authority as ``_has_current_derivative_proof`` plus the
    ``MEDIA_HLS_TRANSFORM_VERSIONS`` allowlist (the kill switch): exactly the
    revisions the master playlist may list.
    """
    from app.services.derivative_read import hls_roles, safe_resolve_clip_derivatives
    from app.services.derivative_publisher import MissingSourceError

    try:
        clip = safe_resolve_clip_derivatives(db, revision.video_uuid)
    except (MissingSourceError, ValueError):
        return False
    return any(role.revision_id == revision.id for role in hls_roles(clip))


def _serve_legacy_fallback(
    db: Session,
    request: Request,
    revision: MediaRevision,
    user_id: int,
    reason: str,
):
    """Authorized legacy playback, streamed server-side with Range."""
    # The entire grant handler runs in the threadpool, including SQL and
    # filesystem probes. Its session remains alive until it finishes.
    source = legacy_media.resolve_legacy_media_source(db, revision)
    if source is None:
        metrics.legacy_fallback_failures.inc()
        if reason == "presign_unavailable":
            # B2 temporary failure with no legacy copy: explicit provider
            # failure, never a redirect, never an unauthenticated URL.
            _record_grant(
                db,
                user_id=user_id,
                outcome=OUTCOME_PROVIDER_FAILURE,
                media_revision_id=revision.id,
                denial_reason=reason,
            )
            raise HTTPException(503, "B2 provider unavailable")
        # No authorized source at all (e.g. DEV-only replica, no legacy
        # copy): uniform deny, recorded in the ledger for the cohort view.
        _record_grant(
            db,
            user_id=user_id,
            outcome=OUTCOME_DENIED,
            media_revision_id=revision.id,
            denial_reason=reason,
        )
        raise HTTPException(404, "Not found")

    _record_grant(
        db,
        user_id=user_id,
        outcome=OUTCOME_LEGACY_FALLBACK,
        media_revision_id=revision.id,
        denial_reason=reason,
    )
    metrics.legacy_fallback_selected.inc()
    path, content_type = source
    from app.api.v1.media import _serve_media_file

    response = _serve_media_file(Path(path), content_type, request)
    _secure_headers(response)
    if request.headers.get("range"):
        metrics.range_successes.inc()
    return response


def _storage_identity(revision, location):
    return (
        revision.blob_sha256, revision.rendition_semantics,
        location.id, location.blob_sha256, location.bucket, location.object_key,
    )


def _refresh_after_provider(db, request, revision_id, expected_identity):
    """Fresh authority after network I/O, before signing or legacy fallback.

    The preflight read transaction has been rolled back. Re-resolve the
    actual session cookie, ownership, current derivative proof and exact
    storage identity so a revoked session/source/storage change during
    HEAD cannot inherit the old authorization decision.
    """
    if not _flags_enabled():
        raise HTTPException(404, "Not found")
    user = get_current_user(request, db)
    revision = db.get(MediaRevision, revision_id)
    decision = can_user_access_media(db, user, revision)
    if not decision.allowed:
        _deny(db, user.id, revision_id, decision.reason)
    derived_only = _is_derivative_revision(revision)
    if derived_only and not _has_current_derivative_proof(db, revision):
        _deny(db, user.id, revision_id, "derivative_not_current")
    location, _ = _resolve_verified_prod_location(db, revision)
    if location is None or _storage_identity(revision, location) != expected_identity:
        _deny(db, user.id, revision_id, "storage_changed")
    return user, revision, location, derived_only


class _StageTimer:
    """Per-stage durations for the Server-Timing header (no identifiers)."""

    def __init__(self) -> None:
        self._mark = playback_metrics.now_ms()
        self.stages: list[tuple[str, float, str | None]] = []

    def lap(self, name: str, desc: str | None = None) -> float:
        now = playback_metrics.now_ms()
        elapsed = now - self._mark
        self._mark = now
        self.stages.append((name, elapsed, desc))
        return elapsed

    def header(self) -> str:
        return ", ".join(
            f"{name};{'desc=' + desc + ';' if desc else ''}dur={elapsed:.1f}"
            for name, elapsed, desc in self.stages
        )


# Bounded, process-local memory of (viewer, revision) pairs already granted:
# feeds the grant_refreshes counter without a ledger query per grant.
_GRANTED_PAIRS_MAX = 8192
_granted_pairs: "OrderedDict[tuple[int, int], None]" = OrderedDict()
_granted_pairs_lock = threading.Lock()


def _note_grant(user_id: int, revision_id: int) -> bool:
    key = (user_id, revision_id)
    with _granted_pairs_lock:
        seen = key in _granted_pairs
        _granted_pairs[key] = None
        _granted_pairs.move_to_end(key)
        while len(_granted_pairs) > _GRANTED_PAIRS_MAX:
            _granted_pairs.popitem(last=False)
    return seen


def _grant_revision(
    revision_id: int,
    request: Request,
    db: Session,
    user: AppUser,
    timer: _StageTimer,
    *,
    proof_established: bool = False,
    deliver=None,
    require_hls: bool = False,
):
    """Authorize, prove and sign one revision; redirect to it by default.

    ``deliver(presign, package, timer)`` replaces the redirect (HLS
    playlists). ``package`` is plain data (blob SHA-256, bucket, key) copied
    before the grant commits; deliver runs with no open transaction.
    ``require_hls`` admits only a current HLS package (see
    ``_is_current_hls_revision``), before any storage work.
    """
    if not _flags_enabled():
        # Feature flags OFF: fail closed, route invisible.
        raise HTTPException(404, "Not found")

    metrics.requests_total.inc()
    revision = db.get(MediaRevision, revision_id)
    decision = can_user_access_media(db, user, revision)
    if not decision.allowed:
        # AUTH_DENIED: uniform 404 for every denial family. Fallback can
        # never be reached from here (wrong owner + B2 copy, wrong owner +
        # legacy copy, unknown revision → DENY alike).
        _deny(db, user.id, revision_id, decision.reason)
    timer.lap("authz")

    derived_only = _is_derivative_revision(revision)
    if require_hls:
        if not derived_only or not _is_current_hls_revision(db, revision):
            _deny(db, user.id, revision.id, "not_hls_package")
        proof_established = True
    # proof_established: the caller resolved this exact revision as the
    # current ready proof in this same transaction, with no I/O since.
    if derived_only and not proof_established and not _has_current_derivative_proof(db, revision):
        # The revision is no longer (or never was) the current PROD proof
        # for its clip: stale source, wrong transform version, non-ready
        # ledger, or missing/ambiguous/DEV-only storage. Uniform 404 with
        # zero presign calls and no legacy fallback (derived bytes must
        # never be substituted with cache bytes at a stable revision URL).
        _deny(db, user.id, revision.id, "derivative_not_current")
    timer.lap("proof")

    lookup_started = playback_metrics.now_ms()
    location, storage_deny = _resolve_verified_prod_location(db, revision)
    metrics.storage_lookup_latency.observe(playback_metrics.now_ms() - lookup_started)
    timer.lap("location")

    if location is None:
        if storage_deny == DENY_STORAGE_AMBIGUOUS or derived_only:
            # B2_INTEGRITY/AMBIGUITY: fail closed. Never sign an ambiguous
            # object; never fall back from an integrity fault. Derived
            # revisions additionally never fall back to legacy cache bytes
            # (they would be mislabeled renditions at a stable URL).
            _deny(db, user.id, revision.id, storage_deny)
        # NO_PROD_B2_REPLICA: authorized legacy fallback.
        return _serve_legacy_fallback(
            db, request, revision, user.id, reason=storage_deny
        )

    expected_identity = _storage_identity(revision, location)
    bucket, object_key = location.bucket, location.object_key
    head_failed = False
    if b2_presign.head_is_cached(bucket, object_key):
        # A recent HEAD already proved this object and no provider I/O
        # happens now: the authority read above is still the current one,
        # so the post-network refresh below has nothing to re-validate.
        timer.lap("head", "hit")
    elif b2_presign.credential_proven():
        # The background probe proved within two intervals that the playback
        # credential reads PROD media; the object's verified location comes
        # from the ledger above. No provider I/O, so no refresh either. A
        # missing object surfaces to the player as a playback error.
        timer.lap("head", "probe")
    else:
        # Never hold a read transaction/connection over provider I/O.
        # Production kills idle transactions after 30s; a slow HEAD otherwise
        # turns a valid playback request into OperationalError when
        # recording its grant.
        db.rollback()
        head_started = playback_metrics.now_ms()
        try:
            # P6 §13/§29: verify the playback credential is actually usable
            # at grant time. boto3 presigning is a LOCAL operation and would
            # happily sign with an invalid/revoked credential; the
            # provider-side HEAD turns that into B2_TEMPORARY_FAILURE (→
            # authorized legacy fallback) instead of handing the browser a
            # dead URL. This synchronous route runs provider I/O and SQL in
            # the threadpool; a slow HEAD cannot stall the event loop.
            b2_presign.head_object(
                bucket=bucket,
                object_key=object_key,
            )
        except b2_presign.PresignUnavailable:
            head_failed = True
        finally:
            metrics.presign_latency.observe(playback_metrics.now_ms() - head_started)
        timer.lap("head", "miss")
        user, revision, location, derived_only = _refresh_after_provider(
            db, request, revision_id, expected_identity
        )
        timer.lap("refresh")
    try:
        if head_failed:
            raise b2_presign.PresignUnavailable("provider HEAD unavailable")
        presign_started = playback_metrics.now_ms()
        presign, reused = b2_presign.presign_playback(
            viewer_id=user.id,
            revision_id=revision.id,
            storage_identity=expected_identity,
            bucket=location.bucket,
            object_key=location.object_key,
            storage_location_id=location.id,
        )
        metrics.presign_latency.observe(playback_metrics.now_ms() - presign_started)
        timer.lap("sign", "reused" if reused else "new")
    except b2_presign.PresignUnavailable:
        # B2_TEMPORARY_FAILURE: authorized legacy fallback when available,
        # else explicit provider failure. Derived revisions never take the
        # legacy path (mislabeled bytes): explicit 503 instead.
        metrics.provider_failures.inc()
        if derived_only:
            _record_grant(
                db,
                user_id=user.id,
                outcome=OUTCOME_PROVIDER_FAILURE,
                media_revision_id=revision.id,
                denial_reason="presign_unavailable",
            )
            raise HTTPException(503, "B2 provider unavailable")
        return _serve_legacy_fallback(
            db, request, revision, user.id, reason="presign_unavailable"
        )

    if _note_grant(user.id, revision.id):
        metrics.grant_refreshes.inc()
    # Plain values only: the commit below expires ORM objects, and reading
    # them afterwards would reopen a transaction before provider I/O.
    package = {
        "blob_sha256": revision.blob_sha256,
        "bucket": location.bucket,
        "object_key": location.object_key,
    }

    _record_grant(
        db,
        user_id=user.id,
        outcome=OUTCOME_ALLOWED,
        media_revision_id=revision.id,
        storage_location_id=location.id,
        ttl_seconds=presign.ttl_seconds,
    )
    timer.lap("ledger")
    metrics.authorized.inc()
    metrics.b2_selected.inc()
    if deliver is not None:
        db.rollback()  # no transaction across the provider read in deliver
        return deliver(presign, package, timer)
    redirect = RedirectResponse(url=presign.url, status_code=302)
    _secure_headers(redirect)
    redirect.headers["Server-Timing"] = timer.header()
    return redirect


@router.get("/revisions/{revision_id}/play")
def play_media_revision(
    revision_id: int,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: AppUser = Depends(get_current_user),
):
    return _grant_revision(revision_id, request, db, user, _StageTimer())


PLAYABLE_ROLES = ("light", "hq", "lite")


@router.get("/{video_uuid}/play/{role}")
def play_media_role(
    video_uuid: str,
    role: str,
    request: Request,
    db: Session = Depends(get_db),
    user: AppUser = Depends(get_current_user),
):
    """Play a clip's current durable rendition by role, without a status call.

    Resolves the role's current ready proof once, then runs the same grant
    path as the revision route (authorization first, verified storage,
    presign). A role that is not provably ready is a uniform 404: the player
    falls back to its status-driven source, so no other rendition (and no
    legacy cache entry) is disclosed here.
    """
    if not _flags_enabled() or role not in PLAYABLE_ROLES:
        raise HTTPException(404, "Not found")
    from app.services.derivative_read import safe_resolve_clip_derivatives
    from app.services.derivative_publisher import MissingSourceError
    from app.services.user_access import can_user_access_video

    timer = _StageTimer()
    # Authorization first, as on the revision route: a viewer without access
    # never reaches derivative or storage resolution (uniform 404).
    decision = can_user_access_video(db, user, video_uuid)
    if not decision.allowed:
        _deny(db, user.id, None, decision.reason)
    timer.lap("authz")
    try:
        clip = safe_resolve_clip_derivatives(db, video_uuid)
    except (MissingSourceError, ValueError):
        clip = None
    role_decision = clip.roles.get(role) if clip is not None else None
    if role_decision is None or role_decision.state != "ready" or role_decision.revision_id is None:
        raise HTTPException(404, "Not found")
    timer.lap("resolve")
    return _grant_revision(role_decision.revision_id, request, db, user, timer, proof_established=True)


def _package_index(blob_sha256: str, bucket: str, object_key: str):
    """Parsed fMP4 index of one durable package (cached by content hash)."""
    return hls_index.cached_index(
        blob_sha256,
        lambda length: b2_presign.read_object_head(bucket, object_key, length),
    )


def _playlist_response(body: str, timer: "_StageTimer") -> Response:
    # The body carries signed URLs (media playlist) or revision ids (master):
    # private, never cached, never logged.
    response = Response(content=body, media_type=hls_index.PLAYLIST_CONTENT_TYPE)
    _secure_headers(response)
    response.headers["Server-Timing"] = timer.header()
    return response


@router.get("/revisions/{revision_id}/hls.m3u8")
def play_media_revision_hls(
    revision_id: int,
    request: Request,
    db: Session = Depends(get_db),
    user: AppUser = Depends(get_current_user),
):
    """Byte-range media playlist for one durable fragmented package.

    Same authority as the revision play route (authorization, current
    derivative proof, verified storage, presign); the signed URL goes into
    the playlist instead of a redirect. Not a fragmented package: 404.
    """

    def deliver(presign, package, timer):
        try:
            index = _package_index(package["blob_sha256"], package["bucket"], package["object_key"])
        except b2_presign.PresignUnavailable:
            raise HTTPException(503, "B2 provider unavailable")
        timer.lap("index")
        if index is None:
            raise HTTPException(404, "Not found")
        return _playlist_response(hls_index.media_playlist(index, presign.url), timer)

    return _grant_revision(
        revision_id, request, db, user, _StageTimer(), deliver=deliver, require_hls=True,
    )


@router.get("/{video_uuid}/hls.m3u8")
def play_media_hls(
    video_uuid: str,
    request: Request,
    start: str | None = None,
    db: Session = Depends(get_db),
    user: AppUser = Depends(get_current_user),
):
    """Adaptive master playlist over a clip's current Light and HQ packages.

    Light is listed first (players start on the first variant) unless
    ``start=hq`` or ``start=lite``. Each variant points at its revision's media playlist, which
    re-runs the full grant. A clip without a ready fragmented Light is a
    uniform 404: the player falls back to the progressive files.
    """
    if not _flags_enabled():
        raise HTTPException(404, "Not found")
    from app.services.derivative_publisher import MissingSourceError
    from app.services.derivative_read import hls_roles, safe_resolve_clip_derivatives
    from app.services.user_access import can_user_access_video

    timer = _StageTimer()
    decision = can_user_access_video(db, user, video_uuid)
    if not decision.allowed:
        _deny(db, user.id, None, decision.reason)
    timer.lap("authz")
    try:
        clip = safe_resolve_clip_derivatives(db, video_uuid)
    except (MissingSourceError, ValueError):
        clip = None
    roles = hls_roles(clip)
    timer.lap("resolve")
    if not roles:
        raise HTTPException(404, "Not found")
    targets = []
    for role in roles:
        revision = db.get(MediaRevision, role.revision_id)
        location, _deny_reason = _resolve_verified_prod_location(db, revision) if revision else (None, None)
        if location is None:
            if role.role == "light":
                raise HTTPException(404, "Not found")
            continue
        targets.append((role.role, role.revision_id, revision.blob_sha256, location.bucket, location.object_key))
    timer.lap("location")
    # No transaction is held across provider I/O (production kills idle ones).
    db.rollback()
    variants = []
    for role, revision_id, blob_sha256, bucket, object_key in targets:
        try:
            index = _package_index(blob_sha256, bucket, object_key)
        except b2_presign.PresignUnavailable:
            if role == "light":
                raise HTTPException(503, "B2 provider unavailable")
            continue
        if index is None:
            if role == "light":
                raise HTTPException(404, "Not found")
            continue
        variants.append((role, index, f"/api/v1/media/revisions/{revision_id}/hls.m3u8"))
    timer.lap("index")
    # start=hq (fast link) or start=lite (metro) lists that variant first;
    # a clip without it keeps Light first.
    if start in ("hq", "lite"):
        variants.sort(key=lambda variant: variant[0] != start)
    return _playlist_response(
        hls_index.master_playlist([(index, uri) for _role, index, uri in variants]), timer,
    )


@router.get("/playback/metrics")
def playback_metrics_endpoint(
    db: Session = Depends(get_db),
    user: AppUser = Depends(get_current_user),
):
    """Privacy-safe playback counters (authenticated users only)."""
    if not _flags_enabled():
        raise HTTPException(404, "Not found")
    snapshot = metrics.snapshot()
    # P9 §41: durable aggregation from the grant ledger (survives restart).
    from app.services.ops_metrics import durable_ops_snapshot

    snapshot["durable"] = durable_ops_snapshot(db)
    return snapshot
