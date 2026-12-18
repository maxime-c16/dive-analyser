"""Private For You API. Cursors and impressions are bound to a member session's account."""
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.api.v1.auth import _origin_allowed, get_current_user
from app.api.v1.dives import _library_visuals, _public_dive
from app.database import get_db
from app.models.reels import ReelPreference
from app.models.user_auth import AppUser
from app.services import dive_moments, dive_people, reels
from app.services.evaluation_access import request_map
from app.services.fediverse import optin_map


def member(request: Request, response: Response, db: Session = Depends(get_db),
           user: AppUser = Depends(get_current_user)):
    response.headers["Cache-Control"] = "private, no-store"
    if db.info.get("member_access", {}).get("user_id") != user.id:
        raise HTTPException(403, "Member session required")
    if request.method != "GET" and not _origin_allowed(request):
        raise HTTPException(403, "Origin not allowed")
    return user


router = APIRouter(prefix="/reels")


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Page(Payload):
    cursor: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}\.[1-9][0-9]{0,8}$")
    limit: int = Field(default=10, ge=1, le=20)


class Event(Payload):
    impression_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    kind: Literal["view", "skip", "replay", "complete", "social", "more", "hide", "undo_hide"]
    hide_version: int = Field(default=1, ge=1, le=2_147_483_647)


class Events(Payload):
    events: list[Event] = Field(min_length=1, max_length=50)


class Preferences(Payload):
    recommend_my_dives: bool


@router.post("/page")
def feed(payload: Page, db: Session = Depends(get_db), user: AppUser = Depends(member)):
    now = datetime.utcnow()
    rows, cursor = reels.page(db, user, payload.cursor, payload.limit, now)
    ids = [dive.id for dive, _ in rows]
    items = []
    if ids:
        owned = frozenset(db.info["member_access"]["diver_ids"])
        optins, evaluations = optin_map(db, ids), request_map(db, ids)
        visuals = _library_visuals(db, [dive.video_uuid for dive, _ in rows])
        people = dive_people.cast(db, [dive for dive, _ in rows])
        moments = dive_moments.moments(db, [dive for dive, _ in rows])
        for dive, impression_id in rows:
            attempt = _public_dive(dive, db, optins, evaluations, owned, people, moments)
            attempt.update(visuals.get(dive.video_uuid, {}))
            items.append({"impression_id": impression_id, "attempt": attempt})
    db.commit()
    if not payload.cursor:
        # After the page's commit, on the same session: one connection.
        reels.copy_watches(db, now)
    return {"items": items, "next_cursor": cursor}


@router.post("/events", status_code=204)
def events(payload: Events, db: Session = Depends(get_db), user: AppUser = Depends(member)):
    reels.record(db, user.id, payload.events, datetime.utcnow())
    db.commit()


@router.delete("/history", status_code=204)
def reset_history(db: Session = Depends(get_db), user: AppUser = Depends(member)):
    reels.reset(db, user.id)
    db.commit()


@router.get("/preferences")
def preferences(db: Session = Depends(get_db), user: AppUser = Depends(member)):
    row = db.get(ReelPreference, user.id)
    return Preferences(recommend_my_dives=row.recommend_my_dives if row else True)


@router.put("/preferences")
def update_preferences(payload: Preferences, db: Session = Depends(get_db), user: AppUser = Depends(member)):
    db.merge(ReelPreference(user_id=user.id, recommend_my_dives=payload.recommend_my_dives))
    db.commit()
    return payload
