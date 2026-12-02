"""Batched canary source lookups: parity with the single-item resolver, bounded SQL.

The legacy cache probe must pick the same preferred playable candidate as
``legacy_media.resolve_legacy_media_source`` while keeping database work
bounded no matter how many ready generations a clip accumulates: one
correlated top-one scalar probe per UUID (50 per statement) plus one fetch
by id — never a window ranking over the whole refresh history.
"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import get_settings
from app.database import Base
from app.models.dive import Dive
from app.models.diver import Diver
from app.models.media import MediaCacheEntry
from app.models.media_backbone import MediaRevision
from app.models.photos_asset import PhotosAsset
from app.models.session import Session as TrainingSession
from app.models.user_auth import AppUser, UserDiverAccess
from app.services import legacy_media


@pytest.fixture()
def canary_workspace(tmp_path, monkeypatch):
    settings = get_settings()
    previous_root = settings.media_cache_root
    settings.media_cache_root = str(tmp_path)
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    training = TrainingSession(date=datetime.now().date(), notes="canary probe")
    db.add(training)
    db.flush()
    owner = AppUser(email="owner@example.test", display_name="owner", role="friend")
    db.add(owner)
    db.flush()
    diver = Diver(display_name="owner", canonical_name="owner")
    db.add(diver)
    db.flush()
    db.add(UserDiverAccess(user_id=owner.id, diver_id=diver.id, access_kind="OWNER"))

    renditions = ["original", "proxy_720p", "proxy_360p", "poster", "animated"]
    base = datetime(2024, 1, 1)
    revisions = []
    # Deep refresh histories: 40 generations per clip mixing renditions,
    # statuses, empty paths and missing files.
    for clip in range(3):
        uuid = f"probe-video-{clip}"
        dive = Dive(session_id=training.id, dive_code="101B", performance="G",
                    performance_numeric=3, height="3m", dive_datetime=datetime.now(),
                    diver_id=diver.id, visibility="public", video_uuid=uuid)
        db.add(dive)
        db.flush()
        asset = PhotosAsset(video_uuid=uuid)
        db.add(asset)
        db.flush()
        for gen in range(40):
            rendition = renditions[(gen + clip) % len(renditions)]
            path = tmp_path / f"{uuid}-{gen}.mp4"
            # Every third file really exists; the rest exercise the
            # missing-file and empty-path branches.
            if gen % 3 == 0:
                path.write_bytes(b"cached probe video")
            storage = str(path) if gen % 5 else ""
            db.add(MediaCacheEntry(
                photos_asset_id=asset.id, media_key=f"probe-{uuid}-{gen}",
                rendition=rendition, status="ready" if gen % 7 else "failed",
                storage_path=storage, size_bytes=17,
                created_at=base + timedelta(hours=gen, minutes=clip)))
        db.add(MediaRevision(video_uuid=uuid, blob_sha256="b" * 64))
    db.commit()
    try:
        yield db
    finally:
        db.close()
        engine.dispose()
        settings.media_cache_root = previous_root


def test_batched_legacy_availability_matches_single_item_resolver(canary_workspace):
    from app.api.v1 import media_playback as playback

    db = canary_workspace
    revisions = db.query(MediaRevision).order_by(MediaRevision.id).all()
    assert len(revisions) == 3
    dives_by_uuid = {d.video_uuid: d for d in db.query(Dive).all()}

    statements: list[str] = []
    binder = db.get_bind()

    def capture(_conn, _cursor, statement, _parameters, _context, _executemany):
        statements.append(" ".join(statement.split()))

    event.listen(binder, "before_cursor_execute", capture)
    try:
        batched = playback._batched_legacy_availability(
            db, revisions, dives_by_uuid)
    finally:
        event.remove(binder, "before_cursor_execute", capture)

    expected = {
        revision.id: legacy_media.resolve_legacy_media_source(db, revision) is not None
        for revision in revisions
    }
    assert batched == expected

    # Bounded statements for the whole batch, and no ranking or sorting of
    # refresh history: each UUID rides an index-backed top-one probe.
    assert len(statements) <= 6, statements
    assert not any("OVER (" in statement.upper() for statement in statements)
    assert not any(" CASE " in f" {statement.upper()} " for statement in statements)
    assert any("LIMIT" in statement.upper() for statement in statements)
