"""Member session, privacy, pagination and feedback tests on the real v1 router."""
from datetime import datetime, timedelta

import pytest

from app.models.dive import Dive
from app.models.dive_sync_pair import DiveSyncPair
from app.models.media import MediaCacheEntry
from app.models.reels import RESTORED_BIT, VIEW_BIT, ReelHide, ReelImpression, ReelVisit, ReelWatch
from app.services.reels import Signal, reward
from tests.test_member_dive_visibility import workspace

ROOT = "/api/v1/reels"


def page(client, **params):
    response = client.post(ROOT + "/page", json=params)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "private, no-store"
    return response.json()


def events(client, token, *kinds):
    return client.post(ROOT + "/events", json={"events": [
        {"impression_id": token, "kind": kind} for kind in kinds
    ]})


def test_signed_in_only_and_origin_guard(workspace):
    _, login, *_ = workspace
    client = login("viewer")
    for path, method in [("/page", "post"), ("/events", "post"), ("/history", "delete"), ("/preferences", "put")]:
        result = client.request(method, ROOT + path, headers={"Origin": "https://evil.example"}, json={})
        assert result.status_code == 403
    client.cookies.clear()
    assert client.post(ROOT + "/page", json={}).status_code == 401


def test_only_public_playable_attempts_no_notes_and_no_implicit_views(workspace):
    db, login, dives, *_ = workspace
    client = login("viewer")
    result = page(client)
    assert result["next_cursor"] is None
    assert {item["attempt"]["id"] for item in result["items"]} == {dives["alice-public"], dives["bob-public"]}
    for item in result["items"]:
        assert not item["attempt"]["can_manage"]
        assert not {"notes", "raw_caption", "video_path", "features"} & set(item["attempt"])
        assert set(item) == {"attempt", "impression_id"}
    assert db.query(ReelImpression).filter(ReelImpression.first_view.is_not(None)).count() == 0
    db.query(MediaCacheEntry).filter_by(media_key="alice-public").update({"rendition": "poster"})
    db.get(Dive, dives["bob-public"]).is_lineup = True
    db.commit()
    assert page(login("alice")) == {"items": [], "next_cursor": None}


def test_new_visit_skips_watched_clips_but_keeps_preloads(workspace):
    db, login, *_ = workspace
    client = login("viewer")
    watched, preload = page(client)["items"]
    assert events(client, watched["impression_id"], "view", "replay").status_code == 204
    fresh = page(client, limit=1)
    assert [i["attempt"]["id"] for i in fresh["items"]] == [preload["attempt"]["id"]]
    assert fresh["next_cursor"] is None
    assert len(page(login("alice"))["items"]) == 2

    db.query(ReelVisit).update({"created_at": datetime.utcnow() - timedelta(days=31)})
    db.commit()
    assert len(page(login("viewer"))["items"]) == 2


def test_watch_rows_follow_playback_undo_expiry_and_reset(workspace):
    assert (VIEW_BIT, RESTORED_BIT) == (Signal.view, Signal.restored)  # the startup backfill's SQL
    db, login, *_ = workspace
    client = login("viewer")
    watched, preload = page(client)["items"]
    assert events(client, preload["impression_id"], "skip").status_code == 204
    assert events(client, watched["impression_id"], "view").status_code == 204
    assert events(client, watched["impression_id"], "view", "complete").status_code == 204
    rows = db.query(ReelWatch).all()
    assert [(r.dive_id, r.visit_id) for r in rows] == [
        (watched["attempt"]["id"], db.get(ReelImpression, watched["impression_id"]).visit_id)]
    # Expiry removes the visit and its watch rows together.
    db.query(ReelVisit).update({"created_at": datetime.utcnow() - timedelta(days=31)})
    db.commit()
    again = {i["attempt"]["id"]: i["impression_id"] for i in page(client)["items"]}
    assert db.query(ReelWatch).count() == 0
    assert events(client, again[watched["attempt"]["id"]], "view").status_code == 204
    assert db.query(ReelWatch).count() == 1
    assert client.delete(ROOT + "/history").status_code == 204
    assert db.query(ReelWatch).count() == 0


