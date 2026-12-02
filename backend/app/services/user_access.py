"""Shared public/private authorization for all video playback paths.

Public is signed-in only; private requires an explicit diver OWNER binding.
Unlinked media always denies. App administration does not imply ownership.
"""

from dataclasses import dataclass
from typing import Optional

from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session

from app.models.dive import Dive
from app.models.media import MediaCacheEntry
from app.models.media_backbone import MediaRevision
from app.models.photos_asset import PhotosAsset
from app.models.user_auth import ROLE_FRIEND, AppUser, UserDiverAccess

ACCESS_KIND_OWNER = "OWNER"

# Denial reasons (privacy-safe, used in the grant ledger only).
DENY_UNKNOWN_REVISION = "unknown_revision"
DENY_NO_DIVER_CHAIN = "no_diver_chain"
DENY_NO_OWNER_ACCESS = "no_owner_access"


@dataclass(frozen=True)
class MediaAccessDecision:
    allowed: bool
    reason: str
    diver_id: Optional[int] = None


def resolve_media_diver_owner(
    db: Session, media_revision: MediaRevision
) -> Optional[int]:
    """Authoritative chain: media revision → dive → diver id.

    dives.video_uuid is UNIQUE, so the chain yields exactly one dive and
    therefore exactly one diver, or nothing. Returns None (fail closed)
    when the revision is None, no dive row exists, or the dive has no
    diver bound.
    """
    if media_revision is None:
        return None
    dive = (
        db.query(Dive).filter(Dive.video_uuid == media_revision.video_uuid).one_or_none()
    )
    if dive is None:
        return None
    if dive.diver_id is None:
        return None
    return dive.diver_id


def user_has_diver_access(
    db: Session, user_id: int, diver_id: int, access_kind: str = ACCESS_KIND_OWNER
) -> bool:
    """Explicit binding check only. Nothing implicit."""
    row = (
        db.query(UserDiverAccess)
        .filter_by(
            user_id=user_id,
            diver_id=diver_id,
            access_kind=access_kind,
        )
        .one_or_none()
    )
    return row is not None


def is_friend_user(user: Optional[AppUser]) -> bool:
    """Compatibility helper for the legacy role label; not an access policy."""
    return (
        user is not None
        and bool(user.is_active)
        and getattr(user, "role", None) == ROLE_FRIEND
    )


def library_sharing_clause():
    """Anyone bound as an owner can keep a jointly owned library private."""
    opted_out = exists(
        select(1).select_from(UserDiverAccess)
        .join(AppUser, AppUser.id == UserDiverAccess.user_id)
        .where(
            UserDiverAccess.diver_id == Dive.diver_id,
            UserDiverAccess.access_kind == ACCESS_KIND_OWNER,
            AppUser.library_sharing_enabled.is_(False),
        )
        .correlate_except(UserDiverAccess, AppUser)
    )
    return ~opted_out


def club_visible_clause():
    return (
        (Dive.visibility == "public")
        & Dive.diver_id.is_not(None)
        & or_(Dive.batch_id.is_(None), Dive.accepted_at.is_not(None))
        & library_sharing_clause()
    )


def _dive_is_club_candidate(dive: Dive) -> bool:
    """In-memory pre-check: only public, attributed, accepted dives can be club-visible."""
    return (
        dive is not None
        and dive.visibility == "public"
        and dive.diver_id is not None
        and (dive.batch_id is None or dive.accepted_at is not None)
    )


def opted_out_diver_ids(db: Session, diver_ids) -> set[int]:
    """Divers with at least one OWNER whose library sharing is off. Fixed-size batches."""
    ids = list(dict.fromkeys(d for d in diver_ids if d is not None))
    if not ids:
        return set()
    out: set[int] = set()
    for i in range(0, len(ids), 50):
        chunk = ids[i : i + 50]
        rows = (
            db.execute(
                select(UserDiverAccess.diver_id)
                .join(AppUser, AppUser.id == UserDiverAccess.user_id)
                .where(
                    UserDiverAccess.diver_id.in_(chunk),
                    UserDiverAccess.access_kind == ACCESS_KIND_OWNER,
                    AppUser.library_sharing_enabled.is_(False),
                )
                .distinct()
            )
            .scalars()
            .all()
        )
        out.update(rows)
    return out


def is_club_visible(db: Session, dive: Dive) -> bool:
    if not _dive_is_club_candidate(dive):
        return False
    opted_out = db.scalar(
        select(1)
        .select_from(UserDiverAccess)
        .join(AppUser, AppUser.id == UserDiverAccess.user_id)
        .where(
            UserDiverAccess.diver_id == dive.diver_id,
            UserDiverAccess.access_kind == ACCESS_KIND_OWNER,
            AppUser.library_sharing_enabled.is_(False),
        )
    )
    return opted_out is None


