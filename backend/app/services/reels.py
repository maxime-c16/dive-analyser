"""Member-only reel selection, private feedback and retry-stable visit pages."""
import logging
from datetime import datetime, timedelta
from enum import IntFlag, auto
from secrets import token_hex

from fastapi import HTTPException
from sqlalchemy import and_, delete, exists, func, or_, select, text, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, aliased

from app.config import get_settings
from app.models.dive import Dive
from app.models.dive_sync_pair import DiveSyncPair
from app.models.media import MediaCacheEntry
from app.models.media_backbone import MediaRevision
from app.models.photos_asset import PhotosAsset
from app.models.reels import (RESTORED_BIT, VIEW_BIT, ReelHide, ReelImpression, ReelPreference, ReelVisit, ReelWatch,
                              ReelWatchBackfill)
from app.models.user_auth import UserDiverAccess
from app.services.matchmaking import verified_original_clause
from app.services.media_backbone import derived_semantics_exclusion_clause
from app.services.dive_access import unscoped_reads
from app.services.user_access import club_visible_clause

logger = logging.getLogger(__name__)

VISIT_TTL = timedelta(hours=2)
HISTORY_TTL = timedelta(days=30)


class Signal(IntFlag):
    # Stored bits. Append only.
    view = auto()
    skip = auto()
    replay = auto()
    complete = auto()
    social = auto()
    more = auto()
    hide = auto()
    undo_hide = auto()  # command only, never persisted
    restored = auto()  # set by Undo on the viewer's earlier exposures of that video


def reward(bits: int) -> float:
    # One reward per exposure. An explicit choice wins over incidental playback.
    if bits & Signal.hide:
        return -1.0
    if bits & Signal.more:
        return 1.0
    if bits & Signal.social:
        return .85
    if bits & Signal.replay:
        return .65
    if bits & Signal.complete:
        return .15
    return -.25 if bits & Signal.skip else 0.


def _playable():
    # Match the library's ready local renditions and verified original fallback.
    # A poster, an unresolved ledger row or a bare UUID is insufficient.
    local = exists(select(1).select_from(PhotosAsset).join(
        MediaCacheEntry, MediaCacheEntry.photos_asset_id == PhotosAsset.id
    ).where(
        PhotosAsset.video_uuid == Dive.video_uuid,
        MediaCacheEntry.status == "ready",
        MediaCacheEntry.rendition.in_(("proxy_720p", "proxy_360p", "original")),
    ).correlate(Dive))
    if not get_settings().b2_playback_canary_enabled:
        return local
    remote = exists(select(1).select_from(MediaRevision).join(
        PhotosAsset, PhotosAsset.video_uuid == MediaRevision.video_uuid
    ).where(
        MediaRevision.video_uuid == Dive.video_uuid,
        MediaRevision.rendition_semantics != "browser_original",
        derived_semantics_exclusion_clause(MediaRevision.rendition_semantics),
        verified_original_clause(),
    ).correlate(Dive))
    return or_(local, remote)


def eligible(db: Session, user_id: int):
    opted_out = select(UserDiverAccess.diver_id).join(
        ReelPreference, ReelPreference.user_id == UserDiverAccess.user_id
    ).where(UserDiverAccess.access_kind == "OWNER", ReelPreference.recommend_my_dives.is_(False))
    partner_opted_out = exists(select(1).where(
        DiveSyncPair.dive_id == Dive.id,
        or_(DiveSyncPair.first_diver_id.in_(opted_out), DiveSyncPair.second_diver_id.in_(opted_out)),
    ).correlate(Dive))
    hidden = select(ReelHide.dive_id).where(ReelHide.user_id == user_id)
    return db.query(Dive).filter(
        *listed(), Dive.diver_id.not_in(opted_out), ~partner_opted_out, Dive.id.not_in(hidden), _playable(),
    )


def listed():
    # Viewer-independent conditions. They must match the predicate of the
    # partial indexes in add_reels_listing_indexes.sql.
    return (club_visible_clause(), Dive.is_lineup.is_(False), Dive.video_uuid.is_not(None), Dive.video_uuid != "")


