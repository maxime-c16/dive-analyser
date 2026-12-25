"""Durable read-only Photos catalog and bounded rolling population planning."""

from collections import Counter, defaultdict
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import MultipleResultsFound
from sqlalchemy.orm import Session

from app.models.dive import Dive
from app.models.media import MediaAgent, MediaCacheEntry, MediaJob, RecalledMediaSource, RepresentativeMediaSelection
from app.models.media_catalog import (
    CaptionedMediaCatalog,
    MediaCatalogRun,
)
from app.models.photos_asset import PhotosAsset, PhotosAssetAgentIdentity


ACTIVE_RUN_STATUSES = {"requested", "cataloging", "paused"}
PLACEHOLDER_ERRORS = {"materialization_only_placeholders", "materialized_video_not_found"}
# Lot B target readiness: production needs poster + TRUE proxy_720p. A legacy
# proxy_360p keeps the clip playable (proxy_state "ready") but never counts as
# target readiness: media_state "ready" requires a real proxy_720p cache entry.
# Planning, population and summary always verify live ready cache entries
# because catalog rows stored before this lot may still say "ready" for a
# poster + legacy-360p asset whose 720p upgrade never ran, and cache cleanup
# can evict a poster after cataloging. Stored states are kept only for
# non-ready outcomes (errors/missing); a stored "ready" with no live file is
# stale and never restores readiness.
TARGET_PROXY_RENDITION = "proxy_720p"
LEGACY_PROXY_FALLBACK = "proxy_360p"
LIVE_CATALOG_RENDITIONS = ("poster", TARGET_PROXY_RENDITION, LEGACY_PROXY_FALLBACK)
# Max asset ids per live-readiness query. Each batch binds len(chunk) ids plus
# one status and len(LIVE_CATALOG_RENDITIONS) rendition parameters, so 500 ids
# stay well under SQLite's ~999 and Postgres' ~65535 bind limits even for full
# catalog summary/plan scopes.
_LIVE_READY_BATCH_SIZE = 500


def _live_ready_map(db: Session, asset_ids: set[int]) -> dict[int, set[str]]:
    """Map asset id -> live ready renditions (poster/720p/360p), in bounded batches.

    Only the supplied asset ids are queried, in chunks of at most
    ``_LIVE_READY_BATCH_SIZE`` ids per query (never the whole cache table and
    never one unbounded ``IN`` clause). Missing ids map to empty sets and
    duplicate ids are merged into a single entry per asset.
    """
    ids = sorted({asset_id for asset_id in asset_ids if asset_id})
    if not ids:
        return {}
    live: dict[int, set[str]] = {asset_id: set() for asset_id in ids}
    for start in range(0, len(ids), _LIVE_READY_BATCH_SIZE):
        chunk = ids[start:start + _LIVE_READY_BATCH_SIZE]
        for asset_id, rendition in db.execute(select(
            MediaCacheEntry.photos_asset_id, MediaCacheEntry.rendition,
        ).where(
            MediaCacheEntry.photos_asset_id.in_(chunk),
            MediaCacheEntry.status == "ready",
            MediaCacheEntry.rendition.in_(LIVE_CATALOG_RENDITIONS),
        )):
            live.setdefault(asset_id, set()).add(rendition)
    return live


def _stored_unless_stale_ready(stored: str, live_ready: bool) -> str:
    """Live ready wins; a stale stored ready with no live file is missing; errors kept."""
    if live_ready:
        return "ready"
    if stored == "ready":
        return "missing"
    return stored


def start_catalog_run(db: Session, agent_id: str) -> MediaCatalogRun:
    agent = db.get(MediaAgent, agent_id)
    if not agent or not agent.active:
        raise ValueError("catalog_agent_not_available")
    if agent.photos_access_status != "ok":
        raise ValueError("catalog_photos_access_not_ok")
    if not agent.last_seen_at or agent.last_seen_at < datetime.utcnow() - timedelta(minutes=10):
        raise ValueError("catalog_agent_heartbeat_stale")
    active = db.execute(
        select(MediaCatalogRun).where(MediaCatalogRun.status.in_(ACTIVE_RUN_STATUSES)).order_by(MediaCatalogRun.id.desc())
    ).scalars().first()
    if active:
        return active
    revision = int(db.execute(select(func.coalesce(func.max(MediaCatalogRun.catalog_revision), 0))).scalar_one()) + 1
    run = MediaCatalogRun(agent_id=agent_id, catalog_revision=revision, status="requested")
    db.add(run)
    db.flush()
    return run


