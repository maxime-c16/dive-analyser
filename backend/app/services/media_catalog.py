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
    MediaCatalogPopulationItem,
    MediaCatalogPopulationRun,
    MediaCatalogRun,
)
from app.models.photos_asset import PhotosAsset, PhotosAssetAgentIdentity
from app.services.media_jobs import ACTIVE_JOB_STATUSES, create_or_reuse_media_job


ACTIVE_RUN_STATUSES = {"requested", "cataloging", "paused"}
PLACEHOLDER_ERRORS = {"materialization_only_placeholders", "materialized_video_not_found"}
RETRYABLE_PREFIXES = ("permission_", "photos_access_", "osxphotos_export_timeout", "osxphotos_export_failed")
NEW_RECALL_MIN_FREE_BYTES = 5 * 1024**3
PROJECTED_RECALL_MIN_FREE_BYTES = 5 * 1024**3
# Growth fallback when no ready 720p observation exists yet: deliberately above
# the legacy mixed-proxy average so a 360p-dominated cache never shrinks the
# projection. Informational only; free-space gates use source-byte peaks.
MISSING_720P_GROWTH_FALLBACK_BYTES = 1_000_000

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


def _ready_720p_asset_ids(db: Session, asset_ids: set[int]) -> set[int]:
    """Return asset ids with a ready proxy_720p cache entry."""
    return {asset_id for asset_id, renditions in _live_ready_map(db, asset_ids).items() if TARGET_PROXY_RENDITION in renditions}


def _target_ready(row: CaptionedMediaCatalog, live_ready: dict[int, set[str]]) -> bool:
    """True only when live poster AND live TRUE 720p are ready (fallback 360p excluded)."""
    if not row.photos_asset_id:
        return False
    renditions = live_ready.get(row.photos_asset_id, set())
    return "poster" in renditions and TARGET_PROXY_RENDITION in renditions


def _live_poster_ready(row: CaptionedMediaCatalog, live_ready: dict[int, set[str]]) -> bool:
    if not row.photos_asset_id:
        return False
    return "poster" in live_ready.get(row.photos_asset_id, set())


def _live_proxy_ready(row: CaptionedMediaCatalog, live_ready: dict[int, set[str]]) -> bool:
    """Playable proxy: live 720p preferred, legacy 360p accepted as fallback."""
    if not row.photos_asset_id:
        return False
    renditions = live_ready.get(row.photos_asset_id, set())
    return TARGET_PROXY_RENDITION in renditions or LEGACY_PROXY_FALLBACK in renditions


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