def _history(db, visit, now):
    from app.services.reels_ranking import Feedback
    activity = func.coalesce(ReelImpression.reward_at, ReelImpression.first_view)
    rows = db.query(ReelImpression).join(ReelVisit).join(Dive, Dive.id == ReelImpression.dive_id).filter(
        ReelVisit.user_id == visit.user_id, ReelVisit.created_at > now - HISTORY_TTL,
        ReelImpression.first_view.is_not(None), club_visible_clause(),
    ).order_by(activity.desc(), ReelImpression.id).limit(300)
    return [Feedback(dive_id=row.dive_id, at=row.reward_at or row.first_view, features=row.features,
                     reward=reward(row.signals), same_session=row.visit_id == visit.id) for row in rows]


def _unseen(visit, now, watched_history=True):
    """Dives this page may still serve: not reserved earlier in this visit, and
    not watched in the viewer's last 30 days, directly or through another
    attempt of the same Photos asset. Until the playback copy finishes
    (watched_history false), only this visit's reservations apply.

    Each test is a correlated scalar subquery that Postgres runs per candidate
    as a primary-key lookup: the visit's (visit_id, dive_id) slot, or the
    viewer's (user_id, dive_id) row in reel_watches plus its visit. Siblings
    come from the photos asset index. The cost per candidate stays the same
    however many visits the viewer opened or other members watched the dive.
    The listing walk keeps excluding only this visit's rows: a watched row is
    rejected like any ineligible one, within the walk's scan budget."""
    def reserved(dive_id):
        return select(1).select_from(ReelImpression).where(
            ReelImpression.visit_id == visit.id, ReelImpression.dive_id == dive_id)

    def watched(dive_id):
        return select(1).select_from(ReelWatch).join(ReelVisit, ReelVisit.id == ReelWatch.visit_id).where(
            ReelWatch.user_id == visit.user_id, ReelWatch.dive_id == dive_id,
            ReelVisit.created_at > now - HISTORY_TTL)

    sibling = aliased(Dive)
    # A NULL asset matches no sibling.
    same_asset = [sibling.photos_asset_id == Dive.photos_asset_id, sibling.id != Dive.id]
    probes = [reserved(Dive.id), reserved(sibling.id).where(*same_asset)]
    if watched_history:
        probes += [watched(Dive.id), watched(sibling.id).where(*same_asset)]
    return and_(*(probe.limit(1).correlate(Dive).scalar_subquery().is_(None) for probe in probes))


def _insert(db):
    if db.get_bind().dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        from sqlalchemy.dialects.postgresql import insert
    return insert


# Keep the row already recorded when its visit is at least as new, by
# (created_at, id). A missing visit (purged meanwhile) is older than any.
_KEEP_NEWER = text(
    "NOT EXISTS (SELECT 1 FROM reel_visits o JOIN reel_visits n ON n.id = excluded.visit_id "
    "WHERE o.id = reel_watches.visit_id AND (o.created_at, o.id) >= (n.created_at, n.id))")


def _upsert_watches(db, plays):
    """Point each (viewer, dive) at its newest visit among `plays`, given as
    (user_id, dive_id, visit created_at, visit_id), and the row already
    recorded. Event order, batches and the copy never move it to an older
    visit, whose purge would otherwise end the exclusion early."""
    latest = {}
    for user_id, dive_id, created_at, visit_id in plays:
        key = (user_id, dive_id)
        if key not in latest or (created_at, visit_id) > latest[key]:
            latest[key] = (created_at, visit_id)
    if latest:
        statement = _insert(db)(ReelWatch).values([
            {"user_id": user_id, "dive_id": dive_id, "visit_id": latest[user_id, dive_id][1]}
            for user_id, dive_id in sorted(latest)])
        db.execute(statement.on_conflict_do_update(
            index_elements=[ReelWatch.user_id, ReelWatch.dive_id], set_={"visit_id": statement.excluded.visit_id},
            where=_KEEP_NEWER))


def _watch(db, user_id, rows):
    """Record first playback. A view after Undo on an exposure Undo restored
    stays restored; any other exposure starts a new 30-day exclusion, from the
    newest visit that played the dive."""
    if rows:
        created = dict(db.query(ReelVisit.id, ReelVisit.created_at).filter(
            ReelVisit.id.in_({row.visit_id for row in rows})).all())
        _upsert_watches(db, [(user_id, row.dive_id, created[row.visit_id], row.visit_id) for row in rows])


