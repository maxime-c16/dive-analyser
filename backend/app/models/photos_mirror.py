"""App-only clips copied back into Apple Photos.

One row per dive and target. `library` is the primary diver's own library
(album DiveAnalyser); `shared:<diver_id>` posts that diver's clips to an
iCloud shared album. `local_uuid` is the Photos UUID the media Mac received
for the copy; video sync uses it to ignore that copy instead of creating a
second dive.
"""

from datetime import datetime

from sqlalchemy import BigInteger, Column, DateTime, ForeignKey, Integer, String, UniqueConstraint

from app.database import Base


class PhotosMirrorImport(Base):
    __tablename__ = "photos_mirror_imports"
    # Created by add_photos_mirror_imports.sql, never by startup create_all().
    __table_args__ = (
        UniqueConstraint("dive_id", "target", name="uq_photos_mirror_imports_dive_target"),
        {"info": {"sql_migration_only": True}},
    )

    id = Column(Integer, primary_key=True)
    dive_id = Column(Integer, ForeignKey("dives.id", ondelete="CASCADE"), nullable=False)
    # library | shared:<diver_id>
    target = Column(String(40), nullable=False, default="library", server_default="library")
    candidate_id = Column(Integer, ForeignKey("session_clip_candidates.id", ondelete="SET NULL"), nullable=True)
    # queued | leased | imported | failed
    status = Column(String(16), nullable=False, default="queued", index=True)
    attempts = Column(Integer, nullable=False, default=0)
    agent_id = Column(String(100), nullable=True)
    lease_token = Column(String(36), nullable=True)
    claimed_until = Column(DateTime, nullable=True)
    last_error = Column(String(240), nullable=True)
    local_uuid = Column(String(100), nullable=True, unique=True)
    source_etag = Column(String(80), nullable=True)
    sha256 = Column(String(64), nullable=True)
    size_bytes = Column(BigInteger, nullable=True)
    # Title/caption/keywords/favorite last applied in Photos (null: not yet).
    metadata_sha256 = Column(String(64), nullable=True)
    metadata_checked_at = Column(DateTime, nullable=True)
    metadata_retry_at = Column(DateTime, nullable=True)
    imported_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
