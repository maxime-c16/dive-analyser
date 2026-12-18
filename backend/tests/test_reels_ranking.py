"""For You ranking on SQLite: one adaptive feed, bounded, private and resilient."""
from datetime import date, datetime, timedelta
from itertools import count

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.database import Base
from app.models.calendar import (
    Calendar, CalendarEvent, CalendarLaunchControl, Club, ClubMembership, EventOccurrence, OccurrenceInterest,
)
from app.models.dive import Dive
from app.models.dive_series import DiveSeries
from app.models.dive_social import DiveComment, DiveLike, DiveReaction, SessionVote
from app.models.diver import Diver
from app.models.session import Session as TrainingSession
from app.models.user_auth import AppUser, UserDiverAccess
from app.services import reels_ranking
from app.services.reels_ranking import COMPETITION, DISCOVERY, ENTERTAINMENT, SIGNALS, TRAINING, Feedback, rank

NOW = datetime(2026, 12, 16, 12, 0)
CODES = ["101B", "103C", "201A", "203B", "301C", "303B", "401B", "403C", "5132D", "5233D"]


class World:
    def __init__(self, db, calendar=True):
        self.db, self.calendar = db, calendar
        self.users, self.divers = {}, {}
        self._sessions = {}
        self._n = count(1)

    def member(self, name, diver=True):
        user = AppUser(email=f"{name}@example.test", display_name=name, role="friend")
        self.db.add(user)
        self.db.flush()
        self.users[name] = user
        if diver:
            d = Diver(display_name=name, canonical_name=name)
            self.db.add(d)
            self.db.flush()
            self.db.add(UserDiverAccess(user_id=user.id, diver_id=d.id, access_kind="OWNER"))
            self.divers[name] = d.id
        return user

    def session(self, day: date):
        if day not in self._sessions:
            s = TrainingSession(date=day)
            self.db.add(s)
            self.db.flush()
            self._sessions[day] = s.id
        return self._sessions[day]

    def dive(self, who, code="101B", height="3m", at=None, visibility="public", performance="G", **extra):
        at = at or NOW - timedelta(days=3)
        n = next(self._n)
        d = Dive(session_id=self.session(at.date()), diver_id=self.divers[who], dive_code=code, height=height,
                 performance=performance, performance_numeric="FBMGP".index(performance), dive_datetime=at,
                 visibility=visibility, video_uuid=f"video-{n}", notes="private coach note",
                 raw_caption="private caption", **extra)
        self.db.add(d)
        self.db.flush()
        return d

    def query(self):
        return self.db.query(Dive).filter(Dive.visibility == "public")

    def rank(self, viewer="viewer", history=(), limit=21, seed="visit", now=NOW, query=None):
        return rank(self.db, self.users[viewer], query if query is not None else self.query(), list(history),
                    now, limit, seed)


def _engine(calendar=True):
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    tables = [t for t in Base.metadata.sorted_tables if calendar or not t.info.get("sql_migration_only")]
    Base.metadata.create_all(engine, tables=tables)
    return engine


@pytest.fixture
def world():
    engine = _engine()
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    w = World(db)
    db.add(CalendarLaunchControl(id=1, enabled=True, accepted_checks={}))
    db.flush()
    yield w
    db.close()
    engine.dispose()


def club_of(w, *names):
    """A club calendar shared by the named members."""
    club = Club(slug="kcpm", name="KCPM", timezone="Europe/Paris")
    w.db.add(club)
    w.db.flush()
    for name in names:
        w.db.add(ClubMembership(club_id=club.id, user_id=w.users[name].id, role="member", status="active",
                                source="admin_legacy"))
    cal = Calendar(kind="club", club_id=club.id, name="KCPM")
    w.db.add(cal)
    w.db.flush()
    return cal


def event(w, cal, start, hours=8, event_type="competition", status="published", key="1"):
    ev = CalendarEvent(calendar_id=cal.id, event_type=event_type, audience="club", status=status,
                       title="Meet", timezone="Europe/Paris",
                       published_at=NOW - timedelta(days=30),
                       cancelled_at=NOW - timedelta(days=1) if status == "cancelled" else None)
    w.db.add(ev)
    w.db.flush()
    occ = EventOccurrence(event_id=ev.id, occurrence_key=key, is_all_day=False, starts_at=start,
                          ends_at=start + timedelta(hours=hours), window_start=start,
                          window_end=start + timedelta(hours=hours), status="scheduled")
    w.db.add(occ)
    w.db.flush()
    return ev, occ


def series(w, owner, event_id, slots, height="3m"):
    s = DiveSeries(owner_user_id=w.users[owner].id, title="Plan", height=height, event_id=event_id,
                   slots=slots, shared_with=[])
    w.db.add(s)
    w.db.flush()
    return s


