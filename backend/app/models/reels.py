"""Private, expiring For You visits. A reserved position is not a view."""
from sqlalchemy import (Boolean, Column, DateTime, ForeignKey, Index, Integer, JSON, String, UniqueConstraint, event,
                        inspect, text)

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


class ReelWatchBackfill(Base):
    """Progress of copying existing playback into reel_watches (one row, id 1).

    Created with reel_watches. New visits copy the 30-day history in bounded
    batches, outside init_db's lock, resuming after visit (after_at, after_id),
    or within it after dive after_dive.
    Watched-clip exclusion starts once done is true. No row: reel_watches
    predates this table and needs no copy."""
    __tablename__ = "reel_watch_backfill"
    id = Column(Integer, primary_key=True)
    done = Column(Boolean, nullable=False, default=False)
    after_at = Column(DateTime, nullable=True)
    after_id = Column(String(32), nullable=True)
    after_dive = Column(Integer, nullable=True)


class ReelWatch(Base):
    """The viewer's latest playback of a dive, keyed for a one-row lookup.

    It excludes the dive from new visits while that visit is within the 30-day
    history; Undo deletes the row. Startup creates the table (no migration
    step), so it references only tables that always exist: visit_id is a
    plain column, and expiry and reset delete rows by visit or viewer."""
    __tablename__ = "reel_watches"
    user_id = Column(Integer, ForeignKey("app_users.id", ondelete="CASCADE"), primary_key=True)
    dive_id = Column(Integer, ForeignKey("dives.id", ondelete="CASCADE"), primary_key=True, index=True)
    visit_id = Column(String(32), nullable=False, index=True)


# Signal.view and Signal.restored in app.services.reels (checked by a test).
VIEW_BIT, RESTORED_BIT = 1, 256


def _needs_copy(target, connection, **kw):
    """Startup only records whether playback must be copied: one row read."""
    done = True
    if inspect(connection).has_table("reel_impressions"):
        done = connection.execute(text("SELECT NOT EXISTS (SELECT 1 FROM reel_impressions)")).scalar()
    connection.execute(ReelWatchBackfill.__table__.insert().values(id=1, done=done))


ReelWatch.__table__.add_is_dependent_on(ReelWatchBackfill.__table__)
event.listen(ReelWatch.__table__, "after_create", _needs_copy)