def _restore(db, user_id, dive_id, now):
    """Undo applies to the viewer and video: playback in any of the viewer's
    earlier visits no longer keeps the restored clip out of later visits."""
    asset = select(Dive.photos_asset_id).where(Dive.id == dive_id).scalar_subquery()
    videos = select(Dive.id).where(or_(Dive.id == dive_id, and_(asset.isnot(None), Dive.photos_asset_id == asset)))
    db.execute(delete(ReelWatch).where(ReelWatch.user_id == user_id, ReelWatch.dive_id.in_(videos)))
    visits = select(ReelVisit.id).where(ReelVisit.user_id == user_id, ReelVisit.created_at > now - HISTORY_TTL)
    db.execute(update(ReelImpression).where(
        ReelImpression.visit_id.in_(visits), ReelImpression.dive_id.in_(videos),
    ).values(signals=ReelImpression.signals.bitwise_or(int(Signal.restored))).execution_options(
        synchronize_session="fetch"))


BACKFILL_VISITS = 100
BACKFILL_IMPRESSIONS = 1000


def copy_watches(db, now, visits=BACKFILL_VISITS, impressions=BACKFILL_IMPRESSIONS):
    """Copy the next part of the last 30 days of playback into reel_watches,
    oldest visit first, in a short transaction of its own on `db`, then save
    where to resume. The caller ends its own transaction first, so the copy
    reuses the request's session and never holds a second connection.

    A batch reads at most `visits` visits, empty or not, and `impressions` +
    `visits` impressions, by index: a visit larger than the budget is
    continued by the next batch after its last copied dive.

    Live playback, Undo and reset write a viewer's rows under that viewer's
    lock. The batch only try-locks its viewers and skips the turn if one is
    busy, so it never waits on a request or reverts an Undo that committed
    first. Another worker's batch is skipped the same way."""
    if db.get_bind().dialect.name != "postgresql":
        return
    try:
        with db.begin():
            if not _watch_history_ready(db):
                _copy_batch(db, now, visits, impressions)
    except SQLAlchemyError:
        # A deadlock with a concurrent expiry purge, for instance: the next
        # new visit resumes from the saved position.
        logger.warning("Watched-clip copy batch failed; will resume", exc_info=True)


def _copy_batch(db, now, visits, impressions):
    if not db.execute(select(func.pg_try_advisory_xact_lock(0x52574246))).scalar():
        return
    state = db.query(ReelWatchBackfill).filter_by(id=1).with_for_update().one_or_none()
    if state is None or state.done:
        return
    query = db.query(ReelVisit.id, ReelVisit.user_id, ReelVisit.created_at).filter(
        ReelVisit.created_at > now - HISTORY_TTL)
    if state.after_at is not None:
        # The visit at the cursor comes again while it has dives left to copy.
        same = ReelVisit.id > state.after_id if state.after_dive is None else ReelVisit.id >= state.after_id
        query = query.filter(ReelVisit.created_at >= state.after_at,
                             or_(ReelVisit.created_at > state.after_at, same))
    batch = query.order_by(ReelVisit.created_at, ReelVisit.id).limit(visits).all()
    for user_id in sorted({row.user_id for row in batch}):
        if not db.execute(select(func.pg_try_advisory_xact_lock(0x5245454C, user_id))).scalar():
            return
    plays, budget, finished = [], impressions, len(batch) < visits
    resume_id, resume_dive = state.after_id, state.after_dive
    for visit in batch:
        if budget <= 0:
            finished = False
            break
        read = select(ReelImpression.dive_id, ReelImpression.signals).where(ReelImpression.visit_id == visit.id)
        if visit.id == resume_id and resume_dive is not None:
            read = read.where(ReelImpression.dive_id > resume_dive)
        # (visit_id, dive_id) index range; signals are filtered here so the
        # limit bounds the rows read, not the rows kept.
        rows = db.execute(read.order_by(ReelImpression.dive_id).limit(budget + 1)).all()
        more = len(rows) > budget
        rows = rows[:budget]
        budget -= len(rows)
        plays += [(visit.user_id, row.dive_id, visit.created_at, visit.id) for row in rows
                  if row.signals & VIEW_BIT and not row.signals & RESTORED_BIT]
        state.after_at, state.after_id = visit.created_at, visit.id
        state.after_dive = rows[-1].dive_id if more else None
        if more:
            finished = False
            break
    _upsert_watches(db, plays)
    # Visits opened after the copy started record their playback live.
    state.done = finished


def _watch_history_ready(db):
    done = db.execute(select(ReelWatchBackfill.done).where(ReelWatchBackfill.id == 1)).scalar()
    return done is None or done