def test_a_late_view_from_an_older_visit_keeps_the_newer_watch(workspace):
    db, login, *_ = workspace
    client = login("viewer")
    first = page(client)["items"]
    second = page(client)["items"]  # served again: neither visit reported a view
    dive_id = first[0]["attempt"]["id"]
    newer = next(i["impression_id"] for i in second if i["attempt"]["id"] == dive_id)
    assert events(client, newer, "view").status_code == 204
    assert events(client, first[0]["impression_id"], "view").status_code == 204  # arrives late
    newer_visit = db.get(ReelImpression, newer).visit_id
    assert [(w.dive_id, w.visit_id) for w in db.query(ReelWatch)] == [(dive_id, newer_visit)]
    # Purging the older visit keeps the clip out of new visits.
    older = db.get(ReelImpression, first[0]["impression_id"]).visit_id
    db.get(ReelVisit, older).created_at = datetime.utcnow() - timedelta(days=31)
    db.commit()
    fresh = page(client)["items"]
    assert db.get(ReelVisit, older) is None
    assert [(w.dive_id, w.visit_id) for w in db.query(ReelWatch)] == [(dive_id, newer_visit)]
    assert dive_id not in [i["attempt"]["id"] for i in fresh]


def test_watch_copy_runs_after_the_first_page_commits(workspace, monkeypatch):
    from app.services import reels
    db, login, *_ = workspace
    calls = []
    monkeypatch.setattr(reels, "copy_watches", lambda session, now: calls.append(
        (session.in_transaction(), session.query(ReelImpression).count())))
    client = login("viewer")
    first = page(client, limit=1)
    assert calls == [(False, 1)]  # outside the page's transaction, which committed
    page(client, cursor=first["next_cursor"], limit=1)
    assert len(calls) == 1


def test_new_visit_excludes_other_attempts_for_the_same_video(workspace):
    db, login, *_ = workspace
    client = login("viewer")
    watched, other = page(client)["items"]
    assert events(client, watched["impression_id"], "view").status_code == 204
    db.get(Dive, other["attempt"]["id"]).photos_asset_id = db.get(Dive, watched["attempt"]["id"]).photos_asset_id
    db.commit()
    assert page(client) == {"items": [], "next_cursor": None}


def test_undo_restores_a_clip_watched_in_another_live_visit(workspace):
    db, login, *_ = workspace
    client = login("viewer")
    first = page(client)["items"]
    second = page(client)["items"]  # served before either visit reported a view
    dive_id = first[0]["attempt"]["id"]
    again = next(i["impression_id"] for i in second if i["attempt"]["id"] == dive_id)
    assert events(client, first[0]["impression_id"], "view").status_code == 204
    assert events(client, again, "view", "hide").status_code == 204
    assert events(client, again, "undo_hide").status_code == 204
    # The restored clip plays again in the visit that restored it.
    assert events(client, again, "view").status_code == 204
    fresh = page(client)["items"]
    assert dive_id in [i["attempt"]["id"] for i in fresh]
    # Playing it in a later visit counts as a new watch.
    later = next(i["impression_id"] for i in fresh if i["attempt"]["id"] == dive_id)
    assert events(client, later, "view").status_code == 204
    assert dive_id not in [i["attempt"]["id"] for i in page(client)["items"]]


def test_page_retries_recheck_visibility_and_cursor_is_scoped(workspace):
    db, login, *_ = workspace
    first = page(login("viewer"), limit=1)
    cursor = first["next_cursor"]
    assert cursor
    assert login("alice").post(ROOT + "/page", json={"cursor": cursor}).status_code == 410
    client = login("viewer")
    second = page(client, cursor=cursor, limit=1)
    assert second["next_cursor"] is None
    assert second["items"][0]["attempt"]["id"] != first["items"][0]["attempt"]["id"]
    assert page(client, cursor=cursor) == second
    assert db.query(ReelImpression).count() == 2
    db.get(Dive, second["items"][0]["attempt"]["id"]).visibility = "private"
    db.commit()
    assert page(client, cursor=cursor)["items"] == []