def lease_catalog_run(db: Session, agent_id: str) -> MediaCatalogRun | None:
    run = db.execute(
        select(MediaCatalogRun).where(
            MediaCatalogRun.agent_id == agent_id,
            MediaCatalogRun.status == "requested",
        ).order_by(MediaCatalogRun.id)
    ).scalars().first()
    if run:
        run.status = "cataloging"
        run.started_at = run.started_at or datetime.utcnow()
        db.add(run)
        db.flush()
    return run


def _error_code(error: str | None) -> str | None:
    if not error:
        return None
    return error.split(":", 1)[0].strip()[:100]


def _is_straight_jump(code: str | None) -> bool:
    return bool(code and len(code) in {4, 5} and code[:-1] in {"100", "200", "300", "400"})


def _catalog_assets(db: Session, agent_id: str, records: list[dict]):
    """Resolve a request (at most 250 records), preferring this Mac's local identity."""
    local_ids = {record["agent_local_uuid"].upper() for record in records}
    local = dict(db.execute(
        select(PhotosAssetAgentIdentity.local_uuid, PhotosAsset)
        .join(PhotosAsset, PhotosAsset.id == PhotosAssetAgentIdentity.photos_asset_id)
        .where(PhotosAssetAgentIdentity.agent_id == agent_id,
               PhotosAssetAgentIdentity.local_uuid.in_(local_ids))
    ).all())
    missing_clouds = {
        record["cloud_fingerprint"] for record in records
        if record.get("cloud_fingerprint") and record["agent_local_uuid"].upper() not in local
    }
    by_cloud = defaultdict(list)
    if missing_clouds:
        for asset in db.scalars(select(PhotosAsset).where(PhotosAsset.cloud_guid.in_(missing_clouds))):
            by_cloud[asset.cloud_guid].append(asset)
    existing = {
        item.agent_local_uuid: item for item in db.scalars(select(CaptionedMediaCatalog).where(
            CaptionedMediaCatalog.agent_id == agent_id,
            CaptionedMediaCatalog.agent_local_uuid.in_(local_ids),
        ))
    }
    return local, by_cloud, existing


def _catalog_media(db: Session, agent_id: str, asset_ids: set[int]):
    """Read the first linked dive, current media state and active role once per asset."""
    dives = {}
    errors = {}
    sources = set()
    roles = {}
    if asset_ids:
        for dive in db.execute(select(Dive.photos_asset_id, Dive.id, Dive.dive_code).where(
            Dive.photos_asset_id.in_(asset_ids)
        ).order_by(Dive.id)):
            dives.setdefault(dive.photos_asset_id, dive)

        latest_error = select(MediaJob.last_error).where(
            MediaJob.photos_asset_id == PhotosAsset.id, MediaJob.last_error.is_not(None),
        ).order_by(MediaJob.updated_at.desc()).limit(1).scalar_subquery()
        has_source = select(RecalledMediaSource.id).where(
            RecalledMediaSource.video_uuid == PhotosAsset.video_uuid,
            RecalledMediaSource.agent_id == agent_id,
            RecalledMediaSource.active.is_(True),
        ).exists()
        for asset_id, error, active in db.execute(
            select(PhotosAsset.id, latest_error, has_source).where(PhotosAsset.id.in_(asset_ids))
        ):
            errors[asset_id] = _error_code(error)
            if active:
                sources.add(asset_id)

        for dive_id, role in db.execute(select(
            RepresentativeMediaSelection.dive_id, RepresentativeMediaSelection.selection_role,
        ).where(
            RepresentativeMediaSelection.dive_id.in_([d.id for d in dives.values()]),
            RepresentativeMediaSelection.active.is_(True),
        )):
            if dive_id in roles:
                raise MultipleResultsFound("Multiple active representative roles for one dive")
            roles[dive_id] = role
    return dives, errors, sources, roles, _live_ready_map(db, asset_ids)


