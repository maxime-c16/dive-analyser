"""Private, expiring For You visits. A reserved position is not a view."""
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, JSON, String, UniqueConstraint

from app.database import Base

MIGRATION_ONLY = {"info": {"sql_migration_only": True}}


class ReelPreference(Base):
    __tablename__ = "reel_preferences"
    __table_args__ = MIGRATION_ONLY
    user_id = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), primary_key=True)
    recommend_my_dives = Column(Boolean, nullable=False, default=True)


class ReelVisit(Base):
    __tablename__ = "reel_visits"
    id = Column(String(32), primary_key=True)
    user_id = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime, nullable=False)
    pages = Column(Integer, nullable=False, default=0)
    exhausted = Column(Boolean, nullable=False, default=False)
    # Where the visit's newest-first walk over listed dives resumes (exclusive).
    walk_at = Column(DateTime, nullable=True)
    walk_id = Column(Integer, nullable=True)
    __table_args__ = (
        Index("ix_reel_visits_viewer", "user_id", "created_at"),
        Index("ix_reel_visits_expiry", "created_at"),
        MIGRATION_ONLY,
    )


class ReelImpression(Base):
    __tablename__ = "reel_impressions"
    id = Column(String(32), primary_key=True)
    visit_id = Column(String(32), ForeignKey("reel_visits.id", ondelete="CASCADE"), nullable=False)
    dive_id = Column(Integer, ForeignKey("dives.id", ondelete="CASCADE"), nullable=False, index=True)
    page = Column(Integer, nullable=False)
    position = Column(Integer, nullable=False)
    features = Column(JSON, nullable=False)
    first_view = Column(DateTime, nullable=True)
    reward_at = Column(DateTime, nullable=True)
    hide_version = Column(Integer, nullable=False, default=0, server_default="0")
    signals = Column(Integer, nullable=False, default=0)
    __table_args__ = (
        UniqueConstraint("visit_id", "dive_id", name="uq_reel_visit_dive"),
        UniqueConstraint("visit_id", "page", "position", name="uq_reel_visit_slot"),
        MIGRATION_ONLY,
    )


class ReelHide(Base):
    """Explicit exclusions persist until undo, reset or dive deletion, independent of visit expiry."""
    __tablename__ = "reel_hides"
    __table_args__ = MIGRATION_ONLY
    user_id = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), primary_key=True)
    dive_id = Column(Integer, ForeignKey("dives.id", ondelete="CASCADE"), primary_key=True, index=True)
    impression_id = Column(String(32), ForeignKey("reel_impressions.id", ondelete="SET NULL"), index=True)
