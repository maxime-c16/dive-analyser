"""Member reactions and discussion, scoped through the dive foreign key."""
from datetime import datetime
from sqlalchemy import Column, DateTime, ForeignKey, Integer, String, CheckConstraint, JSON, UniqueConstraint
from app.database import Base


class DiveLike(Base):
    __tablename__ = 'dive_likes'
    dive_id = Column(Integer, ForeignKey('dives.id', ondelete='CASCADE'), primary_key=True)
    user_id = Column(Integer, ForeignKey('app_users.id', ondelete='CASCADE'), primary_key=True)
    # Unknown (NULL) for likes recorded before the activity history existed.
    created_at = Column(DateTime, nullable=True, default=datetime.utcnow)


class DiveComment(Base):
    __tablename__ = 'dive_comments'
    id = Column(Integer, primary_key=True)
    dive_id = Column(Integer, ForeignKey('dives.id', ondelete='CASCADE'), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey('app_users.id', ondelete='CASCADE'))
    guest_id = Column(Integer, ForeignKey('dive_guests.id', ondelete='CASCADE'))
    parent_id = Column(Integer, ForeignKey('dive_comments.id', ondelete='CASCADE'), nullable=True, index=True)
    body = Column(String(2000), nullable=False)
    mentions = Column(JSON, nullable=False, default=list, server_default='[]')
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    __table_args__ = (CheckConstraint('(user_id IS NULL) <> (guest_id IS NULL)', name='ck_dive_comment_author'), CheckConstraint('length(body) BETWEEN 1 AND 2000', name='ck_dive_comment_length'),)


class DiveCommentLike(Base):
    __tablename__ = 'dive_comment_likes'
    comment_id = Column(Integer, ForeignKey('dive_comments.id', ondelete='CASCADE'), primary_key=True)
    user_id = Column(Integer, ForeignKey('app_users.id', ondelete='CASCADE'), primary_key=True)
    created_at = Column(DateTime, nullable=True, default=datetime.utcnow)


class DiveGuestCommentLike(Base):
    __tablename__ = 'dive_guest_comment_likes'
    comment_id = Column(Integer, ForeignKey('dive_comments.id', ondelete='CASCADE'), primary_key=True)
    guest_id = Column(Integer, ForeignKey('dive_guests.id', ondelete='CASCADE'), primary_key=True)
    created_at = Column(DateTime, nullable=True, default=datetime.utcnow)


class DiveReaction(Base):
    """A one-tap reaction from the club's catalog (services/reaction_catalog). The heart stays in dive_likes."""
    __tablename__ = 'dive_reactions'
    dive_id = Column(Integer, ForeignKey('dives.id', ondelete='CASCADE'), primary_key=True)
    user_id = Column(Integer, ForeignKey('app_users.id', ondelete='CASCADE'), primary_key=True)
    kind = Column(String(16), primary_key=True)
    source = Column(String(8), nullable=False, default='app', server_default='app')
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    __table_args__ = (
        CheckConstraint("source IN ('app', 'email')", name='ck_dive_reaction_source'),
    )


class EmailActionToken(Base):
    """One token per email: records its recipient's reactions, never signs in."""
    __tablename__ = 'email_action_tokens'
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('app_users.id', ondelete='CASCADE'), nullable=False, index=True)
    token_hash = Column(String(64), nullable=False, unique=True)
    expires_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class SessionVote(Base):
    """A member's vote for the plongeon du jour of one session (someone else's plongeon)."""
    __tablename__ = 'session_votes'
    session_id = Column(Integer, ForeignKey('sessions.id', ondelete='CASCADE'), primary_key=True)
    user_id = Column(Integer, ForeignKey('app_users.id', ondelete='CASCADE'), primary_key=True)
    dive_id = Column(Integer, ForeignKey('dives.id', ondelete='CASCADE'), nullable=False, index=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class ClubEmailLog(Base):
    """What club email went to whom: (user, kind, ref) is sent once."""
    __tablename__ = 'club_email_log'
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey('app_users.id', ondelete='CASCADE'), nullable=False)
    kind = Column(String(16), nullable=False)
    ref = Column(String(40), nullable=False)
    sent_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    __table_args__ = (UniqueConstraint('user_id', 'kind', 'ref', name='uq_club_email_log'),)