def catalog_population_plan(db: Session, *, scope: str = "all_eligible_captioned") -> dict:
    revision = db.execute(select(func.max(CaptionedMediaCatalog.catalog_revision))).scalar_one_or_none()
    if not revision:
        raise ValueError("catalog_not_available")
    rows = db.execute(select(CaptionedMediaCatalog).where(
        CaptionedMediaCatalog.catalog_revision == revision,
        CaptionedMediaCatalog.eligibility == "eligible",
    )).scalars().all()
    now = datetime.utcnow()
    # Live poster + 720p coverage: rows stored before Lot B may still say
    # "ready" for a poster + legacy-360p asset, and cleanup can evict a
    # poster after cataloging. Target readiness, growth and counters are
    # decided here from live ready cache entries, never from stored states.
    live_ready = _live_ready_map(db, {row.photos_asset_id for row in rows if row.photos_asset_id})
    ready_720p = {asset_id for asset_id, renditions in live_ready.items() if TARGET_PROXY_RENDITION in renditions}
    planned = []
    for row in rows:
        if _target_ready(row, live_ready):
            priority_class, priority = "cached", 999
        elif row.representative_role == "median":
            priority_class, priority = "P1", 20
        elif row.representative_role in {"high", "low"}:
            priority_class, priority = "P1", 30 if row.representative_role == "high" else 40
        elif row.captured_at and row.captured_at >= now - timedelta(days=180):
            priority_class, priority = "P2", 50
        elif row.last_error_code and row.last_error_code.startswith(RETRYABLE_PREFIXES):
            priority_class, priority = "P4", 80
        else:
            priority_class, priority = "P3", 70
        planned.append((row, priority_class, priority))
    planned.sort(key=lambda value: (value[2], -(value[0].captured_at.timestamp() if value[0].captured_at else 0), value[0].id))

    active = [value for value in planned if value[1] != "cached"]
    known_sizes = [int(row.estimated_source_bytes) for row, _, _ in active if row.estimated_source_bytes]
    peak_source = max(known_sizes, default=500_000_000)
    rolling_peak = min(max(int(peak_source * 2.5), 1_250_000_000), 3 * 1024**3)
    avg_poster = db.execute(select(func.avg(MediaCacheEntry.size_bytes)).where(MediaCacheEntry.rendition == "poster", MediaCacheEntry.status == "ready")).scalar() or 100_000
    # A missing 720p output is estimated from TRUE 720p observations only: a
    # cache dominated by small legacy 360p files must not shrink the
    # projection. With no 720p observation yet, use the conservative fallback.
    avg_proxy_720p = db.execute(select(func.avg(MediaCacheEntry.size_bytes)).where(MediaCacheEntry.rendition == "proxy_720p", MediaCacheEntry.status == "ready")).scalar()
    avg_proxy = int(avg_proxy_720p) if avg_proxy_720p else MISSING_720P_GROWTH_FALLBACK_BYTES
    # A 360p-playable asset still needs its 720p upgrade, and an evicted
    # poster must be rebuilt: growth counts live missing poster + missing
    # true 720p, never stale stored states.
    final_growth = int(sum(
        (0 if _live_poster_ready(row, live_ready) else avg_poster)
        + (0 if row.photos_asset_id in ready_720p else avg_proxy)
        for row, _, _ in active
    ))
    agent = db.get(MediaAgent, "mac-media-01")
    free = int(agent.internal_free_bytes or 0) if agent else 0
    blocked = []
    if not agent or agent.photos_access_status != "ok":
        blocked.append("photos_access_not_ok")
    if free < NEW_RECALL_MIN_FREE_BYTES:
        blocked.append("free_space_below_new_recall_gate")
    if free - rolling_peak < PROJECTED_RECALL_MIN_FREE_BYTES:
        blocked.append("projected_free_space_below_recall_gate")
    counts = Counter(priority_class for _, priority_class, _ in planned)
    # Playable fallback pending a TRUE 720p upgrade: live poster + live
    # legacy 360p present, live 720p missing. Poster-only assets have no
    # playable fallback and are excluded; 720p-ready assets are excluded;
    # stale stored 360p with no live entry is excluded (live map only).
    pending_720p_upgrades = sum(
        1 for row, _, _ in active
        if _live_poster_ready(row, live_ready)
        and row.photos_asset_id is not None
        and LEGACY_PROXY_FALLBACK in live_ready.get(row.photos_asset_id, set())
        and row.photos_asset_id not in ready_720p
    )
    return {
        "dry_run": True,
        "scope": scope,
        "catalog_revision": revision,
        "total_eligible_assets": len(rows),
        "already_fully_ready": counts.get("cached", 0),
        "poster_only": sum(1 for row, _, _ in active if _live_poster_ready(row, live_ready) and not _live_proxy_ready(row, live_ready)),
        "fully_missing": sum(1 for row, _, _ in active if not _live_poster_ready(row, live_ready) and not _live_proxy_ready(row, live_ready)),
        # Playable through the legacy 360p fallback but still missing TRUE
        # 720p: these assets are scheduled for a 720p upgrade, not skipped.
        "playable_fallback_pending_720p": pending_720p_upgrades,
        "retryable": counts.get("P4", 0),
        "priority_counts": dict(counts),
        "known_source_bytes": sum(known_sizes),
        "unknown_source_items": len(active) - len(known_sizes),
        "estimated_mac_rolling_peak_bytes": rolling_peak,
        "estimated_debian_cache_growth_bytes": final_growth,
        "current_free_bytes": free,
        "projected_free_bytes_at_peak": free - rolling_peak,
        "blocked_reasons": blocked,
        "execution_allowed": not blocked,
        "jobs_created": 0,
        "recalls_created": 0,
        "source_files_created": 0,
        "sample": [{"catalog_item_id": row.id, "priority_class": cls, "priority": priority, "dive_code": row.canonical_dive_code, "needs_720p_upgrade": row.photos_asset_id not in ready_720p} for row, cls, priority in planned[:20]],
    }


