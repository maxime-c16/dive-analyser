"""A package-only agent (media.session_work: false) never leases session work."""
import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from src.config import Config


def _data(tmp_path, media):
    return {
        "server": {"url": "https://s.local", "api_key": "k" * 48},
        "agent": {},
        "photos": {"library_path": str(tmp_path)},
        "sync": {},
        "media": media,
        "logging": {},
    }


def test_session_work_defaults_on_and_parses_strictly(tmp_path):
    assert Config._from_dict(_data(tmp_path, {})).media.session_work is True
    assert Config._from_dict(_data(tmp_path, {"session_work": False})).media.session_work is False
    with pytest.raises(ValueError, match="session_work"):
        Config._from_dict(_data(tmp_path, {"session_work": "false"}))


@pytest.mark.asyncio
@pytest.mark.parametrize("session_work", [True, False])
async def test_loop_skips_cuts_detection_and_previews_when_session_work_is_off(monkeypatch, session_work):
    from src import clip_cut_jobs, clip_preview_jobs, media_jobs, session_detection_jobs

    stop = asyncio.Event()
    calls = {"cut": 0, "detect": 0, "preview": 0}

    async def fake_process_once():
        return 0

    async def fake_cut_once(cfg, client, agent_id, *, stats=None):
        calls["cut"] += 1
        stats["leased"] = 0
        return 0

    async def fake_detect(cfg, client, assets, previews):
        calls["detect"] += 1
        return None

    async def fake_preview_once(cfg, client, agent_id, previews):
        calls["preview"] += 1
        return 0

    monkeypatch.setattr(
        media_jobs,
        "MediaJobProcessor",
        lambda *_: SimpleNamespace(process_once=fake_process_once, agent_id="mac-m2"),
    )
    monkeypatch.setattr(clip_cut_jobs, "process_clip_cut_once", fake_cut_once)
    monkeypatch.setattr(session_detection_jobs, "poll_session_detection", fake_detect)
    monkeypatch.setattr(session_detection_jobs, "detector_assets", lambda: object())
    monkeypatch.setattr(clip_preview_jobs, "process_clip_preview_once", fake_preview_once)
    config = SimpleNamespace(
        media=SimpleNamespace(
            enabled=True, interval_seconds=0.02, max_jobs=1, leasing_enabled=True, session_work=session_work
        )
    )
    client = SimpleNamespace(lease_clip_cuts=AsyncMock(return_value=[]), next_clip_preview_jobs=AsyncMock())
    asyncio.get_running_loop().call_later(0.2, stop.set)
    await asyncio.wait_for(media_jobs.run_media_job_loop(config, client, stop), timeout=2)
    if session_work:
        assert calls["cut"] > 0 and calls["detect"] > 0 and calls["preview"] > 0
    else:
        assert calls == {"cut": 0, "detect": 0, "preview": 0}