def test_feedback_owner_retry_reordering_and_reset(workspace):
    db, login, *_ = workspace
    first = page(login("viewer"), limit=1)
    item = first["items"][0]
    token = item["impression_id"]
    assert events(login("alice"), token, "more").status_code == 410
    viewer = login("viewer")
    assert events(viewer, token, "complete").status_code == 204
    assert db.get(ReelImpression, token).first_view is None
    assert events(viewer, token, "view", "skip", "replay").status_code == 204
    seen = db.get(ReelImpression, token).first_view
    assert seen
    assert events(viewer, token, "replay", "view", "skip").status_code == 204
    row = db.get(ReelImpression, token)
    assert row.first_view == seen and reward(row.signals) == reward(Signal.replay)
    assert events(viewer, token, "hide", "more").status_code == 204
    assert events(viewer, token, "hide").status_code == 204
    assert db.query(ReelHide).count() == 1
    assert reward(db.get(ReelImpression, token).signals) == -1
    assert all(i["attempt"]["id"] != item["attempt"]["id"] for i in page(viewer)["items"])
    assert len(page(login("alice"))["items"]) == 2
    viewer = login("viewer")
    assert viewer.delete(ROOT + "/history").status_code == 204
    assert viewer.post(ROOT + "/page", json={"cursor": first["next_cursor"]}).status_code == 410
    assert events(viewer, token, "more").status_code == 410
    assert db.query(ReelImpression).count() == 2
    assert db.query(ReelHide).count() == 0
    assert len(page(viewer)["items"]) == 2


def test_owner_opt_out_includes_synchro_and_survives_history_reset(workspace):
    db, login, dives, *_ = workspace
    alice = db.get(Dive, dives["alice-public"])
    bob = db.get(Dive, dives["bob-public"])
    bob.is_sync = True
    db.add(DiveSyncPair(dive_id=bob.id, first_diver_id=bob.diver_id, second_diver_id=alice.diver_id,
                        source="reviewed", complete=True, caption_sha256="a"*64, latest_caption_sha256="a"*64))
    db.commit()
    pref = ROOT + "/preferences"
    owner = login("alice")
    assert owner.get(pref).json() == {"recommend_my_dives": True}
    assert owner.put(pref, json={"recommend_my_dives": False}).status_code == 200
    assert owner.delete(ROOT + "/history").status_code == 204
    assert owner.get(pref).json() == {"recommend_my_dives": False}
    assert page(login("viewer"))["items"] == []
    assert login("viewer").get(f"/api/v1/dives/{dives['alice-public']}").status_code == 200
    assert login("alice").put(pref, json={"recommend_my_dives": True}).status_code == 200
    assert len(page(login("viewer"))["items"]) == 2


def test_expiry_retention_and_validation(workspace):
    db, login, *_ = workspace
    client = login("viewer")
    for params in ({"limit": 0}, {"limit": 21}, {"cursor": "oops"}, {"user_id": 1}):
        assert client.post(ROOT + "/page", json=params).status_code == 422
    first = page(client, limit=1)
    token = first["items"][0]["impression_id"]
    assert events(client, token, "unknown").status_code == 422
    assert events(client, token, *(["view"] * 51)).status_code == 422
    assert events(client, token, "hide").status_code == 204
    db.query(ReelVisit).update({"created_at": datetime.utcnow() - timedelta(hours=3)})
    db.commit()
    assert events(client, token, "view").status_code == 410
    assert client.post(ROOT + "/page", json={"cursor": first["next_cursor"]}).status_code == 410
    db.query(ReelVisit).update({"created_at": datetime.utcnow() - timedelta(days=31)})
    db.commit()
    assert len(page(client)["items"]) == 1
    assert db.get(ReelImpression, token) is None
    assert db.query(ReelHide).count() == 1