def _population_candidates(db: Session, catalog_item_ids: list[int] | None = None) -> list[tuple[CaptionedMediaCatalog, str, int]]:
    revision = db.execute(select(func.max(CaptionedMediaCatalog.catalog_revision))).scalar_one_or_none()
    if not revision:
        raise ValueError("catalog_not_available")
    # A pre-Lot-B run could complete poster + 360p as target-ready. Reconsider
    # success-completed items ("ready", "skipped_cached") against the CURRENT
    # live target (poster + TRUE 720p): anything still missing its upgrade or
    # evicted since stays a candidate. Failure outcomes ("partial",
    # "unavailable") keep their terminal exclusion, so retry and
    # permanent-failure semantics are unchanged. Intra-run dedup is intact:
    # each catalog row is considered once per run and the unique
    # (run_id, catalog_item_id) index rejects duplicates; job creation still
    # reuses an active job instead of duplicating it.
    stmt = select(CaptionedMediaCatalog).where(
        CaptionedMediaCatalog.catalog_revision == revision,
        CaptionedMediaCatalog.eligibility == "eligible",
        CaptionedMediaCatalog.id.not_in(
            select(MediaCatalogPopulationItem.catalog_item_id).where(
                MediaCatalogPopulationItem.completed_at.is_not(None),
                MediaCatalogPopulationItem.status.not_in(("ready", "skipped_cached")),
            )
        ),
    )
    if catalog_item_ids:
        stmt = stmt.where(CaptionedMediaCatalog.id.in_(catalog_item_ids))
    rows = db.execute(stmt).scalars().all()
    # Live poster + 720p coverage: never trust stored readiness alone — rows
    # stored before Lot B may say "ready" for a poster + legacy-360p asset,
    # and cleanup can evict a poster after cataloging. Only live poster +
    # live TRUE 720p is a target-ready cache hit.
    live_ready = _live_ready_map(db, {row.photos_asset_id for row in rows if row.photos_asset_id})
    rows = [row for row in rows if not _target_ready(row, live_ready)]
    now = datetime.utcnow()
    candidates = []
    for row in rows:
        if row.representative_role == "median":
            cls, priority = "P1", 20
        elif row.representative_role in {"high", "low"}:
            cls, priority = "P1", 30 if row.representative_role == "high" else 40
        elif row.captured_at and row.captured_at >= now - timedelta(days=180):
            cls, priority = "P2", 50
        elif row.last_error_code and row.last_error_code.startswith(RETRYABLE_PREFIXES):
            cls, priority = "P4", 80
        else:
            cls, priority = "P3", 70
        candidates.append((row, cls, priority))
    candidates.sort(key=lambda value: (value[2], -(value[0].captured_at.timestamp() if value[0].captured_at else 0), value[0].id))
    return candidates


def start_catalog_population_run(
    db: Session, *, limit: int, stage: int, catalog_item_ids: list[int] | None = None,
    auto_rollover: bool = False,
) -> MediaCatalogPopulationRun:
    active = db.execute(select(MediaCatalogPopulationRun).where(
        MediaCatalogPopulationRun.status.in_({"running", "paused"}),
    )).scalars().first()
    if active:
        raise ValueError("catalog_population_run_already_active")
    plan = catalog_population_plan(db)
    if not plan["execution_allowed"]:
        raise ValueError("catalog_population_blocked:" + ",".join(plan["blocked_reasons"]))
    candidates = _population_candidates(db, catalog_item_ids)[:limit]
    run = MediaCatalogPopulationRun(
        catalog_revision=plan["catalog_revision"], status="running", scope="bounded",
        stage=stage, total_items=len(candidates), started_at=datetime.utcnow(), plan_snapshot=plan,
    )
    if auto_rollover:
        run.plan_snapshot = {
            **plan,
            "rolling_successor": {
                "enabled": True,
                "batch_limit": limit,
                "state": "armed",
                "created_from_stage": stage,
            },
        }
    db.add(run)
    db.flush()
    # Seed item labels from live ready entries (bounded batched queries): a stored
    # ready whose file was evicted after cataloging must not look done here.
    live_ready = _live_ready_map(db, {row.photos_asset_id for row, _, _ in candidates if row.photos_asset_id})
    for row, priority_class, priority in candidates:
        db.add(MediaCatalogPopulationItem(
            run_id=run.id, catalog_item_id=row.id, priority=priority,
            priority_class=priority_class, status="planned",
            poster_status=_stored_unless_stale_ready(row.poster_state, _live_poster_ready(row, live_ready)),
            proxy_status=_stored_unless_stale_ready(row.proxy_state, _live_proxy_ready(row, live_ready)),
            source_status=row.source_state,
        ))
    db.flush()
    return refresh_catalog_population_run(db, run)