def pool(w, divers=8, per=6, base_days=4):
    """A club with several divers, each with a spread of codes and days."""
    for i in range(divers):
        name = f"d{i}"
        if name not in w.divers:
            w.member(name)
        for j in range(per):
            w.dive(name, code=CODES[(i + j) % len(CODES)], height=("1m", "3m", "10m")[(i + j) % 3],
                   at=NOW - timedelta(days=base_days + j * 3 + i % 3, hours=i))


def positions(picks, predicate):
    return [i for i, p in enumerate(picks) if predicate(p.dive)]


def mean_position(picks, predicate):
    found = positions(picks, predicate)
    return sum(found) / len(found) if found else len(picks)


# --- Contract and safety -------------------------------------------------------

def test_cold_start_serves_varied_valid_picks_stable_per_visit(world):
    world.member("viewer", diver=False)
    pool(world)
    world.db.commit()
    picks = world.rank(limit=21)
    assert len(picks) == 21
    assert len({p.dive.id for p in picks}) == 21
    assert len({p.dive.video_uuid for p in picks}) == 21
    for p in picks:
        assert len(p.features) == len(SIGNALS)
        assert all(0.0 <= v <= 1.0 for v in p.features)
    first_ten = [p.dive.diver_id for p in picks[:10]]
    assert max(first_ten.count(d) for d in set(first_ten)) <= 3
    assert len(set(first_ten)) >= 5
    assert [p.dive.id for p in world.rank(limit=21)] == [p.dive.id for p in picks]
    other = [p.dive.id for p in world.rank(limit=21, seed="another visit")]
    assert other != [p.dive.id for p in picks]


def test_only_the_callers_query_supplies_candidates(world):
    world.member("viewer")
    pool(world, divers=3, per=3)
    hidden = world.dive("d0", code="105B", at=NOW - timedelta(hours=2), visibility="private")
    excluded = world.dive("d1", code="105B", at=NOW - timedelta(hours=1))
    # The viewer trains 105B: the private clip would otherwise be the best match.
    world.dive("viewer", code="105B", at=NOW - timedelta(days=1), visibility="private")
    world.db.commit()
    query = world.query().filter(Dive.id != excluded.id, Dive.diver_id != world.divers["viewer"])
    ids = {p.dive.id for p in world.rank(query=query)}
    assert hidden.id not in ids and excluded.id not in ids
    assert all(world.db.get(Dive, i).visibility == "public" for i in ids)
    assert world.rank(query=world.query().filter(Dive.id < 0)) == []


def test_limit_is_bounded_and_depleted_supply_ends_gracefully(world):
    world.member("viewer")
    pool(world, divers=2, per=2)
    world.db.commit()
    assert len(world.rank(limit=50)) == 4
    assert world.rank(limit=0) == []
    pool(world, divers=6, per=6)
    world.db.commit()
    assert len(world.rank(limit=500)) == reels_ranking.MAX_LIMIT


def test_one_video_is_served_once_even_when_two_attempts_share_it(world):
    world.member("viewer", diver=False)
    world.member("a")
    first = world.dive("a", at=NOW - timedelta(hours=3))
    second = world.dive("a", code="103C", at=NOW - timedelta(hours=2))
    from app.models.photos_asset import PhotosAsset
    asset = PhotosAsset(video_uuid="shared-source")
    world.db.add(asset)
    world.db.flush()
    first.photos_asset_id = second.photos_asset_id = asset.id
    world.db.commit()
    assert len(world.rank()) == 1


def test_works_without_calendar_series_or_meet_schema():
    engine = _engine(calendar=False)
    db = sessionmaker(bind=engine, expire_on_commit=False)()
    w = World(db, calendar=False)
    w.member("viewer")
    pool(w, divers=4, per=4)
    w.dive("viewer", code="203B", at=NOW - timedelta(hours=20))
    db.commit()
    picks = w.rank()
    assert len(picks) == 17
    assert all(p.features[COMPETITION] == 0 for p in picks)
    # The viewer's training history still matters without the calendar.
    assert any(p.features[TRAINING] > 0.5 for p in picks)
    db.close()
    engine.dispose()


def test_malformed_or_foreign_history_is_ignored(world):
    world.member("viewer")
    pool(world, divers=3, per=3)
    world.db.commit()
    bad = [Feedback(1, NOW, [0.5] * 3, 1.0, False),
           Feedback(2, NOW, [float("nan")] * 5, 1.0, True),
           Feedback(3, NOW - timedelta(days=90), [1.0] * 5, 1.0, False),
           Feedback(999999, NOW - timedelta(minutes=1), [1, 0, 0, 0, 0], 5.0, True)]
    assert len(world.rank(history=bad)) == 9


# --- Social ----------------------------------------------------------------------