def test_calendar_enabled_series_context_reaches_only_owner(workspace, monkeypatch):
    from app.config import get_settings
    from app.models.calendar import Calendar, CalendarEvent, EventOccurrence
    from app.models.dive_series import DiveSeries

    db, login, dives, users, _ = workspace
    monkeypatch.setattr(get_settings(), "calendar_enabled", True)
    calendar = Calendar(kind="federal", name="Federation")
    db.add(calendar)
    db.flush()
    meeting = CalendarEvent(calendar_id=calendar.id, title="Competition", audience="community",
                            event_type="competition", status="published", timezone="Europe/Paris")
    db.add(meeting)
    db.flush()
    start = datetime.utcnow() + timedelta(days=1)
    end = start + timedelta(hours=2)
    db.add(EventOccurrence(event_id=meeting.id, occurrence_key="meet", starts_at=start, ends_at=end,
                           window_start=start, window_end=end))
    db.add(DiveSeries(owner_user_id=users["alice"].id, title="Private list", height="3m",
                      event_id=meeting.id, slots=[{"code": "101B"}]))
    db.commit()
    for name, match in (("alice", True), ("bob", False)):
        result = page(login(name))
        item = result["items"][0]
        assert "Private list" not in str(result)
        assert (db.get(ReelImpression, item["impression_id"]).features[2] > 0) == match


def test_batch_preserves_view_order_and_ignores_duplicate_views(workspace):
    db, login, *_ = workspace
    client = login("viewer")
    a, b = sorted(item["impression_id"] for item in page(client)["items"])
    payload = [{"impression_id": token, "kind": "view"} for token in (b, a, b)]
    assert client.post(ROOT + "/events", json={"events": payload}).status_code == 204
    assert db.get(ReelImpression, b).first_view < db.get(ReelImpression, a).first_view


def test_mixed_expired_and_foreign_events_do_not_swallow_live_hide(workspace):
    db, login, *_ = workspace
    old = page(login("viewer"))["items"][0]["impression_id"]
    db.query(ReelVisit).update({"created_at": datetime.utcnow() - timedelta(hours=3)})
    db.commit()
    foreign = page(login("alice"))["items"][0]["impression_id"]
    client = login("viewer")
    item = page(client)["items"][0]
    payload = [{"impression_id": token, "kind": "hide"} for token in (old, foreign, item["impression_id"])]
    assert client.post(ROOT + "/events", json={"events": payload}).status_code == 204
    assert db.query(ReelHide).one().dive_id == item["attempt"]["id"]
    assert all(db.get(ReelImpression, token).signals == 0 for token in (old, foreign))
    assert item["attempt"]["id"] not in [i["attempt"]["id"] for i in page(client)["items"]]


def test_undo_hide_only_restores_its_own_impression_and_preserves_feedback(workspace):
    db, login, *_ = workspace
    client = login("viewer")
    token, other = (i["impression_id"] for i in page(client)["items"])
    assert events(client, token, "view", "more", "hide").status_code == 204
    assert events(client, other, "hide").status_code == 204
    assert events(login("alice"), token, "undo_hide").status_code == 410
    client = login("viewer")
    for _ in range(2):
        assert events(client, token, "undo_hide").status_code == 204
    row = db.get(ReelImpression, token)
    assert reward(row.signals) == 1
    assert db.query(ReelHide).one().impression_id == other
    assert [i["attempt"]["id"] for i in page(client)["items"]] == [row.dive_id]


def test_shared_asset_cannot_reappear_on_a_later_page(workspace):
    db, login, dives, *_ = workspace
    client = login("viewer")
    first = page(client, limit=1)
    shown = first["items"][0]["attempt"]["id"]
    remaining = ({dives["alice-public"], dives["bob-public"]} - {shown}).pop()
    db.get(Dive, remaining).photos_asset_id = db.get(Dive, shown).photos_asset_id
    db.commit()
    assert page(client, cursor=first["next_cursor"]) == {"items": [], "next_cursor": None}