def _remove_visits(db, ids):
    # Explicit child delete also supports SQLite configurations without FK cascades.
    if ids:
        db.execute(delete(ReelWatch).where(ReelWatch.visit_id.in_(ids)))
        db.execute(delete(ReelImpression).where(ReelImpression.visit_id.in_(ids)))
        db.execute(delete(ReelVisit).where(ReelVisit.id.in_(ids)))


def _lock_viewer(db, user_id):
    # A reset also has to exclude a concurrent *new* visit, for which there
    # isn't a visit row to lock yet. Avoid locking the member's profile.
    if db.get_bind().dialect.name == "postgresql":
        db.execute(select(func.pg_advisory_xact_lock(0x5245454C, user_id)))


def reset(db, user_id):
    _lock_viewer(db, user_id)
    visits = db.query(ReelVisit.id).filter_by(user_id=user_id).with_for_update().all()
    _remove_visits(db, [row.id for row in visits])
    db.execute(delete(ReelWatch).where(ReelWatch.user_id == user_id))
    db.execute(delete(ReelHide).where(ReelHide.user_id == user_id))


def _open_visit(db, user_id, cursor, now):
    if cursor:
        token, number = cursor.split(".")
        page = int(number)
        visit = db.query(ReelVisit).filter(
            ReelVisit.id == token, ReelVisit.user_id == user_id, ReelVisit.created_at > now - VISIT_TTL
        ).with_for_update().one_or_none()
        if visit is None or page > visit.pages or (page == visit.pages and visit.exhausted):
            raise HTTPException(410, "Feed expired")
        return visit, page
    expired = db.query(ReelVisit.id).filter(ReelVisit.created_at <= now - HISTORY_TTL).order_by(
        ReelVisit.created_at, ReelVisit.id
    ).limit(50).with_for_update(skip_locked=True).all()
    _remove_visits(db, [row.id for row in expired])
    visit = ReelVisit(id=token_hex(16), user_id=user_id, created_at=now, pages=0)
    db.add(visit)
    db.flush()
    return visit, 0


def page(db, user, cursor, limit, now: datetime):
    from app.services import reels_ranking
    _lock_viewer(db, user.id)
    visit, number = _open_visit(db, user.id, cursor, now)
    fresh = number == visit.pages
    # What the ranker knows about the viewer (affinity, shared sessions,
    # feedback) is read under the member scope, so a private dive never
    # steers the order.
    context = reels_ranking.load_context(db, user, now) if fresh else None
    history = _history(db, visit, now) if fresh else []
    # The candidates are all listed(): public, attributed dives every member
    # may read. On them the member criteria only add nested scope subqueries
    # to each probe, never remove a clip: 7–16 s a page on prod with them,
    # 0.7 s without (2026-12-18).
    with unscoped_reads(db):
        return _page(db, user, visit, number, limit, now, context, history)


def _page(db, user, visit, number, limit, now: datetime, context, history):
    from app.services.reels_ranking import WINDOW, Walk, rank
    candidates = eligible(db, user.id)
    if number == visit.pages:
        served = select(ReelImpression.dive_id).where(ReelImpression.visit_id == visit.id)
        # Reserve preloads only within this visit. Across visits, exclude
        # actual playback, except when an explicit Undo restored the clip.
        unseen = candidates.filter(_unseen(visit, now, _watch_history_ready(db)))
        tail = []
        if number:
            tail = candidates.join(ReelImpression, ReelImpression.dive_id == Dive.id).filter(
                ReelImpression.visit_id == visit.id, ReelImpression.page < number,
            ).order_by(ReelImpression.page.desc(), ReelImpression.position.desc()).limit(WINDOW).all()
        walk = Walk(after=(visit.walk_at, visit.walk_id) if visit.walk_at else None, listed=listed(), served=served)
        picks = rank(db=db, user=user, query=unseen, history=history, now=now, limit=limit + 1,
                     seed=visit.id, delivered_tail=tail, walk=walk, context=context)
        for position, pick in enumerate(picks[:limit]):
            db.add(ReelImpression(id=token_hex(16), visit_id=visit.id, page=number, position=position,
                                  dive_id=pick.dive.id, features=pick.features))
        # The recent walk bounds each page's reads. A visit ends only once it
        # has read the whole listing; until then a page may come back short.
        listing_read = walk.advance({pick.dive.id for pick in picks[:limit]})
        visit.walk_at, visit.walk_id = walk.after or (None, None)
        visit.pages += 1
        visit.exhausted = len(picks) <= limit and listing_read
        db.flush()
    # Cursor retries reproduce the same ordered IDs, subject to current grants.
    rows = candidates.add_columns(ReelImpression.id).join(
        ReelImpression, ReelImpression.dive_id == Dive.id
    ).filter(ReelImpression.visit_id == visit.id, ReelImpression.page == number).order_by(
        ReelImpression.position
    ).populate_existing().all()
    more = number + 1 < visit.pages or not visit.exhausted
    return rows, f"{visit.id}.{number + 1}" if more else None