def test_social_ties_lift_friends_and_one_clip_counts_once(world):
    world.member("viewer")
    world.member("friend")
    world.member("spammed")
    pool(world, divers=6, per=4)
    for k in range(3):  # interactions across three different sessions
        d = world.dive("friend", code=CODES[k], at=NOW - timedelta(days=20 + k * 2))
        world.db.add(DiveLike(dive_id=d.id, user_id=world.users["viewer"].id, created_at=NOW - timedelta(days=10 + k)))
    target = world.dive("spammed", code="401B", at=NOW - timedelta(days=21))
    world.db.add(DiveLike(dive_id=target.id, user_id=world.users["viewer"].id, created_at=NOW - timedelta(days=9)))
    for kind in ("fire", "clap", "wow", "trou", "splash"):
        world.db.add(DiveReaction(dive_id=target.id, user_id=world.users["viewer"].id, kind=kind,
                                  created_at=NOW - timedelta(days=9)))
    world.db.add(DiveComment(dive_id=target.id, user_id=world.users["viewer"].id, body="secret words",
                             created_at=NOW - timedelta(days=9)))
    for name in ("friend", "spammed"):
        for j in range(3):
            world.dive(name, code=CODES[5 + j], height="1m", at=NOW - timedelta(days=5 + j * 3))
    world.db.commit()
    picks = world.rank(limit=21)
    friend = [p.features[0] for p in picks if p.dive.diver_id == world.divers["friend"]]
    spammed = [p.features[0] for p in picks if p.dive.diver_id == world.divers["spammed"]]
    assert friend and spammed and max(friend) > max(spammed) > 0
    assert positions(picks, lambda d: d.diver_id == world.divers["friend"])[0] <= 2
    stranger = [p.features[0] for p in picks if p.dive.diver_id == world.divers["d0"]]
    assert all(v == 0 for v in stranger)


def test_email_reactions_do_not_create_ties(world):
    world.member("viewer")
    world.member("emailed")
    pool(world, divers=4, per=3)
    d = world.dive("emailed", at=NOW - timedelta(days=4))
    world.db.add(DiveReaction(dive_id=d.id, user_id=world.users["viewer"].id, kind="fire", source="email",
                              created_at=NOW - timedelta(days=2)))
    world.db.commit()
    pick = next(p for p in world.rank() if p.dive.id == d.id)
    assert pick.features[0] == 0


def test_reviewed_synchro_partner_and_shared_practice_are_social(world):
    from app.models.dive_sync_pair import DiveSyncPair
    world.member("viewer")
    world.member("partner")
    world.member("teammate")
    pool(world, divers=5, per=3)
    sync = world.dive("viewer", code="5132D", at=NOW - timedelta(days=12), is_sync=True)
    world.db.add(DiveSyncPair(dive_id=sync.id, first_diver_id=world.divers["viewer"],
                              second_diver_id=world.divers["partner"], source="reviewed", complete=True,
                              conflict=False, caption_sha256="x", latest_caption_sha256="x", evidence={}))
    practice_day = NOW - timedelta(days=2)
    world.dive("viewer", code="101B", at=practice_day)
    mate = world.dive("teammate", code="301C", height="1m", at=practice_day + timedelta(minutes=30))
    partner = world.dive("partner", code="403C", height="10m", at=NOW - timedelta(days=6))
    world.db.commit()
    picks = {p.dive.id: p for p in world.rank()}
    assert picks[partner.id].features[0] > 0.4
    assert picks[mate.id].features[0] > 0.2
    # The viewer's own clips are never "social".
    assert picks[sync.id].features[0] == 0


# --- Training ----------------------------------------------------------------------

def test_after_practice_new_attempts_of_that_session_lead(world):
    world.member("viewer")
    world.member("mate")
    pool(world, divers=8, per=5)
    session_time = NOW - timedelta(hours=3)
    mine = [world.dive("viewer", code=c, at=session_time + timedelta(minutes=i)) for i, c in enumerate(("105B", "205B"))]
    theirs = world.dive("mate", code="303B", height="1m", at=session_time + timedelta(minutes=5))
    old_ref = world.dive("d3", code="105B", at=NOW - timedelta(days=40), performance="P")
    world.db.commit()
    picks = world.rank(limit=10)
    top = [p.dive.id for p in picks[:5]]
    assert theirs.id in top and any(m.id in top for m in mine)
    assert old_ref.id in [p.dive.id for p in picks]  # a comparable older attempt stays eligible
    p = next(p for p in picks if p.dive.id == theirs.id)
    assert p.features[TRAINING] > 0.9


def test_before_practice_prefers_clear_references_of_own_codes(world):
    world.member("viewer")
    cal = club_of(world, "viewer")
    pool(world, divers=8, per=6, base_days=6)
    for k in range(4):
        world.dive("viewer", code="305C", at=NOW - timedelta(days=10 + k * 3))
    clear = world.dive("d1", code="305C", at=NOW - timedelta(days=50), performance="P")
    unclear = world.dive("d2", code="305C", at=NOW - timedelta(days=45), performance="M")
    _ev, occ = event(world, cal, NOW + timedelta(hours=2), hours=2, event_type="training")
    world.db.commit()
    without = world.rank(now=NOW - timedelta(days=3))  # no practice nearby
    with_practice = world.rank()
    pos = lambda picks, dive: next(i for i, p in enumerate(picks) if p.dive.id == dive.id)
    assert pos(with_practice, clear) <= 1
    assert pos(with_practice, clear) < pos(with_practice, unclear)
    assert pos(with_practice, clear) <= pos(without, clear)
    # A declined practice is not a cue.
    world.db.add(OccurrenceInterest(occurrence_id=occ.id, user_id=world.users["viewer"].id, state="declined"))
    world.db.commit()
    assert reels_ranking.load_context(world.db, world.users["viewer"], NOW).practice_before == 0


