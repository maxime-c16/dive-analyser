import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from src import photos_mirror as pm
from src.config import PhotosMirrorConfig

LOCAL_UUID = "0F1E2D3C-4B5A-6978-8796-A5B4C3D2E1F0"
JOB = {"job_id": 7, "dive_id": 42, "lease_token": "tok", "start_s": 60.0, "end_s": 66.0,
       "source_url": "https://b2.example/inbox/IMG_1.MOV?sig", "source_etag": "etag-v1",
       "video_codec": "hevc", "creation_date": "2026-11-25T17:01:00+00:00",
       "caption": "101B G/M 3m", "filename_stem": "diveanalyser-mirror-42"}


def _cmd(**overrides):
    args = dict(ffmpeg_path="ffmpeg", source_url=JOB["source_url"], source_etag="etag-v1", start_s=60.0,
                end_s=66.0, margin_s=1.0, out_path=Path("/tmp/x.mp4"), caption="101B G/M 3m",
                creation_date="2026-11-25T18:01:00+01:00", video_codec="hevc")
    args.update(overrides)
    return pm.build_cut_command(**args)


def test_cut_is_a_stream_copy_without_source_metadata():
    cmd = _cmd()
    assert cmd[cmd.index("-c") + 1] == "copy"
    assert "libx264" not in cmd and "-vf" not in cmd
    assert cmd[cmd.index("-ss") + 1] == "59.000" and cmd[cmd.index("-t") + 1] == "8.000"
    assert cmd[cmd.index("-map_metadata") + 1] == "-1"
    assert "creation_time=2026-11-25T17:01:00.000000Z" in cmd
    assert "com.apple.quicktime.description=101B G/M 3m" in cmd
    assert cmd[cmd.index("-tag:v") + 1] == "hvc1"
    assert 'If-Match: "etag-v1"\r\n' in cmd
    assert "-tag:v" not in _cmd(video_codec="h264")
    assert cmd[cmd.index("-map", cmd.index("-map") + 1) + 1] == "0:a:0?"
    assert "0:a:0?" not in _cmd(audio_map=None) and "0:1" in _cmd(audio_map="0:1")
    assert _cmd(start_s=0.4)[_cmd(start_s=0.4).index("-ss") + 1] == "0.000"


@pytest.mark.parametrize("bad", [dict(end_s=60.0), dict(start_s=-1.0), dict(end_s=400.0),
                                 dict(creation_date="2026-11-25T18:01:00"), dict(start_s=float("nan"))])
def test_cut_rejects_bad_windows_and_naive_dates(bad):
    with pytest.raises(pm.MirrorError):
        _cmd(**bad)


def test_mirror_copies_are_recognized_by_original_filename():
    assert pm.is_mirror_photo(NS(original_filename="diveanalyser-mirror-42.mp4"))
    assert pm.is_mirror_photo(NS(original_filename="DiveAnalyser-Mirror-42.MP4"))
    assert not pm.is_mirror_photo(NS(original_filename="IMG_2651.MOV"))
    assert not pm.is_mirror_photo(NS())


def test_reader_skips_mirror_copies():
    from src.photos_reader import PhotosReader
    reader = PhotosReader.__new__(PhotosReader)
    photos = [NS(uuid="a", description="101B G 3m", original_filename="IMG_1.MOV", date=None, path=None,
                 ismissing=True, filename="a.mov", duration=5, width=1, height=1, incloud=False, hidden=False),
              NS(uuid="b", description="101B G 3m", original_filename="diveanalyser-mirror-9.mov", date=None,
                 path=None, ismissing=True, filename="b.mov", duration=5, width=1, height=1, incloud=False,
                 hidden=False)]
    reader.db = NS(photos=lambda **kw: photos)
    reader._refresh_database = lambda: None
    import asyncio
    records = asyncio.run(reader.get_captioned_catalog_records())
    assert [r["agent_local_uuid"] for r in records] == ["a"]


def test_config_defaults_off_and_validates():
    assert PhotosMirrorConfig().mode == "off"
    with pytest.raises(ValueError):
        PhotosMirrorConfig(mode="delete")
    with pytest.raises(ValueError):
        PhotosMirrorConfig(max_total=-1)


class FakeServer:
    def __init__(self, jobs):
        self.jobs = list(jobs)
        self.calls = []

    def __call__(self, path, payload):
        self.calls.append((path, payload))
        if path == "/preview":
            return {"count": 2, "items": [{"dive_id": 1}, {"dive_id": 2}]}
        if path == "/lease":
            return {"job": self.jobs.pop(0) if self.jobs else None}
        return {"status": "ok"}


def _worker(tmp_path, server, mode="import", max_total=5, importer=None, finder=None, cut_ok=True):
    config = NS(photos_mirror=PhotosMirrorConfig(mode=mode, max_total=max_total),
                media=NS(temp_dir=str(tmp_path / "tmp"), ffmpeg_path="ffmpeg", ffprobe_path="ffprobe"),
                photos=NS(library_path="/nowhere"), agent=NS(id="mac-media-01"))
    imported = []

    def default_importer(path, creation_date):
        assert path.name == "diveanalyser-mirror-42.mp4" and path.read_bytes() == b"clip"
        imported.append(path.name)
        return LOCAL_UUID

    worker = pm.PhotosMirror(config, post=server, importer=importer or default_importer,
                             finder=finder or (lambda name: []), root=tmp_path / "state")
    worker._caption_applied = lambda uuid, caption: True
    return worker, imported