def ingest_catalog_chunk(db: Session, run: MediaCatalogRun, records: list[dict], checkpoint: int) -> dict:
    if run.status != "cataloging":
        raise ValueError("catalog_run_not_active")
    if checkpoint <= run.checkpoint:
        return {"accepted": 0, "eligible": 0, "excluded": 0, "checkpoint": run.checkpoint, "replayed": True}
    now = datetime.utcnow()
    eligible = excluded = 0
    local, by_cloud, existing = _catalog_assets(db, run.agent_id, records)
    asset_ids = {asset.id for asset in local.values()}
    asset_ids.update(matches[0].id for matches in by_cloud.values() if len(matches) == 1)
    dives, errors, sources, roles, readiness = _catalog_media(db, run.agent_id, asset_ids)
    for record in records:
        local_uuid = record["agent_local_uuid"].upper()
        cloud = record.get("cloud_fingerprint") or None
        asset = local.get(local_uuid)
        exclusion = None
        if not asset and cloud:
            matches = by_cloud[cloud]
            if len(matches) == 1:
                asset = matches[0]
            elif len(matches) > 1:
                exclusion = "ambiguous_cloud_fingerprint"
        if not asset and not exclusion:
            exclusion = "missing_production_mapping"

        dive = None
        if asset:
            dive = dives.get(asset.id)
            if not dive:
                exclusion = exclusion or "missing_dive_mapping"

        parsed = record.get("parsed_metadata") or {}
        parsed_code = parsed.get("dive_code")
        if not parsed_code:
            exclusion = exclusion or "invalid_caption"
        elif _is_straight_jump(parsed_code):
            exclusion = exclusion or "straight_jump"
        elif dive and dive.dive_code != parsed_code:
            exclusion = exclusion or "canonical_code_mismatch"
        if record.get("is_hidden"):
            exclusion = exclusion or "hidden_asset"

        ready = readiness.get(asset.id, set()) if asset else set()
        source = asset and asset.id in sources
        role = roles.get(dive.id) if dive else None
        last_error = errors.get(asset.id) if asset else None
        poster_state = "ready" if "poster" in ready else "unavailable" if last_error else "missing"
        # Lot B: 720p is the production proxy; a legacy 360p keeps the clip
        # playable until its 720p upgrade lands. proxy_state reports that
        # playable fallback, while media_state tracks the production target:
        # only poster + TRUE 720p is "ready"; poster + legacy 360p is
        # "partial" so planning still schedules the missing 720p upgrade.
        proxy_state = "ready" if ("proxy_720p" in ready or "proxy_360p" in ready) else "unavailable" if last_error else "missing"
        media_state = "ready" if ("poster" in ready and "proxy_720p" in ready) else "partial" if ready else "unavailable" if last_error else "missing"
        local_state = "local" if record.get("local_available") else "icloud" if record.get("in_cloud") else "missing" if record.get("is_missing") else "unknown"

        item = existing.get(local_uuid)
        if item is None:
            item = CaptionedMediaCatalog(agent_id=run.agent_id, agent_local_uuid=local_uuid)
            existing[local_uuid] = item
        item.canonical_video_uuid = asset.video_uuid if asset else None
        item.cloud_fingerprint = cloud
        item.photos_asset_id = asset.id if asset else None
        item.dive_id = dive.id if dive else None
        item.raw_caption = record.get("raw_caption") or ""
        item.canonical_dive_code = dive.dive_code if dive else parsed_code
        item.captured_at = record.get("captured_at")
        item.duration_seconds = record.get("duration_seconds")
        item.width = record.get("width")
        item.height = record.get("height")
        item.estimated_source_bytes = record.get("estimated_source_bytes")
        item.photos_local_state = local_state
        item.media_state = media_state
        item.poster_state = poster_state
        item.proxy_state = proxy_state
        item.source_state = "ready" if source else "missing"
        item.representative_role = role
        item.eligibility = "eligible" if not exclusion else "excluded"
        item.exclusion_code = exclusion
        item.last_error_code = last_error
        item.catalog_revision = run.catalog_revision
        item.last_cataloged_at = now
        item.metadata_json = {
            "filename": record.get("filename"),
            "parsed_metadata": parsed,
            "in_cloud": bool(record.get("in_cloud")),
            "is_missing": bool(record.get("is_missing")),
            "known_placeholder": last_error in PLACEHOLDER_ERRORS,
        }
        db.add(item)
        if exclusion:
            excluded += 1
        else:
            eligible += 1

    run.checkpoint = max(run.checkpoint, checkpoint)
    run.observed_count += len(records)
    run.eligible_count += eligible
    run.excluded_count += excluded
    db.add(run)
    db.flush()
    return {"accepted": len(records), "eligible": eligible, "excluded": excluded, "checkpoint": run.checkpoint}


