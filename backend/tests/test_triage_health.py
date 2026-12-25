"""The triage alarm fires on the outages reviewers had to report, and only then."""
from datetime import date, datetime, timedelta

import pytest

from app.config import get_settings
from app.models.session_clip_triage import ClipTriageEvent, SessionClipCandidate
from app.models.session_video import SessionVideo
from app.services import clip_previews, triage_health

NOW = datetime(2026, 12, 7, 8, 0)


@pytest.fixture
def clips(test_db, monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "media_cache_root", str(tmp_path))
    video = SessionVideo(
        session_id=1, owner_user_id=1, bucket="b", object_key="k", etag="e", status="ready",
        recorded_at=NOW, recorded_date=date(2026, 12, 6), size_bytes=1,
    )
    test_db.add(video)
    test_db.flush()

    def add(count, age, **fields):
        rows = [SessionClipCandidate(session_video_id=video.id, start_s=10.0 * i, end_s=10.0 * i + 7,
                                     created_at=NOW - age, updated_at=NOW - age, **fields)
                for i in range(count)]
        test_db.add_all(rows)
        test_db.commit()
        return rows

    return add


def _render(row):
    path = clip_previews.preview_path(row.id, row.start_s, row.end_s)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x")


def _events(db, event, count, *, first=1, minutes_ago=10, **data):
    db.add_all([
        ClipTriageEvent(user_id=1, client_session=f"{event}-{minutes_ago}", seq=i, event=event, candidate_id=first + i,
                        data=data, occurred_at=NOW - timedelta(minutes=minutes_ago))
        for i in range(count)
    ])
    db.commit()


def test_clips_left_without_previews_are_reported_with_the_wait(test_db, clips):
    clips(133, timedelta(hours=14))
    text = triage_health.problems(test_db, NOW)["previews"]
    assert text.startswith("133 clips to review have no preview, the oldest for 14 h")
    assert "Mac agent" in text


def test_a_full_preview_disk_is_named_as_the_cause(test_db, clips, monkeypatch):
    clips(3, timedelta(hours=2))
    monkeypatch.setattr(clip_previews, "LOCAL_PREVIEW_DISK_BUDGET_BYTES", 0)
    assert "preview disk budget is full" in triage_health.problems(test_db, NOW)["previews"]


def test_normal_waits_and_finished_clips_are_silent(test_db, clips):
    clips(200, timedelta(minutes=45))  # a long session still rendering
    clips(20, timedelta(hours=20), skipped_at=NOW)
    clips(20, timedelta(hours=20), triage_status="rejected")
    for row in clips(20, timedelta(hours=20)):
        _render(row)
    assert triage_health.problems(test_db, NOW) == {}


def test_stalling_clips_are_reported(test_db):
    _events(test_db, "clip_shown", 40)
    _events(test_db, "playback_failure", 4, reason="stall")
    assert triage_health.problems(test_db, NOW)["stalls"].startswith("4 of the 40 clips")


@pytest.mark.parametrize("stalls", [
    {"count": 3, "reason": "stall"},  # the usual one to three of a good day
    {"count": 9, "reason": "autoplay_blocked"},  # a browser setting, not an outage
    {"count": 9, "reason": "stall", "minutes_ago": 90},
])
def test_ordinary_playback_noise_is_silent(test_db, stalls):
    _events(test_db, "clip_shown", 40)
    _events(test_db, "playback_failure", **stalls)
    assert triage_health.problems(test_db, NOW) == {}