@pytest.fixture
def fake_media(monkeypatch):
    def run(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"clip")
        return NS(returncode=0, stderr=b"")
    monkeypatch.setattr(pm.subprocess, "run", run)
    monkeypatch.setattr(pm, "pick_audio", lambda ffprobe, url, etag: "0:1")
    monkeypatch.setattr(pm, "probe_output", lambda ffprobe, path: {"codec": "hevc", "transfer": "arib-std-b67",
                                                                     "duration_s": 8.0})


def test_dry_run_reports_and_never_leases(tmp_path):
    server = FakeServer([JOB])
    worker, imported = _worker(tmp_path, server, mode="dry_run")
    assert worker.run_once() == "dry_run"
    assert [c[0] for c in server.calls] == ["/preview"]
    assert json.loads((tmp_path / "state" / "dry_run_report.json").read_text())["count"] == 2
    assert imported == []


def test_import_reports_uuid_and_respects_the_lot_cap(tmp_path, fake_media):
    server = FakeServer([JOB, {**JOB, "job_id": 8, "dive_id": 43, "filename_stem": "diveanalyser-mirror-43"}])
    worker, imported = _worker(tmp_path, server, max_total=1)
    assert worker.run_once() == "imported"
    complete = server.calls[-1]
    assert complete[0] == "/7/complete"
    assert complete[1] == {"lease_token": "tok", "local_uuid": LOCAL_UUID, "sha256": pm.hashlib.sha256(b"clip").hexdigest(),
                           "size_bytes": 4, "caption_applied": True}
    assert not list((tmp_path / "tmp" / "photos-mirror").iterdir())
    assert worker.run_once() == "lot_complete"
    assert imported == ["diveanalyser-mirror-42.mp4"]


def test_releasing_the_same_dive_reports_without_importing_again(tmp_path, fake_media):
    server = FakeServer([JOB, {**JOB, "job_id": 9, "lease_token": "tok2"}])
    worker, imported = _worker(tmp_path, server)
    worker.run_once()
    assert worker.run_once() == "imported"
    assert server.calls[-1][0] == "/9/complete" and server.calls[-1][1]["local_uuid"] == LOCAL_UUID
    assert imported == ["diveanalyser-mirror-42.mp4"]


def test_interrupted_import_is_found_in_photos_instead_of_reimported(tmp_path, fake_media):
    pm.Ledger(tmp_path / "state").put(42, status="importing", sha256="c" * 64, size_bytes=4)
    server = FakeServer([JOB])
    worker, imported = _worker(tmp_path, server, finder=lambda name: [LOCAL_UUID])
    assert worker.run_once() == "imported"
    assert imported == [] and server.calls[-1][1]["local_uuid"] == LOCAL_UUID

    pm.Ledger(tmp_path / "state").put(42, status="importing")
    server = FakeServer([JOB])
    worker, _ = _worker(tmp_path, server, finder=lambda name: [LOCAL_UUID, "X"])
    assert worker.run_once() == "failed"
    assert server.calls[-1][1]["error"] == "several_copies_in_photos"


def test_failures_are_released_with_defer_flag(tmp_path, monkeypatch, fake_media):
    def failing_importer(path, creation_date):
        raise pm.MirrorError("photos_import_timeout")
    server = FakeServer([JOB])
    worker, _ = _worker(tmp_path, server, importer=failing_importer)
    assert worker.run_once() == "failed"
    assert server.calls[-1] == ("/7/fail", {"lease_token": "tok", "error": "photos_import_timeout", "defer": False})

    monkeypatch.setattr(pm.shutil, "disk_usage", lambda p: NS(free=0))
    server = FakeServer([{**JOB, "dive_id": 43, "filename_stem": "diveanalyser-mirror-43"}])
    worker, _ = _worker(tmp_path, server)
    assert worker.run_once() == "failed"
    assert server.calls[-1][1] == {"lease_token": "tok", "error": "low_disk", "defer": True}


def test_job_with_foreign_filename_is_refused(tmp_path, fake_media):
    server = FakeServer([{**JOB, "filename_stem": "IMG_2651"}])
    worker, imported = _worker(tmp_path, server)
    assert worker.run_once() == "failed" and imported == []


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_real_stream_copy_keeps_hevc_and_drops_location(tmp_path):
    source = tmp_path / "src.mov"
    made = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=4",
                           "-c:v", "libx265", "-x265-params", "keyint=30:log-level=none", "-tag:v", "hvc1",
                           "-metadata", "location=+48.8566+002.3522/", str(source)], capture_output=True)
    if made.returncode:
        pytest.skip("ffmpeg without libx265")
    out = tmp_path / "diveanalyser-mirror-1.mp4"
    assert pm.pick_audio("ffprobe", str(source), None) is None
    cmd = _cmd(source_url=str(source), source_etag=None, start_s=1.0, end_s=2.0, out_path=out, audio_map=None)
    assert subprocess.run(cmd, capture_output=True).returncode == 0
    info = pm.probe_output("ffprobe", out)
    assert info["codec"] == "hevc" and info["duration_s"] >= 1.0