def test_recent_meet_results_point_to_comparable_practice(world):
    from app.models.meet_results import MeetResult, MeetResultDive, MeetResultEntry, MeetResultEvent
    world.member("viewer", diver=False)
    cal = club_of(world, "viewer")
    pool(world, divers=6, per=4)
    ev, _ = event(world, cal, NOW - timedelta(days=5))
    result = MeetResult(calendar_event_id=ev.id, source_name="sheet.pdf", source_sha256="0" * 64,
                        meet_date=(NOW - timedelta(days=5)).date(), imported_at=NOW - timedelta(days=4))
    world.db.add(result)
    world.db.flush()
    rev = MeetResultEvent(result_id=result.id, position=1, title="Elite 3m", board="3m")
    world.db.add(rev)
    world.db.flush()
    entry = MeetResultEntry(event_id=rev.id, position=1, diver_name="Viewer", club_name="KCPM",
                            user_id=world.users["viewer"].id, link_source="admin")
    world.db.add(entry)
    world.db.flush()
    world.db.add(MeetResultDive(entry_id=entry.id, position=1, dive_code="405B", height=3.0, dd=2.7,
                                judge_half_steps=[12, 12, 12], cumul=18, points=48.6, running_total=48.6))
    match = world.dive("d4", code="405B", height="3m", at=NOW - timedelta(days=30))
    world.db.commit()
    pick = next(p for p in world.rank() if p.dive.id == match.id)
    assert pick.features[TRAINING] > 0.5 and pick.features[COMPETITION] == 0
    world.db.query(ClubMembership).delete()
    world.db.commit()
    revoked = next(p for p in world.rank() if p.dive.id == match.id)
    assert revoked.features[TRAINING] == 0


# --- Meet preparation -------------------------------------------------------------

def _meet_world(world, days_until, **event_kw):
    world.member("viewer")
    world.member("rival")
    cal = club_of(world, "viewer")
    pool(world, divers=8, per=6)
    ev, occ = event(world, cal, NOW + timedelta(days=days_until), **event_kw)
    series(world, "viewer", ev.id, [{"code": "205B", "clip_id": None, "alternatives": [{"code": "203B"}]},
                                    {"code": "", "alternatives": []}])
    targets = [world.dive("rival", code="205B", at=NOW - timedelta(days=d)) for d in (8, 15, 25)]
    world.db.commit()
    return ev, occ, targets


def test_meet_preparation_grows_as_the_meet_approaches(world):
    _ev, _occ, targets = _meet_world(world, 2)
    ids = {t.id for t in targets}
    soon = world.rank(limit=10)
    assert len(positions(soon, lambda d: d.id in ids)) == 3
    assert positions(soon, lambda d: d.id in ids)[0] == 0
    far = world.rank(limit=10, now=NOW - timedelta(days=40))
    assert mean_position(soon, lambda d: d.id in ids) < mean_position(far, lambda d: d.id in ids)
    alt = next(p for p in soon if p.dive.dive_code == "203B" and p.dive.height == "3m") if any(
        p.dive.dive_code == "203B" and p.dive.height == "3m" for p in soon) else None
    exact = next(p for p in soon if p.dive.id in ids)
    if alt is not None:
        assert alt.features[COMPETITION] < exact.features[COMPETITION]


def test_meet_boost_stops_when_the_meet_ends(world):
    _ev, _occ, targets = _meet_world(world, 2)
    after = world.rank(now=NOW + timedelta(days=3))
    assert all(p.features[COMPETITION] == 0 for p in after)


@pytest.mark.parametrize("change", ["cancelled_event", "declined", "invitation_declined", "calendar_off", "other_owner", "invisible"])
def test_meet_signal_ignores_cancelled_declined_inaccessible_or_foreign_plans(world, change):
    ev, occ, targets = _meet_world(world, 2)
    if change == "cancelled_event":
        ev.status, ev.cancelled_at = "cancelled", NOW - timedelta(hours=1)
    elif change == "invitation_declined":
        from app.models.calendar import EventInvitation
        world.db.add(EventInvitation(event_id=ev.id, invitee_user_id=world.users["viewer"].id, status="declined"))
    elif change == "declined":
        world.db.add(OccurrenceInterest(occurrence_id=occ.id, user_id=world.users["viewer"].id, state="declined"))
    elif change == "calendar_off":
        world.db.get(CalendarLaunchControl, 1).enabled = False
    elif change == "other_owner":
        world.db.query(DiveSeries).update({DiveSeries.owner_user_id: world.users["rival"].id})
    elif change == "invisible":
        world.db.query(ClubMembership).delete()
    world.db.commit()
    assert all(p.features[COMPETITION] == 0 for p in world.rank())


