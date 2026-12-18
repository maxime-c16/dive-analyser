"""Member emails as sent, kept until the admin digest has carried them."""
from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, LargeBinary, String

from app.database import Base


class SentEmail(Base):
    __tablename__ = "sent_emails"
    id = Column(Integer, primary_key=True)
    sent_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    kind = Column(String(32), nullable=False)
    user_id = Column(Integer, ForeignKey("app_users.id", ondelete="SET NULL"), nullable=True)
    to_name = Column(String(120), nullable=False, default="")
    subject = Column(String(300), nullable=False, default="")
    ok = Column(Boolean, nullable=False)
    error = Column(String(120), nullable=True)
    # The message exactly as sent; dropped once the digest carried it.
    raw = Column(LargeBinary, nullable=True)
    mirrored_at = Column(DateTime, nullable=True)
    __table_args__ = (Index("ix_sent_emails_pending", "mirrored_at", "sent_at"),)