def complete_catalog_run(db: Session, run: MediaCatalogRun, payload: dict) -> MediaCatalogRun:
    if run.status != "cataloging":
        raise ValueError("catalog_run_not_active")
    run.status = "complete"
    run.completed_at = datetime.utcnow()
    run.photos_library_bytes_start = payload.get("photos_library_bytes_start")
    run.photos_library_bytes_end = payload.get("photos_library_bytes_end")
    run.free_bytes_start = payload.get("free_bytes_start")
    run.free_bytes_end = payload.get("free_bytes_end")
    db.add(run)
    db.flush()
    return run


def fail_catalog_run(db: Session, run: MediaCatalogRun, error: str, *, paused: bool = False) -> MediaCatalogRun:
    run.status = "paused" if paused else "failed"
    run.paused_at = datetime.utcnow() if paused else None
    run.pause_reason = _error_code(error) if paused else None
    run.last_error = error[:2000]
    db.add(run)
    db.flush()
    return run


def catalog_summary(db: Session, revision: int | None = None) -> dict:
    revision = revision or db.execute(select(func.max(CaptionedMediaCatalog.catalog_revision))).scalar_one_or_none()
    if not revision:
        return {"catalog_revision": None, "total": 0, "eligibility": {}, "media": {}, "exclusions": {}}
    rows = db.execute(select(CaptionedMediaCatalog).where(CaptionedMediaCatalog.catalog_revision == revision)).scalars().all()
    # Lot B: proxy_720p MUST be true 720p coverage, counted from live ready
    # cache entries — never the stored proxy_state (which also counts legacy
    # 360p, and can stay "ready" after cleanup evicted the file). Stored
    # states are kept only for non-ready outcomes; stale stored ready with
    # no live file reports missing, never ready.
    live_ready = _live_ready_map(db, {row.photos_asset_id for row in rows if row.photos_asset_id})
    ready_poster_assets = {asset_id for asset_id, renditions in live_ready.items() if "poster" in renditions}
    ready_720p_assets = {asset_id for asset_id, renditions in live_ready.items() if TARGET_PROXY_RENDITION in renditions}
    proxy_any = dict(Counter(_stored_unless_stale_ready(
        row.proxy_state,
        row.photos_asset_id in ready_720p_assets or (
            row.photos_asset_id is not None
            and LEGACY_PROXY_FALLBACK in live_ready.get(row.photos_asset_id, set())
        ),
    ) for row in rows))
    poster_states = dict(Counter(_stored_unless_stale_ready(
        row.poster_state, row.photos_asset_id in ready_poster_assets,
    ) for row in rows))
    media_states = []
    for row in rows:
        renditions = live_ready.get(row.photos_asset_id, set()) if row.photos_asset_id else set()
        if "poster" in renditions and TARGET_PROXY_RENDITION in renditions:
            media_states.append("ready")
        elif renditions:
            media_states.append("partial")
        elif row.media_state in ("ready", "partial"):
            # Stale: no live file left to back the stored readiness.
            media_states.append("missing")
        else:
            media_states.append(row.media_state)
    true_720p_states = []
    for row in rows:
        if row.photos_asset_id in ready_720p_assets:
            true_720p_states.append("ready")
        elif (
            row.photos_asset_id is not None
            and LEGACY_PROXY_FALLBACK in live_ready.get(row.photos_asset_id, set())
        ):
            # Playable through the legacy 360p fallback: 720p still missing.
            true_720p_states.append("missing")
        elif row.proxy_state == "ready":
            # Stale stored ready with no live proxy file: 720p still missing.
            true_720p_states.append("missing")
        else:
            true_720p_states.append(row.proxy_state)
    return {
        "catalog_revision": revision,
        "total": len(rows),
        "eligibility": dict(Counter(row.eligibility for row in rows)),
        "media": dict(Counter(media_states)),
        "poster": poster_states,
        "proxy_720p": dict(Counter(true_720p_states)),
        # Legacy key kept for existing dashboards: playable proxy (720p or
        # legacy 360p counted live), identical to the generic proxy key below.
        "proxy_360p": dict(proxy_any),
        "proxy": dict(proxy_any),
        "exclusions": dict(Counter(row.exclusion_code for row in rows if row.exclusion_code)),
        "photos_local_state": dict(Counter(row.photos_local_state for row in rows)),
        "read_only": True,
    }