# --- Adaptation ---------------------------------------------------------------------

def _exposures(picks, reward_for, start, step=timedelta(hours=7), same_session=False):
    out, at = [], start
    for p in picks:
        out.append(Feedback(p.dive.id, at, list(p.features), reward_for(p), same_session))
        at -= step
    return out


def test_viewer_who_skips_meet_preparation_gets_less_of_it(world):
    _ev, _occ, targets = _meet_world(world, 3)
    ids = {t.id for t in targets}
    first = world.rank(limit=21)
    history = []
    for day in range(1, 6):  # skipped on five separate days
        history += _exposures(first, lambda p: -0.6 if p.features[COMPETITION] >= 0.5 else 0.3,
                              NOW - timedelta(days=day), step=timedelta(minutes=2))
    history.sort(key=lambda f: f.at, reverse=True)
    learned = world.rank(limit=21, history=history[:300], seed="next visit")
    assert mean_position(learned, lambda d: d.id in ids) > mean_position(first, lambda d: d.id in ids)


def test_single_binge_has_little_lasting_effect(world):
    world.member("viewer", diver=False)
    world.db.commit()

    def visit(day, n):
        at = NOW - timedelta(days=day)
        return [Feedback(1000 + i, at - timedelta(minutes=i), [0, 0, 0, 0, float(i % 2)], 1.0 if i % 2 else -0.2,
                         False) for i in range(n)]
    binge = visit(2, 40)
    spread = [f for day in range(1, 6) for f in visit(day, 8)]
    learn = lambda h: reels_ranking._learn(world.db, reels_ranking._clean(h, NOW), NOW).personal[ENTERTAINMENT]
    assert learn(spread) > 0
    assert 0 < learn(binge) < learn(spread) / 2


def test_session_intent_follows_more_like_this_and_clears_after_inactivity(world):
    world.member("viewer", diver=False)
    world.member("star")
    pool(world, divers=8, per=6)
    stars = [world.dive("star", code=c, at=NOW - timedelta(days=12 + i)) for i, c in enumerate(CODES[:6])]
    for s in stars:  # a well received diver the viewer hasn't met
        for k in range(4):
            fan = f"fan{s.id}-{k}"
            world.member(fan, diver=False)
            world.db.add(DiveLike(dive_id=s.id, user_id=world.users[fan].id, created_at=NOW - timedelta(days=5)))
    world.db.commit()
    star_id = world.divers["star"]
    first = world.rank(limit=6, seed="s")
    seen = [p for p in first if p.dive.diver_id == star_id][:1] or [
        next(p for p in world.rank(limit=21, seed="s") if p.dive.diver_id == star_id)]
    loved = [Feedback(seen[0].dive.id, NOW - timedelta(minutes=1), list(seen[0].features), 1.0, True)]
    served = {p.dive.id for p in first} | {seen[0].dive.id}
    query = world.query().filter(Dive.id.notin_(served))
    after = world.rank(limit=6, seed="s", history=loved, query=query)
    baseline = world.rank(limit=6, seed="s", query=query)
    count_star = lambda picks: sum(p.dive.diver_id == star_id for p in picks)
    assert count_star(after) >= count_star(baseline)
    assert count_star(after) >= 2  # seeking more relaxes the repeat cost for that diver
    fresh = reels_ranking._learn(world.db, loved, NOW)
    assert fresh.session and fresh.seek_divers == {star_id}
    stale = [Feedback(f.dive_id, NOW - timedelta(hours=2), f.features, f.reward, True) for f in loved]
    idle = reels_ranking._learn(world.db, stale, NOW)
    assert idle.session == [] and idle.seek_divers == set() and idle.recent_meta == []
    assert count_star(world.rank(limit=6, seed="s", history=stale, query=query)) <= count_star(after)


def test_repeats_are_spread_failed_attempts_get_no_fun_bonus_and_smacks_do(world):
    world.member("viewer", diver=False)
    world.member("prolific")
    pool(world, divers=6, per=3)
    smack = world.dive("d1", code="107C", at=NOW - timedelta(days=1), is_smack=True)
    failed = world.dive("d2", code="109C", at=NOW - timedelta(days=1), performance="F")
    for k in range(12):
        world.dive("prolific", code=CODES[k % 4], at=NOW - timedelta(hours=k + 1))
    for d in (smack, failed):
        for k in range(6):
            fan = f"fan{d.id}-{k}"
            world.member(fan, diver=False)
            world.db.add(DiveLike(dive_id=d.id, user_id=world.users[fan].id, created_at=NOW - timedelta(hours=5)))
    world.db.commit()
    picks = world.rank(limit=12)
    prolific = positions(picks, lambda d: d.diver_id == world.divers["prolific"])
    assert len(prolific) <= 5
    assert all(b - a > 1 for a, b in zip(prolific, prolific[1:]))
    by_id = {p.dive.id: p for p in world.rank(limit=21)}
    # A failed dive gets no fun bonus from its likes; a smack is fun anyway.
    assert failed.id not in by_id or by_id[failed.id].features[ENTERTAINMENT] == 0
    assert by_id[smack.id].features[ENTERTAINMENT] >= reels_ranking.SMACK_FUN