def arm_catalog_population_rollover(
    db: Session, run: MediaCatalogPopulationRun, *, batch_limit: int = 200,
) -> MediaCatalogPopulationRun:
    """Persist a safe, one-run-at-a-time successor chain for a bounded stress run."""
    if run.status not in {"running", "paused"}:
        raise ValueError("catalog_population_run_not_active")
    if not 1 <= batch_limit <= 200:
        raise ValueError("catalog_population_batch_limit_invalid")
    snapshot = dict(run.plan_snapshot or {})
    snapshot["rolling_successor"] = {
        "enabled": True,
        "batch_limit": batch_limit,
        "state": "armed",
        "created_from_stage": run.stage,
    }
    run.plan_snapshot = snapshot
    db.add(run)
    db.flush()
    return run


def _start_armed_successor(db: Session, run: MediaCatalogPopulationRun) -> MediaCatalogPopulationRun | None:
    successor = dict((run.plan_snapshot or {}).get("rolling_successor") or {})
    if not successor.get("enabled") or successor.get("successor_run_id"):
        return None
    plan = catalog_population_plan(db)
    if not plan["execution_allowed"]:
        successor["state"] = "waiting_for_gates"
        successor["blocked_reasons"] = plan["blocked_reasons"]
        run.plan_snapshot = {**dict(run.plan_snapshot or {}), "rolling_successor": successor}
        return None
    if not _population_candidates(db):
        successor["state"] = "exhausted"
        run.plan_snapshot = {**dict(run.plan_snapshot or {}), "rolling_successor": successor}
        return None
    # The parent was just marked complete. Flush before the active-run guard
    # queries it, otherwise it can see its stale running status.
    db.flush()
    next_run = start_catalog_population_run(
        db,
        limit=int(successor.get("batch_limit", 200)),
        stage=max(run.stage + 1, 4),
        auto_rollover=True,
    )
    successor.update({"state": "started", "successor_run_id": next_run.id, "started_at": datetime.utcnow().isoformat()})
    run.plan_snapshot = {**dict(run.plan_snapshot or {}), "rolling_successor": successor}
    db.add(run)
    db.flush()
    return next_run


def advance_armed_catalog_population_rollovers(db: Session) -> list[int]:
    """Heartbeat-safe controller: advance one active item, then hand off completed runs."""
    active = db.execute(select(MediaCatalogPopulationRun).where(
        MediaCatalogPopulationRun.status == "running",
    ).order_by(MediaCatalogPopulationRun.started_at)).scalars().all()
    for run in active:
        refresh_catalog_population_run(db, run)

    completed = db.execute(select(MediaCatalogPopulationRun).where(
        MediaCatalogPopulationRun.status == "complete",
    ).order_by(MediaCatalogPopulationRun.completed_at.desc())).scalars().all()
    started: list[int] = []
    for run in completed:
        next_run = _start_armed_successor(db, run)
        if next_run:
            started.append(next_run.id)
            break  # The active-run guard guarantees one lease stream.
    return started


