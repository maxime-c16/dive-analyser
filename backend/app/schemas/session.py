"""Session request/response schemas"""

from datetime import date
from typing import Optional
from pydantic import BaseModel


class SessionBase(BaseModel):
    """Base session schema"""

    date: date
    location: Optional[str] = None
    notes: Optional[str] = None
    weather: Optional[str] = None


class SessionCreate(SessionBase):
    """Session creation schema"""

    pass


class SessionUpdate(BaseModel):
    """Session update schema"""

    location: Optional[str] = None
    notes: Optional[str] = None
    weather: Optional[str] = None
