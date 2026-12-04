"""Automatic palette suggestions use a bounded recording window and durable delivery."""
from unittest.mock import AsyncMock

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")

from src import personal_clip_jobs as jobs
from src.personal_clip_features import PALETTE_SIZE


@pytest.mark.asyncio
async def test_personal_batch_waits_for_recording_context_and_retries_delivery(tmp_path, monkeypatch):
    (tmp_path / "profile.json").write_text("{}")
    monkeypatch.setattr(jobs, "_root", lambda: tmp_path)
    monkeypatch.setattr(jobs, "_next_retry", 0.0)
    monkeypatch.setattr(jobs, "_preview_frames", lambda *args: [])
    monkeypatch.setattr(jobs, "_describe", lambda *args: np.zeros(PALETTE_SIZE))
    zeros = np.zeros(2 * PALETTE_SIZE)
    monkeypatch.setattr(jobs, "_load_profile", lambda *args: (
        zeros, zeros, zeros + 1, zeros, 6, .95, None,
    ))
    preview = tmp_path / "preview.mp4"
    for i in range(1, jobs.MIN_RECORDING_OBSERVATIONS + 1):
        await jobs.observe_personal_preview("ffmpeg", preview, {"personal": {
            "id": i, "video_id": 42, "revision": 1, "etag": "etag-v1",
            "start_s": 0.0, "end_s": 8.0, "detection_s": 4.0,
        }})
        if i < jobs.MIN_RECORDING_OBSERVATIONS:
            assert jobs._unsent() == []
    items = jobs._unsent()
    assert len(items) == jobs.MIN_RECORDING_OBSERVATIONS
    # The retained feature window may prune older observations. An outage
    # must leave all previously queued deliveries available for retry.
    monkeypatch.setattr(jobs, "MAX_OBSERVATIONS", 1)
    await jobs.observe_personal_preview("ffmpeg", preview, {"personal": {
        "id": 100, "video_id": 43, "revision": 1, "etag": "etag-v2",
        "start_s": 0.0, "end_s": 8.0, "detection_s": 4.0,
    }})
    assert jobs._unsent() == items

    client = AsyncMock()
    client.publish_personal_clip_suggestions.side_effect = [OSError("temporary"), None]
    await jobs.flush_personal_suggestions(client, "mac")
    assert jobs._unsent() == items
    monkeypatch.setattr(jobs, "_next_retry", 0.0)
    await jobs.flush_personal_suggestions(client, "mac")
    assert jobs._unsent() == []
    client.publish_personal_clip_suggestions.assert_awaited_with("mac", items)