def test_already_seen_clips_yield_to_fresh_ones_on_a_new_visit(world):
    world.member("viewer", diver=False)
    pool(world, divers=8, per=6)
    world.db.commit()
    first = world.rank(limit=10)
    history = _exposures(first, lambda p: -0.1, NOW - timedelta(days=1), step=timedelta(minutes=1))
    second = world.rank(limit=10, history=history, seed="tomorrow")
    overlap = {p.dive.id for p in first} & {p.dive.id for p in second}
    assert len(overlap) <= 3


def test_context_reads_no_other_account_and_no_text(world, monkeypatch):
    """Context holds only weights keyed by diver, session and code."""
    world.member("viewer")
    world.member("other")
    cal = club_of(world, "viewer", "other")
    pool(world, divers=3, per=3)
    ev, _ = event(world, cal, NOW + timedelta(days=2))
    series(world, "other", ev.id, [{"code": "109C", "alternatives": []}])
    world.dive("other", code="109C", at=NOW - timedelta(days=3))
    other_dive = world.dive("other", code="107B", at=NOW - timedelta(days=2))
    world.db.add(DiveLike(dive_id=other_dive.id, user_id=world.users["other"].id, created_at=NOW))
    world.db.commit()
    ctx = reels_ranking.load_context(world.db, world.users["viewer"], NOW)
    assert not ctx.meet and ctx.meet_proximity == 0
    assert ctx.training.exact == {}
    assert world.divers["other"] not in ctx.affinity
    flat = repr(ctx)
    assert "private" not in flat and "Plan" not in flat and "Meet" not in flat


def test_training_references_distinguish_apparatus_and_synchro(world):
    world.member("viewer")
    world.member("peer")
    world.dive("viewer", code="205B", at=NOW - timedelta(days=4))
    exact = world.dive("peer", code="205B")
    different_board = world.dive("peer", code="205B", platform_type="platform")
    synchro = world.dive("peer", code="205B", is_sync=True)
    world.db.commit()
    scores = {p.dive.id: p.features[TRAINING] for p in world.rank()}
    assert scores[exact.id] > scores[different_board.id] > 0
    assert scores[exact.id] > scores[synchro.id] > 0

def test_neutral_view_after_idle_does_not_revive_session_intent(world):
    world.member("viewer")
    world.member("mate")
    star = world.dive("mate")
    other = world.dive("viewer")
    history = [
        Feedback(other.id, NOW, [0.] * 5, 0., True),
        Feedback(star.id, NOW - timedelta(minutes=31), [1.] * 5, 1., True),
    ]
    learned = reels_ranking._learn(world.db, history, NOW)
    assert learned.session == history[:1]
    assert learned.seek_codes == learned.seek_divers == set()
    assert len(learned.recent_meta) == 1


def test_reciprocal_ties_merge_per_member_and_session_before_the_bound(world, monkeypatch):
    from app.services import reels_context
    from app.services.reels_context import decay
    monkeypatch.setattr(reels_context, "SOCIAL_ROWS", 4)
    viewer = world.member("viewer")
    for name in ("prolific", "quiet", "legacy", "both"):
        world.member(name)
    day = NOW - timedelta(days=6)
    mine = [world.dive("viewer", code=CODES[k % len(CODES)], at=day + timedelta(minutes=k)) for k in range(12)]
    other_session = world.dive("viewer", at=NOW - timedelta(days=40))
    uid = {n: world.users[n].id for n in ("prolific", "quiet", "legacy", "both")}
    # One member reacting over and over in one session is one tie, however
    # many rows it writes; the newest of its likes and reactions dates it.
    for k, d in enumerate(mine):
        world.db.add(DiveLike(dive_id=d.id, user_id=uid["prolific"], created_at=NOW - timedelta(days=2, minutes=k)))
        for kind in ("fire", "clap"):
            world.db.add(DiveReaction(dive_id=d.id, user_id=uid["prolific"], kind=kind,
                                      created_at=NOW - timedelta(days=3, minutes=k)))
    world.db.add(DiveReaction(dive_id=mine[5].id, user_id=uid["prolific"], kind="wow",
                              created_at=NOW - timedelta(days=1)))
    world.db.add(DiveLike(dive_id=other_session.id, user_id=uid["prolific"], created_at=NOW - timedelta(days=30)))
    world.db.add(DiveLike(dive_id=mine[0].id, user_id=uid["quiet"], created_at=NOW - timedelta(days=20)))
    world.db.add(DiveLike(dive_id=mine[1].id, user_id=uid["legacy"], created_at=None))
    # A dated interaction outranks an undated legacy like of the same tie.
    world.db.add(DiveLike(dive_id=mine[2].id, user_id=uid["both"], created_at=None))
    world.db.add(DiveReaction(dive_id=mine[3].id, user_id=uid["both"], kind="fire",
                              created_at=NOW - timedelta(days=10)))
    world.db.flush()
    world.db.query(DiveLike).filter(DiveLike.user_id.in_([uid["legacy"], uid["both"]])).update(
        {DiveLike.created_at: None}, synchronize_session=False)  # bypass the model default
    world.db.commit()

    ctx = reels_ranking.load_context(world.db, viewer, NOW)
    since = NOW - timedelta(days=reels_context.SOCIAL_DAYS)
    expected = {
        "prolific": 0.5 * (decay(timedelta(days=1), 30) + decay(timedelta(days=30), 30)),
        "quiet": 0.5 * decay(timedelta(days=20), 30),
        "both": 0.5 * decay(timedelta(days=10), 30),
    }
    for name, value in expected.items():
        assert ctx.affinity[world.divers[name]] == pytest.approx(value)
    # Four distinct ties fit the bound of four; the oldest (undated) one drops.
    assert world.divers["legacy"] not in ctx.affinity

    monkeypatch.setattr(reels_context, "SOCIAL_ROWS", 5)
    ctx = reels_ranking.load_context(world.db, viewer, NOW)
    assert ctx.affinity[world.divers["legacy"]] == pytest.approx(0.5 * decay(NOW - since, 30))


