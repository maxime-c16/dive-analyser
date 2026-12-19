"""Default-on (opt-out) copy of a member's own new clips into their phone's Photos app.

A web app cannot write to Photos by itself: the app offers the clips through
the share sheet, and an optional iPhone Shortcut fetches them with a personal
link. Both record what they saved here so a clip is offered once.
"""

from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String

from app.database import Base


class PhotosAutosaveSettings(Base):
    __tablename__ = "photos_autosave_settings"
    # Created by add_photos_autosave.sql, never by startup create_all().
    __table_args__ = (
        Index("uq_photos_autosave_token_hash", "token_hash", unique=True),
        {"info": {"sql_migration_only": True}},
    )

    user_id = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), primary_key=True)
    enabled = Column(Boolean, nullable=False, default=True)
    # Clips that reached the app before this moment are not offered.
    since = Column(DateTime, nullable=False, default=datetime.utcnow)
    # SHA-256 of the Shortcut link's secret; the raw value is shown once.
    token_hash = Column(String(64), nullable=True)
    token_created_at = Column(DateTime, nullable=True)
    token_last_used_at = Column(DateTime, nullable=True)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class PhotosAutosaveSaved(Base):
    __tablename__ = "photos_autosave_saved"
    __table_args__ = (
        # Deleting a dive cascades here.
        Index("ix_photos_autosave_saved_dive", "dive_id"),
        {"info": {"sql_migration_only": True}},
    )

    user_id = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), primary_key=True)
    dive_id = Column(Integer, ForeignKey("dives.id", ondelete="CASCADE"), primary_key=True)
    # app | shortcut
    via = Column(String(12), nullable=False)
    saved_at = Column(DateTime, nullable=False, default=datetime.utcnow)
