"""Detection progress plumbing: detector stderr -> worker state -> heartbeat."""
import asyncio
import sys
from types import SimpleNamespace

import pytest

from src import session_detection_jobs as jobs


def test_parse_progress_line_accepts_only_progress_lines():
    assert jobs.parse_progress_line(b"PROGRESS 0.4200\n") == 0.42
    assert jobs.parse_progress_line(b"PROGRESS 7\n") == 1.0
    assert jobs.parse_progress_line(b"PROGRESS nan\n") is None
    assert jobs.parse_progress_line(b"Session scan failed (ValueError).\n") is None
    assert jobs.parse_progress_line(b"") is None


def test_scan_streams_progress_while_reading_the_result(tmp_path, monkeypatch):
    script = tmp_path / "fake_detector.py"
    script.write_text(
        "import sys\n"
        "for f in (0.25, 0.5, 1.0):\n"
        "    print(f'PROGRESS {f}', file=sys.stderr, flush=True)\n"
        "print('{\"camera\": \"c\", \"events\": []}')\n"
    )
    real_exec = asyncio.create_subprocess_exec

    async def fake_exec(*command, **kwargs):
        assert "--progress" in command
        kwargs.pop("cwd", None)
        return await real_exec(sys.executable, str(script), **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)
    seen = []
    config = SimpleNamespace(media=SimpleNamespace(ffmpeg_path="ffmpeg", ffprobe_path="ffprobe"))
    result = asyncio.run(jobs._scan(config, tmp_path / "src.mov", tmp_path, seen.append))
    assert result == {"camera": "c", "events": []}
    assert seen == [0.25, 0.5, 1.0]


def test_heartbeat_sends_current_progress(monkeypatch):
    monkeypatch.setattr(jobs, "HEARTBEAT_S", 0)
    calls = []

    async def request(action, **options):
        calls.append((action, options))
        if len(calls) == 2:
            raise asyncio.CancelledError

    state = {"progress": 0.15}

    async def run():
        task = asyncio.create_task(jobs._heartbeat(request, lambda: state["progress"]))
        await asyncio.sleep(0)
        state["progress"] = 0.6
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(run())
    assert calls[0] == ("heartbeat", {"progress": 0.15}) or calls[0] == ("heartbeat", {"progress": 0.6})
    assert calls[-1] == ("heartbeat", {"progress": 0.6})


def test_proposals_reports_chunk_progress(monkeypatch):
    pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    pytest.importorskip("scipy")
    from src.dive_detector import crossing

    monkeypatch.setattr(
        crossing, "crossing_strength",
        lambda command, lanes, **kw: (np.zeros((len(lanes), 10**6)), np.empty(0)),
    )
    seen = []
    crossing.proposals(
        "ffmpeg", "v.mov", [[0, 1, 0, 1]], None, 0, 3 * crossing.CHUNK_SECONDS, 0.5,
        profiles=[], on_progress=seen.append,
    )
    assert seen == sorted(seen) and seen[-1] == 1.0 and len(seen) == 3