def test_synchro_ties_merge_per_partner_and_session_before_the_bound(world, monkeypatch):
    from app.models.dive_sync_pair import DiveSyncPair
    from app.services import reels_context
    from app.services.reels_context import decay
    monkeypatch.setattr(reels_context, "SYNCHRO_TIES", 2)
    viewer = world.member("viewer")
    for name in ("busy", "older", "flip", "alt", "ignored"):
        world.member(name)
    # The viewer owns a second profile: a pair of their own profiles is no tie.
    world.db.add(UserDiverAccess(user_id=viewer.id, diver_id=world.divers["alt"], access_kind="OWNER"))

    def pair(who, first, second, at, **extra):
        d = world.dive(who, at=at, is_sync=True)
        fields = dict(source="reviewed", complete=first is not None and second is not None, conflict=False,
                      caption_sha256="x", latest_caption_sha256="x", evidence={})
        world.db.add(DiveSyncPair(dive_id=d.id, first_diver_id=first, second_diver_id=second,
                                  **{**fields, **extra}))
        return d

    me, alt = world.divers["viewer"], world.divers["alt"]
    # Twelve recent clips with one partner in one session are one tie, dated
    # by the latest; they come before an older partner by event time only.
    busy_day = NOW - timedelta(days=3)
    for k in range(12):
        pair("viewer", me, world.divers["busy"], busy_day + timedelta(minutes=k))
    pair("older", world.divers["older"], alt, NOW - timedelta(days=40))  # viewer's profile second
    pair("viewer", me, alt, NOW - timedelta(days=1))
    pair("viewer", me, None, NOW - timedelta(days=1), complete=False)
    pair("viewer", me, world.divers["ignored"], NOW - timedelta(days=1), conflict=True)
    pair("viewer", me, world.divers["ignored"], NOW - timedelta(days=1), source="caption")
    pair("flip", world.divers["flip"], me, NOW - timedelta(days=90))
    world.db.commit()

    ctx = reels_ranking.load_context(world.db, viewer, NOW)
    assert ctx.affinity[world.divers["busy"]] == pytest.approx(1.5 * decay(timedelta(days=3) - timedelta(minutes=11), 45))
    assert ctx.affinity[world.divers["older"]] == pytest.approx(1.5 * decay(timedelta(days=40), 45))
    # Two distinct ties fit the bound of two; the oldest drops, never the older partner.
    assert world.divers["flip"] not in ctx.affinity
    assert world.divers["ignored"] not in ctx.affinity and alt not in ctx.affinity

    monkeypatch.setattr(reels_context, "SYNCHRO_TIES", 3)
    ctx = reels_ranking.load_context(world.db, viewer, NOW)
    assert ctx.affinity[world.divers["flip"]] == pytest.approx(1.5 * decay(timedelta(days=90), 45))


def test_exploration_reads_a_bounded_seeded_slice_of_ids(world, monkeypatch):
    world.member("viewer", diver=False)
    pool(world, divers=10, per=6)
    world.db.commit()
    all_ids = {d.id for d in world.db.query(Dive.id)}
    monkeypatch.setattr(reels_ranking, "EXPLORE_ANCHORS", 1)
    monkeypatch.setattr(reels_ranking, "EXPLORE_WINDOW", 4)
    seen = set()
    for n in range(300):
        sample = reels_ranking._explore_ids(world.db, f"visit-{n}")
        # A window starting near the highest ID wraps to the lowest ones.
        assert len(sample) == 4
        assert sample == reels_ranking._explore_ids(world.db, f"visit-{n}")
        seen |= set(sample)
    assert seen == all_ids

    monkeypatch.setattr(reels_ranking, "EXPLORE_ANCHORS", 3)
    samples = {tuple(reels_ranking._explore_ids(world.db, f"visit-{n}")) for n in range(20)}
    assert all(len(s) <= 12 for s in samples) and len(samples) > 10


