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


@pytest.mark.asyncio
async def test_personal_queue_applies_backpressure_and_keeps_work_retryable(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from src import clip_preview_jobs

    (tmp_path / "profile.json").write_text("{}")
    monkeypatch.setattr(jobs, "_root", lambda: tmp_path)
    monkeypatch.setattr(jobs, "_next_retry", 0.0)
    monkeypatch.setattr(jobs, "_preview_frames", lambda *args: [])
    monkeypatch.setattr(jobs, "_describe", lambda *args: np.zeros(PALETTE_SIZE))
    zeros = np.zeros(2 * PALETTE_SIZE)
    monkeypatch.setattr(jobs, "_load_profile", lambda *args: (
        zeros, zeros, zeros + 1, zeros, 6, .95, None,
    ))
    monkeypatch.setattr(jobs, "MAX_UNSENT", jobs.MIN_RECORDING_OBSERVATIONS)

    preview = tmp_path / "preview.mp4"
    for i in range(1, jobs.MIN_RECORDING_OBSERVATIONS + 1):
        await jobs.observe_personal_preview("ffmpeg", preview, {"personal": {
            "id": i, "video_id": 42, "revision": 1, "etag": "etag-v1",
            "start_s": 0.0, "end_s": 8.0, "detection_s": 4.0,
        }})
    assert await jobs.personal_queue_full() is True

    deferred_job = {
        "candidate_id": 99, "start_s": 0.0, "end_s": 8.0, "source_url": "https://b2/x",
        "personal": {
            "id": 99, "video_id": 43, "revision": 1, "etag": "etag-v2",
            "start_s": 0.0, "end_s": 8.0, "detection_s": 4.0,
        },
    }
    with pytest.raises(jobs.PersonalQueueFull):
        await jobs.observe_personal_preview("ffmpeg", preview, deferred_job)
    assert jobs._unsent_count() == jobs.MIN_RECORDING_OBSERVATIONS

    rendered = []

    async def fake_render(*, ffmpeg_path, ffprobe_path, job, out_dir):
        rendered.append(job["candidate_id"])
        path = out_dir / "preview.mp4"
        path.write_bytes(b"mp4")
        return path

    monkeypatch.setattr(clip_preview_jobs, "render_preview", fake_render)
    cfg = SimpleNamespace(media=SimpleNamespace(
        temp_dir=str(tmp_path / "tmp"), ffmpeg_path="ffmpeg", ffprobe_path="ffprobe",
    ))
    client = SimpleNamespace(
        publish_personal_clip_suggestions=AsyncMock(side_effect=OSError("outage")),
        next_clip_preview_jobs=AsyncMock(return_value=[deferred_job]),
        upload_clip_preview=AsyncMock(return_value=None),
    )
    assert await clip_preview_jobs.process_clip_preview_once(cfg, client, "mac") == 0
    assert rendered == []
    client.upload_clip_preview.assert_not_awaited()

    # Regular previews without a personal payload still proceed while personal delivery waits.
    plain_job = {"candidate_id": 100, "start_s": 0.0, "end_s": 8.0, "source_url": "https://b2/y"}
    client.next_clip_preview_jobs = AsyncMock(return_value=[plain_job])
    assert await clip_preview_jobs.process_clip_preview_once(cfg, client, "mac") == 1
    assert rendered == [100]

    # Once delivery recovers and drains the queue, deferred personal work resumes.
    monkeypatch.setattr(jobs, "_next_retry", 0.0)
    client.publish_personal_clip_suggestions = AsyncMock(return_value={"stored": jobs.MIN_RECORDING_OBSERVATIONS})
    client.next_clip_preview_jobs = AsyncMock(return_value=[deferred_job])
    assert await clip_preview_jobs.process_clip_preview_once(cfg, client, "mac") == 1
    assert rendered == [100, 99]
    assert await jobs.personal_queue_full() is False
