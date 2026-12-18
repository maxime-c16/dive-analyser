"""Who is in a dive, as the player shows it: name, picture, profile.

One query set per page of dives, never one per dive. A diver claimed by an
active account shows that account's name and picture and links to its
profile; an unclaimed diver shows its own name, no picture and no profile.
"""
from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.diver import Diver
from app.models.user_auth import AppUser, UserDiverAccess
from app.services.member_avatar import avatar_identity


def people(db: Session, diver_ids: Iterable[Optional[int]]) -> dict[int, dict]:
    """``{diver_id: {diver_id, display_name, user_id, avatar_url, avatar_hud}}``."""
    ids = sorted({diver_id for diver_id in diver_ids if diver_id})
    if not ids:
        return {}
    names = dict(db.execute(select(Diver.id, Diver.display_name).where(Diver.id.in_(ids))).all())
    owners: dict[int, AppUser] = {}
    rows = db.execute(
        select(UserDiverAccess.diver_id, AppUser)
        .join(AppUser, AppUser.id == UserDiverAccess.user_id)
        .where(UserDiverAccess.diver_id.in_(ids), UserDiverAccess.access_kind == "OWNER",
               AppUser.is_active.is_(True))
        .order_by(UserDiverAccess.diver_id, AppUser.id)
    ).all()
    for diver_id, user in rows:
        owners.setdefault(diver_id, user)  # the oldest account, when several
    out = {}
    for diver_id in ids:
        if diver_id not in names:
            continue  # outside the viewer's scope
        user = owners.get(diver_id)
        if user is not None:
            out[diver_id] = {"diver_id": diver_id, "display_name": user.display_name or names[diver_id],
                             "user_id": user.id, **avatar_identity(user)}
        else:
            out[diver_id] = {"diver_id": diver_id, "display_name": names[diver_id],
                             "user_id": None, "avatar_url": None, "avatar_hud": "reticle"}
    return out


def for_dive(dive, known: Optional[dict[int, dict]]) -> list[dict]:
    """The people shown on one dive (the representative diver for now)."""
    person = (known or {}).get(dive.diver_id) if dive.diver_id else None
    return [person] if person else []