def _ready_renditions(db: Session, catalog: CaptionedMediaCatalog) -> set[str]:
    if not catalog.photos_asset_id:
        return set()
    return set(db.execute(select(MediaCacheEntry.rendition).where(
        MediaCacheEntry.photos_asset_id == catalog.photos_asset_id,
        MediaCacheEntry.status == "ready",
        MediaCacheEntry.rendition.in_({"poster", "proxy_720p", "proxy_360p"}),
    )).scalars())


def _finish_population_item(run: MediaCatalogPopulationRun, item: MediaCatalogPopulationItem, status: str) -> None:
    if item.completed_at:
        return
    item.status = status
    item.completed_at = datetime.utcnow()
    run.completed_items += 1
    if status == "ready":
        run.ready_items += 1
    elif status == "partial":
        run.partial_items += 1
    elif status == "unavailable":
        run.unavailable_items += 1
    elif status == "skipped_cached":
        run.skipped_items += 1


def refresh_catalog_population_run(db: Session, run: MediaCatalogPopulationRun) -> MediaCatalogPopulationRun:
    if run.status != "running":
        return run
    agent = db.get(MediaAgent, "mac-media-01")
    if not agent or agent.photos_access_status != "ok":
        run.status = "paused"
        run.pause_reason = "photos_access_not_ok"
        run.paused_at = datetime.utcnow()
        return run
    if int(agent.internal_free_bytes or 0) < NEW_RECALL_MIN_FREE_BYTES:
        run.status = "paused"
        run.pause_reason = "free_space_below_new_recall_gate"
        run.paused_at = datetime.utcnow()
        return run

    item = db.execute(select(MediaCatalogPopulationItem).where(
        MediaCatalogPopulationItem.run_id == run.id,
        MediaCatalogPopulationItem.completed_at.is_(None),
    ).order_by(MediaCatalogPopulationItem.priority, MediaCatalogPopulationItem.id)).scalars().first()
    if not item:
        run.status = "complete"
        run.completed_at = datetime.utcnow()
        run.current_item_id = None
        _start_armed_successor(db, run)
        return run
    run.current_item_id = item.id
    catalog = db.get(CaptionedMediaCatalog, item.catalog_item_id)
    if not catalog or not catalog.photos_asset_id:
        item.last_error_code = "catalog_asset_missing"
        _finish_population_item(run, item, "unavailable")
        return refresh_catalog_population_run(db, run)
    ready = _ready_renditions(db, catalog)
    item.poster_status = _stored_unless_stale_ready(item.poster_status, "poster" in ready)
    # proxy_status reports the playable fallback (720p preferred, legacy 360p
    # accepted) for dashboards, but the item only completes once TRUE 720p is
    # ready: a poster + 360p asset keeps running until its 720p lands.
    item.proxy_status = _stored_unless_stale_ready(
        item.proxy_status, "proxy_720p" in ready or "proxy_360p" in ready
    )
    if "poster" in ready and "proxy_720p" in ready:
        _finish_population_item(run, item, "ready")
        db.flush()
        return refresh_catalog_population_run(db, run)

    rendition = "poster" if "poster" not in ready else "proxy_720p"
    job_id_field = "poster_job_id" if rendition == "poster" else "proxy_job_id"
    job = db.get(MediaJob, getattr(item, job_id_field)) if getattr(item, job_id_field) else None
    # A run active across the Lot-B deploy can point proxy_job_id at a legacy
    # proxy_360p job. That job may still serve other consumers, so never
    # cancel/delete it: clear only this item's stale pointer and create/reuse
    # the target 720p job below. The stale pointer must not count as target
    # readiness, nor must an old failed/unavailable 360p read as a 720p
    # failure while the 720p upgrade never ran.
    if job is not None and (job.rendition != rendition or job.photos_asset_id != catalog.photos_asset_id):
        setattr(item, job_id_field, None)
        job = None
    if job and job.status in {"failed", "unavailable"}:
        item.last_error_code = (job.last_error or job.status).split(":", 1)[0]
        previous = db.execute(select(MediaCatalogPopulationItem).where(
            MediaCatalogPopulationItem.run_id == run.id,
            MediaCatalogPopulationItem.completed_at.is_not(None),
        ).order_by(MediaCatalogPopulationItem.completed_at.desc())).scalars().first()
        if rendition == "poster":
            item.poster_status = job.status
            _finish_population_item(run, item, "unavailable")
        else:
            # A failed 720p upgrade must not hide a live playable fallback:
            # poster + 360p stays proxy ready while the item finishes partial
            # with the upgrade error. Only announce failed/unavailable when no
            # live 720p or 360p entry exists.
            if "proxy_720p" not in ready and "proxy_360p" not in ready:
                item.proxy_status = job.status
            _finish_population_item(run, item, "partial")
        db.flush()
        if (
            item.last_error_code == "osxphotos_export_timeout"
            and previous
            and previous.last_error_code == "osxphotos_export_timeout"
        ):
            run.status = "paused"
            run.pause_reason = "two_consecutive_photos_timeouts"
            run.paused_at = datetime.utcnow()
            db.add(run)
            db.flush()
            return run
        return refresh_catalog_population_run(db, run)
    if job and job.status == "ready":
        if rendition in ready:
            setattr(item, f"{rendition.replace('proxy_720p', 'proxy').replace('proxy_360p', 'proxy')}_status", "ready")
            return refresh_catalog_population_run(db, run)
        # Ready job with no live ready cache entry: the file was evicted
        # after the job completed (finalize commits the cache entry and the
        # ready status atomically in media.py _finalize_and_commit, so a
        # ready-without-entry state cannot be a finalize race). The stale
        # pointer would otherwise return here on every refresh, leaving the
        # run active and blocking later runs. Clear only this item's pointer
        # — never the historic job row others may reference — and fall
        # through to queue/reuse a REPLACEMENT below. create_or_reuse only
        # reuses ACTIVE jobs for the same media_key, so the historic ready
        # job is never reused and an already-queued replacement is deduped
        # instead of duplicated (one replacement per refresh, progress on
        # the next poll, finish once its entry lands).
        setattr(item, job_id_field, None)
        db.flush()
        job = None
    if not job:
        asset = db.get(PhotosAsset, catalog.photos_asset_id)
        _, job, _ = create_or_reuse_media_job(db, asset, rendition, f"catalog_population_stage_{run.stage}")
        job.priority = 15 + run.stage
        job.max_attempts = min(job.max_attempts or 2, 2)
        setattr(item, job_id_field, job.id)
    item.status = job.status if job.status in ACTIVE_JOB_STATUSES else "queued"
    item.attempt_count = max(item.attempt_count, job.attempts or 0)
    return run


