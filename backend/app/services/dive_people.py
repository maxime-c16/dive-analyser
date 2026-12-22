"""Who is in a dive, as the player shows it: name, picture, profile.

A synchro dive names both partners, its representative diver first. A
partner nobody identified yet (no reviewed pair, or one side unknown) is a
placeholder without name or profile: the player says "and a partner".

One query set per page of dives, never one per dive. A diver claimed by an
active account shows that account's name and picture and links to its
profile; an unclaimed diver shows its own name, no picture and no profile.
"""
from typing import Iterable, Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.dive_sync_pair import DiveSyncPair
from app.models.diver import Diver
from app.models.user_auth import AppUser, UserDiverAccess
from app.services.member_avatar import avatar_identity


def people(db: Session, diver_ids: Iterable[Optional[int]]) -> dict[int, dict]:
    """``{diver_id: {diver_id, display_name, diver_name, user_id, avatar_url, avatar_hud}}``.

    ``diver_name`` is the diver's record, for a search by real name when the
    account goes by a nickname.
    """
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
                             "diver_name": names[diver_id],
                             "user_id": user.id, **avatar_identity(user)}
        else:
            out[diver_id] = {"diver_id": diver_id, "display_name": names[diver_id], "diver_name": names[diver_id],
                             "user_id": None, "avatar_url": None, "avatar_hud": "reticle"}
    return out


PARTNER_UNKNOWN = {"diver_id": None, "display_name": None, "diver_name": None, "user_id": None, "avatar_url": None,
                   "avatar_hud": "reticle"}


def cast(db: Session, dives: Iterable) -> dict[int, list[dict]]:
    """``{dive_id: [person, ...]}`` for a page of dives, in two query sets."""
    dives = list(dives)
    synchro = [dive.id for dive in dives if dive.is_sync]
    pairs = {row.dive_id: (row.first_diver_id, row.second_diver_id) for row in db.execute(
        select(DiveSyncPair.dive_id, DiveSyncPair.first_diver_id, DiveSyncPair.second_diver_id).where(
            DiveSyncPair.dive_id.in_(synchro), DiveSyncPair.source == "reviewed",
            DiveSyncPair.conflict.is_(False)))} if synchro else {}
    known = people(db, [dive.diver_id for dive in dives] + [i for pair in pairs.values() for i in pair])
    out = {}
    for dive in dives:
        if not dive.is_sync:
            out[dive.id] = [known[dive.diver_id]] if dive.diver_id in known else []
            continue
        pair = [i for i in pairs.get(dive.id, (dive.diver_id, None))]
        if dive.diver_id in pair:  # the representative first
            pair.remove(dive.diver_id)
            pair.insert(0, dive.diver_id)
        out[dive.id] = [known[i] if i in known else dict(PARTNER_UNKNOWN) for i in pair[:2]]
    return out
