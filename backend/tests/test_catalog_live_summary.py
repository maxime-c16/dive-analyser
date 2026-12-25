"""Catalog counts come from the files that exist now, not from the last scan.

Target readiness is poster + true 720p. A legacy 360p keeps the clip playable
(proxy "ready") but leaves the media "partial".
"""

import hashlib
from datetime import datetime

from app.models.dive import Dive
from app.models.media import MediaAgent, MediaCacheEntry
from app.models.media_catalog import CaptionedMediaCatalog
from app.models.photos_asset import PhotosAsset, PhotosAssetAgentIdentity
from app.models.session import Session as SessionModel
from app.services.media_catalog import catalog_summary, ingest_catalog_chunk, start_catalog_run


def _seed_agent(test_db, free_bytes=40 * 1024**3):
    test_db.add(MediaAgent(
        id="mac-media-01", hostname="mac-server.local",
        api_key_sha256=hashlib.sha256(("k" * 48).encode()).hexdigest(),
        active=True, leasing_enabled=True, capabilities=["poster", "proxy_720p"],
        photos_access_status="ok", internal_free_bytes=free_bytes,
        last_seen_at=datetime.utcnow(),
    ))
    test_db.flush()


def _seed_catalog_asset(test_db, session, *, tag, code="103B", days=0):
    local_uuid = f"{tag}-1111-4111-8111-111111111111"[:36]
    asset = PhotosAsset(video_uuid=f"lotb-pop-{tag}", cloud_guid=f"cloud-{tag}", media_type="video")
    test_db.add(asset)
    test_db.flush()
    dive = Dive(
        session_id=session.id, dive_code=code, position=code[-1],
        performance="G", performance_numeric=3, height="1m",
        is_lineup=False, is_sync=False, video_uuid=asset.video_uuid,
        photos_asset_id=asset.id, raw_caption=f"{code} G 1m",
        dive_datetime=datetime(2026, 1, 1),
    )
    test_db.add(dive)
    test_db.flush()
    test_db.add(PhotosAssetAgentIdentity(
        photos_asset_id=asset.id, agent_id="mac-media-01",
        local_uuid=local_uuid, cloud_guid=f"cloud-{tag}",
    ))
    test_db.flush()
    return asset, local_uuid


def _ready(test_db, asset, rendition, key):
    test_db.add(MediaCacheEntry(
        photos_asset_id=asset.id, media_key=key, rendition=rendition,
        storage_path=f"/tmp/{key}",
        content_type="image/jpeg" if rendition == "poster" else "video/mp4",
        size_bytes=100, status="ready",
    ))


def _ingest(test_db, local_uuid, cloud, checkpoint=1):
    run = start_catalog_run(test_db, "mac-media-01")
    run.status = "cataloging"
    ingest_catalog_chunk(test_db, run, [{
        "agent_local_uuid": local_uuid, "cloud_fingerprint": cloud,
        "raw_caption": "103B G 1m", "captured_at": datetime(2026, 1, 1),
        "duration_seconds": 12.0, "width": 1920, "height": 1080,
        "estimated_source_bytes": 20_000_000, "filename": "clip.mov",
        "local_available": False, "is_missing": True, "in_cloud": True,
        "is_hidden": False,
        "parsed_metadata": {"dive_code": "103B", "height": "1m", "performance": "G"},
    }], checkpoint)
    test_db.commit()
    return run


def _row(test_db):
    return test_db.query(CaptionedMediaCatalog).one()


def test_ingest_poster_plus_360p_is_partial_but_playable(test_db):
    _seed_agent(test_db)
    session = SessionModel(date=datetime(2026, 1, 1).date())
    test_db.add(session)
    test_db.flush()
    asset, local_uuid = _seed_catalog_asset(test_db, session, tag="p360")
    _ready(test_db, asset, "poster", "p" * 64)
    _ready(test_db, asset, "proxy_360p", "q" * 64)
    test_db.commit()
    _ingest(test_db, local_uuid, "cloud-p360")

    row = _row(test_db)
    # Production target missing: not ready. Legacy fallback readable: proxy ready.
    assert row.media_state == "partial"
    assert row.proxy_state == "ready"
    assert row.poster_state == "ready"


def test_ingest_poster_plus_true_720p_is_ready(test_db):
    _seed_agent(test_db)
    session = SessionModel(date=datetime(2026, 1, 1).date())
    test_db.add(session)
    test_db.flush()
    asset, local_uuid = _seed_catalog_asset(test_db, session, tag="p720")
    _ready(test_db, asset, "poster", "r" * 64)
    _ready(test_db, asset, "proxy_720p", "s" * 64)
    test_db.commit()
    _ingest(test_db, local_uuid, "cloud-p720")

    row = _row(test_db)
    assert row.media_state == "ready"
    assert row.proxy_state == "ready"


def _cataloged(test_db, tag, *renditions):
    """One asset scanned while the given renditions were ready."""
    _seed_agent(test_db)
    session = SessionModel(date=datetime(2026, 1, 1).date())
    test_db.add(session)
    test_db.flush()
    asset, local_uuid = _seed_catalog_asset(test_db, session, tag=tag)
    for index, rendition in enumerate(renditions):
        _ready(test_db, asset, rendition, f"{index + 1}a" * 32)
    test_db.commit()
    _ingest(test_db, local_uuid, f"cloud-{tag}")
    return asset


def _evict(test_db, asset, rendition):
    test_db.query(MediaCacheEntry).filter_by(photos_asset_id=asset.id, rendition=rendition).delete()
    test_db.commit()


def test_summary_forgets_an_evicted_poster(test_db):
    asset = _cataloged(test_db, "evict", "poster", "proxy_720p")
    _evict(test_db, asset, "poster")
    assert _row(test_db).poster_state == "ready"  # the stored state is stale

    summary = catalog_summary(test_db)
    assert summary["poster"] == {"missing": 1}
    assert summary["proxy"] == {"ready": 1}
    assert summary["media"].get("ready", 0) == 0


def test_summary_counts_a_720p_added_after_the_scan(test_db):
    asset = _cataloged(test_db, "late720", "poster")
    _ready(test_db, asset, "proxy_720p", "f2" * 32)
    test_db.commit()
    assert _row(test_db).proxy_state == "missing"  # no rescan ran

    summary = catalog_summary(test_db)
    assert summary["proxy"] == {"ready": 1}
    assert summary["proxy_720p"] == {"ready": 1}
    assert summary["media"] == {"ready": 1}


def test_summary_calls_a_clip_left_with_360p_playable_but_partial(test_db):
    asset = _cataloged(test_db, "drop720", "poster", "proxy_720p", "proxy_360p")
    _evict(test_db, asset, "proxy_720p")

    summary = catalog_summary(test_db)
    assert summary["proxy"] == {"ready": 1}
    assert summary["proxy_720p"] == {"missing": 1}
    assert summary["media"] == {"partial": 1}