@pytest.mark.parametrize("kind", ["more", "replay", "hide"])
def test_new_reward_refreshes_intent_without_changing_exposure_time(workspace, kind):
    from app.services.reels import _history, record
    from types import SimpleNamespace

    db, login, *_ = workspace
    client = login("viewer")
    item = page(client)["items"][0]
    visit = db.query(ReelVisit).one()
    token = item["impression_id"]
    now = datetime.utcnow()
    first_seen = now - timedelta(minutes=35)
    visit.created_at = first_seen
    record(db, visit.user_id, [SimpleNamespace(impression_id=token, kind="view")], first_seen)
    db.flush()
    choice = [SimpleNamespace(impression_id=token, kind=kind, hide_version=1)]
    record(db, visit.user_id, choice, now)
    db.flush()
    record(db, visit.user_id, choice, now + timedelta(minutes=1))
    db.flush()
    impression = db.get(ReelImpression, token)
    assert impression.first_view == first_seen
    assert impression.reward_at == now
    assert _history(db, visit, now)[0].at == now


def test_two_tabs_can_undo_effective_hide_once(workspace):
    db, login, *_ = workspace
    client = login("viewer")
    a = page(client)["items"][0]
    dive_id = a["attempt"]["id"]
    b = next(item for item in page(client)["items"] if item["attempt"]["id"] == dive_id)
    for item in (a, b):
        assert events(client, item["impression_id"], "hide").status_code == 204
    assert events(client, b["impression_id"], "undo_hide").status_code == 204
    fresh = page(client)
    c = next(item["impression_id"] for item in fresh["items"] if item["attempt"]["id"] == dive_id)
    assert events(client, c, "hide").status_code == 204
    assert events(client, b["impression_id"], "undo_hide").status_code == 409
    assert db.query(ReelHide).one().dive_id == dive_id