def record(db, user_id, events, now):
    _lock_viewer(db, user_id)
    grouped = {}
    hides_by_id = {}
    for event in events:
        grouped[event.impression_id] = grouped.get(event.impression_id, 0) | Signal[event.kind]
        if event.kind == "hide":
            hides_by_id[event.impression_id] = event.hide_version
    rows = db.query(ReelImpression).join(ReelVisit).filter(
        ReelVisit.user_id == user_id, ReelVisit.created_at > now - VISIT_TTL,
        ReelImpression.id.in_(grouped),
    ).order_by(ReelImpression.id).with_for_update(of=ReelImpression).all()
    # A single batch may straddle visit expiry or a deleted dive. Apply only
    # live impressions belonging to this viewer. Reject an entirely stale batch.
    if not rows:
        raise HTTPException(410, "Feed expired")
    # Lock rows by ID above to avoid deadlocks, but retain the client's
    # playback order within a batch when assigning exposure timestamps.
    first_seen = {}
    for event in events:
        if event.kind in ("view", "more", "hide"):
            first_seen.setdefault(event.impression_id, len(first_seen))
    if any(bits & Signal.undo_hide for bits in grouped.values()):
        if len(events) != 1:
            raise HTTPException(422, "Undo one hide at a time")
        row = rows[0]
        # Undo targets the effective exclusion for this viewer, even if a
        # different tab hid the same dive first. Clear all matching hide
        # signals so an old Undo cannot lift a new hide from another visit.
        key = (user_id, row.dive_id)
        if events[0].hide_version != row.hide_version:
            raise HTTPException(409, "Hide has changed")
        if row.signals & Signal.hide:
            active = db.query(ReelImpression).join(ReelVisit).filter(
                ReelVisit.user_id == user_id, ReelVisit.created_at > now - VISIT_TTL,
                ReelImpression.dive_id == row.dive_id,
                ReelImpression.signals.bitwise_and(int(Signal.hide)) != 0,
            ).all()
            for impression in active:
                impression.signals &= ~int(Signal.hide)
                impression.reward_at = now
                if not impression.signals & (Signal.view | Signal.more):
                    impression.first_view = None
            db.execute(delete(ReelHide).where(
                ReelHide.user_id == user_id, ReelHide.dive_id == row.dive_id,
            ))
            _restore(db, user_id, row.dive_id, now)
        elif db.get(ReelHide, key):
            raise HTTPException(409, "Dive has a newer hide")
        return
    hides = {}
    watches = []
    for row in rows:
        bits = grouped[row.id]
        if bits & Signal.hide:
            version = hides_by_id[row.id]
            # Each choice is retried at the same version. Keep the high-water
            # mark after Undo to prevent a delayed Hide from reapplying it.
            if version <= row.hide_version:
                if len(events) == 1 and (version != row.hide_version or not row.signals & Signal.hide):
                    raise HTTPException(409, "Hide has changed")
                bits &= ~Signal.hide
            else:
                row.hide_version = version
        old_reward = reward(row.signals)
        if bits & Signal.view and not row.signals & (Signal.view | Signal.restored):
            watches.append(row)
        row.signals |= int(bits)
        # Late arrival of 'view' is fine. Passive signals alone never count.
        if row.first_view is None and bits & (Signal.view | Signal.more | Signal.hide):
            row.first_view = now - timedelta(microseconds=len(first_seen) - 1 - first_seen[row.id])
        if row.first_view is not None and reward(row.signals) != old_reward:
            row.reward_at = now - timedelta(microseconds=len(first_seen) - 1 - first_seen[row.id]) if row.id in first_seen else now
        if bits & Signal.hide:
            hides[row.dive_id] = row.id
    _watch(db, user_id, watches)
    if hides:
        db.execute(_insert(db)(ReelHide).values([
            {"user_id": user_id, "dive_id": dive_id, "impression_id": hides[dive_id]} for dive_id in sorted(hides)
        ]).on_conflict_do_nothing())