def test_exploration_never_sorts_the_whole_pool_and_paging_still_depletes(world, monkeypatch):
    from sqlalchemy import event as sa_event
    world.member("viewer", diver=False)
    pool(world, divers=10, per=6)
    world.db.commit()
    for name, value in (("EXPLORE_ANCHORS", 2), ("EXPLORE_WINDOW", 3), ("RECENT", 3), ("ARRIVALS", 2)):
        monkeypatch.setattr(reels_ranking, name, value)
    statements = []
    listener = lambda conn, cursor, sql, *rest: statements.append(sql)
    sa_event.listen(world.db.get_bind(), "before_cursor_execute", listener)
    served = []
    try:
        while True:
            query = world.query().filter(Dive.id.not_in(served)) if served else world.query()
            picks = world.rank(limit=7, seed="one visit", query=query)
            if not picks:
                break
            served += [p.dive.id for p in picks]
    finally:
        sa_event.remove(world.db.get_bind(), "before_cursor_execute", listener)
    seeded = [s for s in statements if "ORDER BY ((dives.id %" in s]
    assert seeded and all("dives.id IN (" in s for s in seeded)
    assert sorted(served) == sorted(d.id for d in world.query())


def test_recent_walk_resumes_at_the_first_clip_a_page_did_not_serve(world, monkeypatch):
    world.member("viewer", diver=False)
    world.member("a")
    ids = [world.dive("a", at=NOW - timedelta(hours=h)).id for h in range(1, 9)]  # newest first
    world.db.commit()
    monkeypatch.setattr(reels_ranking, "RECENT", 2)
    monkeypatch.setattr(reels_ranking, "SCAN_WINDOW", 5)
    served = []
    walk = reels_ranking.Walk(served=served)

    def read():
        return [d.id for d in reels_ranking._walk_recent(world.db, world.query().filter(Dive.id.not_in(served)), walk)]

    def serve(*picked):
        served.extend(picked)
        return walk.advance(set(picked))

    assert read() == ids[:2]
    # The read stopped at its second hit: the rows after it are unchecked.
    assert serve(*ids[:2]) is False
    assert read() == ids[2:4]
    # An unserved candidate keeps its place; served rows after it are skipped.
    assert serve(ids[3]) is False and walk.after == (NOW - timedelta(hours=3), ids[2] + 1)
    assert read() == [ids[2], ids[4]]
    assert serve(ids[2], ids[4]) is False
    assert read() == ids[5:7]
    assert serve(*ids[5:7]) is False
    assert read() == ids[7:]
    assert serve(ids[7]) is True
    assert read() == [] and walk.end


def test_social_feedback_counts_distinct_diver_sessions_before_cap(world, monkeypatch):
    from app.services import reels_context

    viewer = world.member("viewer")
    world.member("busy")
    world.member("older")
    busy = world.dive("busy", at=NOW - timedelta(days=1))
    older = world.dive("older", at=NOW - timedelta(days=2))
    for k in range(5):
        world.db.add(DiveReaction(dive_id=busy.id, user_id=viewer.id, kind=f"reaction{k}",
                                  source="app", created_at=NOW - timedelta(minutes=k)))
    world.db.add(DiveLike(dive_id=busy.id, user_id=viewer.id, created_at=NOW))
    world.db.add(DiveReaction(dive_id=older.id, user_id=viewer.id, kind="trou",
                              source="app", created_at=NOW - timedelta(days=1)))
    world.db.flush()
    monkeypatch.setattr(reels_context, "SOCIAL_ROWS", 2)
    affinity = reels_context.load_context(world.db, viewer, NOW).affinity
    assert affinity[world.divers["busy"]] == pytest.approx(1.0)
    assert affinity[world.divers["older"]] == pytest.approx(reels_context.decay(timedelta(days=1), 30))


def test_milestone_firsts_lift_a_clip_more_than_a_first_recording():
    from types import SimpleNamespace
    from app.services import reels_ranking as rr
    now = datetime(2026, 12, 18, 12)
    dive = SimpleNamespace(id=7, diver_id=1, dive_code="107B", height="3m", session_id=1,
                           dive_datetime=now - timedelta(days=1))
    learned = SimpleNamespace(dive_exposures={}, diver={}, code={}, family={}, height={},
                              diver_exposures={}, dive_reward={})

    def value(kind=None):
        moments = {7: {"kind": kind}} if kind else {}
        return rr._base_values([dive], [[]], [], learned, "seed", now, moments)[0]

    plain = value()
    assert value("first_perfect") - plain == value("first_height") - plain > value("first_success") - plain
    assert value("first_success") - plain > value("first_dive") - plain > 0