def catalog_population_run_summary(db: Session, run: MediaCatalogPopulationRun) -> dict:
    refresh_catalog_population_run(db, run)
    db.flush()
    current = db.get(MediaCatalogPopulationItem, run.current_item_id) if run.current_item_id else None
    catalog = db.get(CaptionedMediaCatalog, current.catalog_item_id) if current else None
    return {
        "id": run.id, "status": run.status, "stage": run.stage,
        "total_items": run.total_items, "completed_items": run.completed_items,
        "ready_items": run.ready_items, "partial_items": run.partial_items,
        "unavailable_items": run.unavailable_items, "skipped_items": run.skipped_items,
        "pause_reason": run.pause_reason,
        "rolling_successor": (run.plan_snapshot or {}).get("rolling_successor"),
        "current": ({"item_id": current.id, "catalog_item_id": current.catalog_item_id,
                     "dive_code": catalog.canonical_dive_code if catalog else None,
                     "status": current.status, "poster_status": current.poster_status,
                     "proxy_status": current.proxy_status, "last_error_code": current.last_error_code}
                    if current else None),
    }


def resume_catalog_population_run(db: Session, run: MediaCatalogPopulationRun) -> MediaCatalogPopulationRun:
    if run.status != "paused":
        raise ValueError("catalog_population_run_not_paused")
    plan = catalog_population_plan(db)
    if not plan["execution_allowed"]:
        raise ValueError("catalog_population_blocked:" + ",".join(plan["blocked_reasons"]))
    run.status = "running"
    run.pause_reason = None
    run.paused_at = None
    db.add(run)
    db.flush()
    return refresh_catalog_population_run(db, run)