def batch_dive_decisions(db: Session, user: AppUser, dives_by_uuid: dict[str, Dive]) -> dict[str, MediaAccessDecision]:
    """Authorize many dives in fixed-size batches, then decide in memory.

    Bulk-loads the OWNER bindings for this user and the library opt-outs for
    the batch, then applies the same contract as _dive_access in memory.
    Used by list endpoints so no statement grows with the set size.
    """
    decisions: dict[str, MediaAccessDecision] = {}
    if user is None or not user.is_active:
        for uuid in dives_by_uuid:
            decisions[uuid] = MediaAccessDecision(False, DENY_NO_OWNER_ACCESS)
        return decisions
    dives = list(dives_by_uuid.values())
    diver_ids = list(dict.fromkeys(d.diver_id for d in dives if d is not None and d.diver_id is not None))
    owned: set[int] = set()
    for i in range(0, len(diver_ids), 50):
        chunk = diver_ids[i : i + 50]
        if not chunk:
            continue
        owned.update(
            db.execute(
                select(UserDiverAccess.diver_id).where(
                    UserDiverAccess.user_id == user.id,
                    UserDiverAccess.access_kind == ACCESS_KIND_OWNER,
                    UserDiverAccess.diver_id.in_(chunk),
                )
            )
            .scalars()
            .all()
        )
    opted_out = opted_out_diver_ids(db, diver_ids)
    for uuid, dive in dives_by_uuid.items():
        if dive is None:
            decisions[uuid] = MediaAccessDecision(False, DENY_NO_DIVER_CHAIN)
            continue
        if dive.diver_id is None:
            decisions[uuid] = MediaAccessDecision(
                bool(user.is_admin), "allowed" if user.is_admin else DENY_NO_DIVER_CHAIN, dive.diver_id
            )
            continue
        allowed = dive.diver_id in owned or (
            _dive_is_club_candidate(dive) and dive.diver_id not in opted_out
        )
        if not allowed:
            allowed = (
                dive.accepted_at is None
                and dive.batch_id is not None
                and dive.deposited_by_user_id is not None
                and dive.deposited_by_user_id == user.id
            )
        decisions[uuid] = MediaAccessDecision(allowed, "allowed" if allowed else DENY_NO_OWNER_ACCESS, dive.diver_id)
    return decisions


def _dive_access(db: Session, user: AppUser, dive: Optional[Dive]) -> MediaAccessDecision:
    if user is None or not user.is_active:
        return MediaAccessDecision(False, DENY_NO_OWNER_ACCESS)
    if dive is None:
        return MediaAccessDecision(False, DENY_NO_DIVER_CHAIN)
    if dive.diver_id is None:
        return MediaAccessDecision(bool(user.is_admin), "allowed" if user.is_admin else DENY_NO_DIVER_CHAIN)
    allowed = user_has_diver_access(db, user.id, dive.diver_id) or is_club_visible(db, dive)
    if not allowed:
        # The depositor may watch their own deposits while they are still
        # pending (same rule as dive_access.is_pending, inlined here:
        # user_access is imported by dive_access, so no import cycle).
        # Acceptance ends this grant like every other depositor right.
        allowed = (
            dive.accepted_at is None
            and dive.batch_id is not None
            and dive.deposited_by_user_id is not None
            and dive.deposited_by_user_id == user.id
        )
    return MediaAccessDecision(allowed, "allowed" if allowed else DENY_NO_OWNER_ACCESS, dive.diver_id)


def can_user_access_media(db: Session, user: AppUser, media_revision: Optional[MediaRevision]) -> MediaAccessDecision:
    if media_revision is None:
        return MediaAccessDecision(False, DENY_UNKNOWN_REVISION)
    return can_user_access_video(db, user, media_revision.video_uuid)


def resolve_video_diver_owner(db: Session, video_uuid: str) -> Optional[int]:
    dive = db.query(Dive).filter(Dive.video_uuid == video_uuid).one_or_none()
    return dive.diver_id if dive else None


def can_user_access_video(db: Session, user: AppUser, video_uuid: str) -> MediaAccessDecision:
    dive = db.query(Dive).filter(Dive.video_uuid == video_uuid).one_or_none()
    return _dive_access(db, user, dive)


def resolve_cache_entry_diver_owner(db: Session, entry: Optional[MediaCacheEntry]) -> Optional[int]:
    asset = db.get(PhotosAsset, entry.photos_asset_id) if entry and entry.photos_asset_id else None
    return resolve_video_diver_owner(db, asset.video_uuid) if asset else None


def can_user_access_cache_entry(db: Session, user: AppUser, entry: Optional[MediaCacheEntry]) -> MediaAccessDecision:
    if entry is None:
        return MediaAccessDecision(False, DENY_UNKNOWN_REVISION)
    asset = db.query(PhotosAsset).filter(PhotosAsset.id == entry.photos_asset_id).one_or_none()
    if asset is None:
        return MediaAccessDecision(False, DENY_NO_DIVER_CHAIN)
    return can_user_access_video(db, user, asset.video_uuid)