def test_prefetched_page_uses_delivered_tail_without_inventing_views(workspace, monkeypatch):
    from app.services import reels_ranking

    db, login, *_ = workspace
    client = login("viewer")
    first = page(client, limit=1)
    called = []
    original = reels_ranking.rank

    def capture(*args, **kwargs):
        called.append(kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(reels_ranking, "rank", capture)
    page(client, cursor=first["next_cursor"], limit=1)
    assert [dive.id for dive in called[0]["delivered_tail"]] == [first["items"][0]["attempt"]["id"]]
    assert called[0]["history"] == []

def test_delayed_hide_and_undo_cannot_change_a_newer_generation(workspace):
    db, login, *_ = workspace
    client = login("viewer")
    item = page(client)["items"][0]

    def choice(kind, version):
        return client.post(ROOT + "/events", json={"events": [{
            "impression_id": item["impression_id"], "kind": kind, "hide_version": version,
        }]}).status_code

    assert choice("hide", 1) == 204
    assert choice("undo_hide", 1) == 204
    assert choice("hide", 1) == 409
    assert db.query(ReelHide).count() == 0
    assert choice("hide", 2) == 204
    assert choice("undo_hide", 1) == 409
    assert db.query(ReelHide).one().dive_id == item["attempt"]["id"]
    assert choice("undo_hide", 2) == 204


def test_bounded_reads_still_reach_every_eligible_dive_before_the_visit_ends(workspace, monkeypatch):
    from app.models.photos_asset import PhotosAsset
    from app.services import reels_ranking

    db, login, dives, _, session_id = workspace
    for name, value in (("SCAN_WINDOW", 4), ("SCAN_BUDGET", 8), ("RECENT", 3), ("ARRIVALS", 1),
                        ("EXPLORE_ANCHORS", 1), ("EXPLORE_WINDOW", 1)):
        monkeypatch.setattr(reels_ranking, name, value)
    reads = []
    window = reels_ranking._window
    monkeypatch.setattr(reels_ranking, "_window", lambda *a, **k: reads.append(window(*a, **k)) or reads[-1])
    owner = db.get(Dive, dives["alice-public"])
    start = datetime.utcnow() - timedelta(days=30)

    def add(n, playable=True, **extra):
        dive = Dive(session_id=session_id, dive_code="101B", performance="G", performance_numeric=3, height="3m",
                    dive_datetime=start + timedelta(hours=n), diver_id=owner.diver_id, video_uuid=f"walk-{n}",
                    **{"visibility": "public", **extra})
        asset = PhotosAsset(video_uuid=dive.video_uuid)
        db.add_all([dive, asset])
        db.flush()
        dive.photos_asset_id = asset.id
        if playable:
            db.add(MediaCacheEntry(photos_asset_id=asset.id, media_key=f"walk-{n}", rendition="proxy_360p",
                                   storage_path="/dev/null", size_bytes=17, content_type="video/mp4"))
        return dive.id

    # Sparse: long runs of listed clips without a ready rendition, plus
    # private and lineup clips the listing indexes leave out.
    expected = {dives["alice-public"], dives["bob-public"]}
    for n in range(60):
        playable = n % 9 == 0 or n in (30, 31)
        dive_id = add(n, playable, is_lineup=n % 7 == 3)
        if playable and n % 7 != 3:
            expected.add(dive_id)
    add(100, visibility="private")
    db.commit()

    client, cursor, served, pages = login("viewer"), None, [], 0
    while True:
        reads.clear()
        result = page(client, limit=2, **({"cursor": cursor} if cursor else {}))
        pages += 1
        assert sum(len(r) for r in reads) <= reels_ranking.SCAN_BUDGET + reels_ranking.SCAN_WINDOW
        served += [item["attempt"]["id"] for item in result["items"]]
        if pages == 3:  # a clip added mid-visit, newer than where the walk resumes
            expected.add(add(200))
            db.commit()
        cursor = result["next_cursor"]
        if cursor is None:
            break
        assert pages < 40
    assert len(served) == len(set(served))
    assert set(served) == expected
    # Each page either serves clips or moves the walk past a full budget.
    assert pages <= len(expected) + 66 // reels_ranking.SCAN_BUDGET + 1
    assert db.query(ReelVisit).one().exhausted


def test_the_feed_probes_candidates_unscoped_but_reads_the_viewer_under_the_scope(workspace, monkeypatch):
    """listed() is already public and attributed: on the candidates the member
    read criteria only nest scope subqueries into every probe (7–16 s a page on
    prod). What the ranker knows about the viewer stays scoped, so a private
    dive never steers the order."""
    from app.services import reels, reels_ranking
    from app.services.dive_access import CONTEXT_KEY, owned_diver_ids

    db, _login, dives, users, _ = workspace
    viewer = users["viewer"]
    db.info[CONTEXT_KEY] = {"user_id": viewer.id, "diver_ids": owned_diver_ids(db, viewer.id), "is_admin": False}
    scoped = {}

    def spy(name, module):
        real = getattr(module, name)

        def wrapper(db, *args, **kwargs):
            scoped[name] = CONTEXT_KEY in db.info
            return real(db, *args, **kwargs)
        monkeypatch.setattr(module, name, wrapper)

    spy("load_context", reels_ranking)
    spy("_history", reels)
    spy("_retrieve", reels_ranking)
    spy("_features", reels_ranking)
    rows, _cursor = reels.page(db, viewer, None, 10, datetime.utcnow())
    assert {dive.id for dive, _ in rows} == {dives["alice-public"], dives["bob-public"]}
    assert scoped == {"load_context": True, "_history": True, "_retrieve": False, "_features": False}
    assert db.info[CONTEXT_KEY]["user_id"] == viewer.id  # restored for the serializer
