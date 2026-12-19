import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from src import photos_mirror as pm
from src.config import PhotosMirrorConfig

LOCAL_UUID = "0F1E2D3C-4B5A-6978-8796-A5B4C3D2E1F0"
META = {"title": "101B · Plongeon avant carpé · 3 m", "caption": "101B G/M 3m\nEnvol G · Entrée M",
        "keywords": ["DiveAnalyser", "Avant", "Carpé", "3 m", "Note G"], "favorite": True, "sha256": "d" * 64}
JOB = {"kind": "import", "job_id": 7, "dive_id": 42, "lease_token": "tok", "start_s": 60.0, "end_s": 66.0,
       "source_url": "https://b2.example/inbox/IMG_1.MOV?sig", "source_etag": "etag-v1",
       "video_codec": "hevc", "creation_date": "2026-11-25T17:01:00+00:00",
       "metadata": META, "filename_stem": "diveanalyser-mirror-42"}
POOL = {"iso6709": "+48.8566+002.3522+035.000/", "latitude": 48.8566, "longitude": 2.3522, "altitude": 35.0}


def _cmd(**overrides):
    args = dict(ffmpeg_path="ffmpeg", source_url=JOB["source_url"], source_etag="etag-v1", start_s=60.0,
                end_s=66.0, margin_s=1.0, out_path=Path("/tmp/x.mp4"), metadata=META,
                creation_date="2026-11-25T18:01:00+01:00", video_codec="hevc")
    args.update(overrides)
    return pm.build_cut_command(**args)


def test_cut_is_a_stream_copy_with_only_our_metadata():
    cmd = _cmd()
    assert cmd[cmd.index("-c") + 1] == "copy"
    assert "libx264" not in cmd and "-vf" not in cmd
    assert cmd[cmd.index("-ss") + 1] == "59.000" and cmd[cmd.index("-t") + 1] == "8.000"
    assert cmd[cmd.index("-map_metadata") + 1] == "-1"
    assert "creation_time=2026-11-25T17:01:00.000000Z" in cmd
    assert "com.apple.quicktime.title=101B · Plongeon avant carpé · 3 m" in cmd
    assert "com.apple.quicktime.description=101B G/M 3m\nEnvol G · Entrée M" in cmd
    assert "com.apple.quicktime.keywords=DiveAnalyser,Avant,Carpé,3 m,Note G" in cmd
    assert not any("ISO6709" in arg for arg in cmd)
    assert f"com.apple.quicktime.location.ISO6709={POOL['iso6709']}" in _cmd(location=POOL)
    assert cmd[cmd.index("-tag:v") + 1] == "hvc1"
    assert 'If-Match: "etag-v1"\r\n' in cmd
    assert "-tag:v" not in _cmd(video_codec="h264")
    assert "0:a:0?" in cmd and "0:a:0?" not in _cmd(audio_map=None) and "0:1" in _cmd(audio_map="0:1")
    early = _cmd(start_s=0.4)
    assert early[early.index("-ss") + 1] == "0.000"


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
    import asyncio
    from src.photos_reader import PhotosReader
    reader = PhotosReader.__new__(PhotosReader)
    common = dict(description="101B G 3m", date=None, path=None, ismissing=True, duration=5, width=1, height=1,
                  incloud=False, hidden=False)
    photos = [NS(uuid="a", original_filename="IMG_1.MOV", filename="a.mov", **common),
              NS(uuid="b", original_filename="diveanalyser-mirror-9.mp4", filename="b.mp4", **common)]
    reader.db = NS(photos=lambda **kw: photos)
    reader._refresh_database = lambda: None
    records = asyncio.run(reader.get_captioned_catalog_records())
    assert [r["agent_local_uuid"] for r in records] == ["a"]


def test_config_defaults_off_and_validates():
    assert PhotosMirrorConfig().mode == "off"
    with pytest.raises(ValueError):
        PhotosMirrorConfig(mode="delete")
    with pytest.raises(ValueError):
        PhotosMirrorConfig(max_total=-1)


@pytest.mark.parametrize("written, mode", [("off", "off"), ('"off"', "off"), ("import", "import"), (None, "off")])
def test_bare_yaml_off_still_means_off(tmp_path, monkeypatch, written, mode):
    from src.config import Config
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "Pictures" / "Photos Library.photoslibrary").mkdir(parents=True)
    path = tmp_path / "config.yaml"
    path.write_text(f"server:\n  url: https://192.168.1.57:8000\n  api_key: {'a' * 44}\n"
                    + (f"photos_mirror:\n  mode: {written}\n" if written else ""))
    assert Config.from_file(str(path)).photos_mirror.mode == mode


@pytest.mark.parametrize("value,expected", [
    ("+48.8566+002.3522+035.000/", (48.8566, 2.3522)),
    ("-33.8688+151.2093/", (-33.8688, 151.2093)),
    ("+00.0000+000.0000/", None), ("+91.0+000.1/", None), ("garbage", None), (None, None),
])
def test_iso6709_parsing(value, expected):
    parsed = pm.parse_iso6709(value)
    assert (None if parsed is None else (parsed["latitude"], parsed["longitude"])) == expected


@pytest.mark.parametrize("bad", [{**META, "keywords": "x"}, {**META, "favorite": "yes"}, {**META, "sha256": "x"},
                                 {**META, "caption": ""}, {**META, "title": "a\x1eb"}, None])
def test_metadata_is_validated(bad):
    with pytest.raises(pm.MirrorError):
        pm.validate_metadata(bad)


def test_applescript_gets_values_as_arguments_and_checks_readback(monkeypatch):
    seen = {}

    def run(cmd, input, **kwargs):
        seen["cmd"], seen["script"] = cmd, input
        readback = [META["title"], META["caption"].replace("\n", "\r"), *reversed(META["keywords"])]
        return NS(returncode=0, stderr="", stdout=pm.SEP.join(readback) + "\n")

    monkeypatch.setattr(pm.subprocess, "run", run)
    pm.apply_text(LOCAL_UUID, META)
    assert seen["cmd"][:5] == ["osascript", "-", f"{LOCAL_UUID}/L0/001", "0", ""]
    assert META["title"] not in seen["script"]
    pm.apply_text(LOCAL_UUID, META, expected="101B G 3m\rnote")
    assert seen["cmd"][3:6] == ["1", "101B G 3m\rnote", META["title"]]

    # Edited on the iPhone between the read and the write: the script writes nothing.
    monkeypatch.setattr(pm.subprocess, "run", lambda cmd, input, **kw: NS(
        returncode=0, stderr="", stdout="\x1fchanged\n"))
    with pytest.raises(pm.MirrorError, match="edited_in_photos"):
        pm.apply_text(LOCAL_UUID, META, expected="101B G 3m")

    monkeypatch.setattr(pm.subprocess, "run", lambda cmd, input, **kw: NS(returncode=0, stderr="", stdout="other"))
    with pytest.raises(pm.MirrorError, match="readback"):
        pm.apply_text(LOCAL_UUID, META)
    monkeypatch.setattr(pm.subprocess, "run", lambda cmd, input, **kw: NS(
        returncode=1, stderr="Not authorized to send Apple events to Photos. (-1743)", stdout=""))
    with pytest.raises(pm.MirrorError, match="not_allowed"):
        pm.apply_text(LOCAL_UUID, META)


class FakeServer:
    def __init__(self, jobs, edit_outcome="applied"):
        self.jobs = list(jobs)
        self.calls = []
        self.edit_outcome = edit_outcome

    def __call__(self, path, payload):
        self.calls.append((path, payload))
        if path == "/preview":
            return {"count": 2, "items": [{"dive_id": 1}, {"dive_id": 2}]}
        if path == "/caption-edits":
            return {"results": [{"local_uuid": e["local_uuid"], "outcome": self.edit_outcome}
                                for e in payload["edits"]]}
        if path == "/lease":
            usable = [j for j in self.jobs if not payload.get("updates_only") or j.get("kind") == "update"]
            if payload.get("dive_ids") is not None:
                usable = [j for j in usable if j.get("kind") == "update" or j["dive_id"] in payload["dive_ids"]]
            if not usable:
                return {"job": None}
            self.jobs.remove(usable[0])
            return {"job": usable[0]}
        return {"status": "ok"}


def _worker(tmp_path, server, mode="import", max_total=5, importer=None, finder=None, text_error=None,
            captions=None, probe=None):
    config = NS(photos_mirror=PhotosMirrorConfig(mode=mode, max_total=max_total),
                media=NS(temp_dir=str(tmp_path / "tmp"), ffmpeg_path="ffmpeg", ffprobe_path="ffprobe"),
                photos=NS(library_path="/nowhere"), agent=NS(id="mac-media-01"))
    imported, texts, favorites = [], [], []

    def default_importer(path, creation_date, favorite, location):
        assert path.name == "diveanalyser-mirror-42.mp4" and path.read_bytes() == b"clip"
        imported.append((path.name, favorite, location))
        return LOCAL_UUID

    def text_writer(uuid, meta, expected=None):
        if text_error:
            raise pm.MirrorError(text_error)
        texts.append((uuid, meta["title"]))

    worker = pm.PhotosMirror(config, post=server, importer=importer or default_importer,
                             finder=finder or (lambda name: []), text_writer=text_writer,
                             favorite_setter=lambda uuid, fav: favorites.append((uuid, fav)),
                             caption_reader=lambda uuids: {u: c for u, c in (captions or {}).items() if u in uuids},
                             caption_probe=probe or (lambda uuid: META["caption"]),
                             root=tmp_path / "state")
    worker.texts, worker.favorites = texts, favorites
    return worker, imported


@pytest.fixture
def fake_media(monkeypatch):
    def run(cmd, **kwargs):
        Path(cmd[-1]).write_bytes(b"clip")
        return NS(returncode=0, stderr=b"")
    monkeypatch.setattr(pm.subprocess, "run", run)
    monkeypatch.setattr(pm, "probe_source", lambda ffprobe, url, etag: ("0:1", POOL))
    monkeypatch.setattr(pm, "probe_output", lambda ffprobe, path, location=None: {
        "codec": "hevc", "transfer": "arib-std-b67", "duration_s": 8.0})


def test_dry_run_reports_and_never_leases(tmp_path):
    server = FakeServer([JOB])
    worker, imported = _worker(tmp_path, server, mode="dry_run")
    assert worker.run_once() == "dry_run"
    assert [c[0] for c in server.calls] == ["/preview"]
    assert json.loads((tmp_path / "state" / "dry_run_report.json").read_text())["count"] == 2
    assert imported == []


def test_import_sets_everything_and_respects_the_lot_cap(tmp_path, fake_media):
    server = FakeServer([JOB, {**JOB, "job_id": 8, "dive_id": 43, "filename_stem": "diveanalyser-mirror-43"}])
    worker, imported = _worker(tmp_path, server, max_total=1)
    assert worker.run_once() == "imported"
    assert server.calls[0] == ("/lease", {"updates_only": False})
    assert server.calls[-1] == ("/7/complete", {
        "lease_token": "tok", "local_uuid": LOCAL_UUID, "sha256": pm.hashlib.sha256(b"clip").hexdigest(),
        "size_bytes": 4, "metadata_sha256": "d" * 64})
    assert imported == [("diveanalyser-mirror-42.mp4", True, POOL)]
    assert worker.texts == [(LOCAL_UUID, META["title"])]
    assert not list((tmp_path / "tmp" / "photos-mirror").iterdir())
    # Lot done: only metadata updates are asked for.
    assert worker.run_once() == "lot_complete"
    assert server.calls[-1] == ("/lease", {"updates_only": True})


def test_interrupted_import_is_still_finished_at_the_lot_cap(tmp_path, fake_media):
    pm.Ledger(tmp_path / "state").put(42, status="importing", sha256="c" * 64, size_bytes=4)
    server = FakeServer([{**JOB, "job_id": 8, "dive_id": 43, "filename_stem": "diveanalyser-mirror-43"}, JOB])
    worker, imported = _worker(tmp_path, server, max_total=1, finder=lambda name: [LOCAL_UUID])
    assert worker.run_once() == "imported"
    assert server.calls[0] == ("/lease", {"updates_only": False, "dive_ids": [42]})
    assert server.calls[-1][0] == "/7/complete" and imported == []
    assert worker.run_once() == "lot_complete"
    assert server.calls[-1] == ("/lease", {"updates_only": True})


def test_text_refused_still_imports_and_leaves_metadata_pending(tmp_path, fake_media):
    server = FakeServer([JOB])
    worker, imported = _worker(tmp_path, server, text_error="applescript_not_allowed")
    assert worker.run_once() == "imported"
    assert server.calls[-1][0] == "/7/complete" and server.calls[-1][1]["metadata_sha256"] is None
    assert len(imported) == 1


def test_update_job_sets_favorite_and_text_then_acknowledges(tmp_path):
    update = {"kind": "update", "job_id": 7, "dive_id": 42, "lease_token": "tok", "local_uuid": LOCAL_UUID,
              "metadata": {**META, "favorite": False, "sha256": "e" * 64}}
    server = FakeServer([update])
    worker, imported = _worker(tmp_path, server)
    assert worker.run_once() == "updated"
    assert worker.favorites == [(LOCAL_UUID, False)] and worker.texts == [(LOCAL_UUID, META["title"])]
    assert server.calls[-1] == ("/7/metadata", {"lease_token": "tok", "metadata_sha256": "e" * 64})
    assert imported == []

    server = FakeServer([update])
    worker, _ = _worker(tmp_path, server, text_error="applescript_timeout")
    assert worker.run_once() == "failed"
    assert server.calls[-1] == ("/7/fail", {"lease_token": "tok", "error": "applescript_timeout", "defer": True})


def test_releasing_the_same_dive_reports_without_importing_again(tmp_path, fake_media):
    server = FakeServer([JOB, {**JOB, "job_id": 9, "lease_token": "tok2"}])
    worker, imported = _worker(tmp_path, server)
    worker.run_once()
    assert worker.run_once() == "imported"
    assert server.calls[-1][0] == "/9/complete" and server.calls[-1][1]["local_uuid"] == LOCAL_UUID
    assert len(imported) == 1


def test_interrupted_import_is_found_in_photos_instead_of_reimported(tmp_path, fake_media):
    pm.Ledger(tmp_path / "state").put(42, status="importing", sha256="c" * 64, size_bytes=4)
    server = FakeServer([JOB])
    worker, imported = _worker(tmp_path, server, finder=lambda name: [LOCAL_UUID])
    assert worker.run_once() == "imported"
    assert imported == [] and server.calls[-1][1]["local_uuid"] == LOCAL_UUID
    # Text state is unknown after a crash: leave it to an update job.
    assert server.calls[-1][1]["metadata_sha256"] is None

    pm.Ledger(tmp_path / "state").put(42, status="importing")
    server = FakeServer([JOB])
    worker, _ = _worker(tmp_path, server, finder=lambda name: [LOCAL_UUID, "X"])
    assert worker.run_once() == "failed"
    assert server.calls[-1][1]["error"] == "several_copies_in_photos"


def test_failures_are_released_with_defer_flag(tmp_path, monkeypatch, fake_media):
    def failing_importer(path, creation_date, favorite, location):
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


def test_unexpected_error_still_releases_the_lease(tmp_path, fake_media):
    def broken_importer(path, creation_date, favorite, location):
        raise RuntimeError("boom")
    server = FakeServer([JOB])
    worker, _ = _worker(tmp_path, server, importer=broken_importer)
    assert worker.run_once() == "failed"
    assert server.calls[-1] == ("/7/fail", {"lease_token": "tok", "error": "unexpected_RuntimeError", "defer": False})


def test_job_with_foreign_filename_is_refused(tmp_path, fake_media):
    server = FakeServer([{**JOB, "filename_stem": "IMG_2651"}])
    worker, imported = _worker(tmp_path, server)
    assert worker.run_once() == "failed" and imported == []


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not installed")
def test_real_stream_copy_keeps_hevc_texts_and_the_recording_location(tmp_path):
    source = tmp_path / "src.mov"
    made = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30:duration=4",
                           "-c:v", "libx265", "-x265-params", "keyint=30:log-level=none", "-tag:v", "hvc1",
                           "-movflags", "use_metadata_tags",
                           "-metadata", f"com.apple.quicktime.location.ISO6709={POOL['iso6709']}", str(source)],
                          capture_output=True)
    if made.returncode:
        pytest.skip("ffmpeg without libx265")
    audio, location = pm.probe_source("ffprobe", str(source), None)
    assert audio is None and location["latitude"] == 48.8566
    out = tmp_path / "diveanalyser-mirror-1.mp4"
    cmd = _cmd(source_url=str(source), source_etag=None, start_s=1.0, end_s=2.0, out_path=out, audio_map=None,
               location=location)
    assert subprocess.run(cmd, capture_output=True).returncode == 0
    info = pm.probe_output("ffprobe", out, location)
    assert info["codec"] == "hevc" and info["duration_s"] >= 1.0
    with pytest.raises(pm.MirrorError, match="location"):
        pm.probe_output("ffprobe", out, None)
    tags = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format_tags", "-of", "json",
                                      str(out)], capture_output=True, text=True).stdout)["format"]["tags"]
    assert tags["com.apple.quicktime.title"] == META["title"]
    assert tags["com.apple.quicktime.keywords"] == "DiveAnalyser,Avant,Carpé,3 m,Note G"


UPDATE = {"kind": "update", "job_id": 7, "dive_id": 42, "lease_token": "tok", "local_uuid": LOCAL_UUID,
          "metadata": {**META, "caption": "101B G 3m", "sha256": "e" * 64}}


def _copy_in_ledger(tmp_path, **fields):
    pm.Ledger(tmp_path / "state").put(42, status="imported", local_uuid=LOCAL_UUID, reported=True, **fields)


def test_caption_edited_in_photos_is_reported_once_with_what_was_there_before(tmp_path):
    _copy_in_ledger(tmp_path, caption_seen="101B G 3m")
    server = FakeServer([])
    worker, _ = _worker(tmp_path, server, captions={
        LOCAL_UUID: ("101B P 3m\r ", "2026-12-09T21:00:00+00:00"),
        "11111111-2222-3333-4444-555555555555": ("not ours", None)})
    assert worker.scan_captions(pm.Ledger(tmp_path / "state")) == 1
    assert server.calls == [("/caption-edits", {"edits": [{
        "local_uuid": LOCAL_UUID, "caption": "101B P 3m", "previous": "101B G 3m",
        "edited_at": "2026-12-09T21:00:00+00:00"}]})]
    assert pm.Ledger(tmp_path / "state").get(42)["caption_seen"] == "101B P 3m"
    # Seen now: nothing more to report until Photos changes again.
    assert worker.scan_captions(pm.Ledger(tmp_path / "state")) == 0 and len(server.calls) == 1


def test_copy_without_a_known_caption_is_asked_about_until_the_server_can_tell(tmp_path):
    _copy_in_ledger(tmp_path)
    server = FakeServer([], edit_outcome="pending")
    worker, _ = _worker(tmp_path, server, captions={LOCAL_UUID: ("101B G 3m", None)})
    worker.scan_captions(pm.Ledger(tmp_path / "state"))
    assert server.calls[-1][1]["edits"][0]["previous"] is None
    assert "caption_seen" not in pm.Ledger(tmp_path / "state").get(42)
    server.edit_outcome = "unchanged"
    worker.scan_captions(pm.Ledger(tmp_path / "state"))
    assert pm.Ledger(tmp_path / "state").get(42)["caption_seen"] == "101B G 3m"


def test_scan_runs_before_leasing_and_at_most_every_ten_minutes(tmp_path):
    _copy_in_ledger(tmp_path, caption_seen="101B G 3m")
    server = FakeServer([])
    worker, _ = _worker(tmp_path, server, captions={LOCAL_UUID: ("101B P 3m", None)})
    worker.run_once()
    assert [c[0] for c in server.calls] == ["/caption-edits", "/lease"]
    worker.run_once()
    assert [c[0] for c in server.calls] == ["/caption-edits", "/lease", "/lease"]


def test_update_never_overwrites_an_unreported_photos_edit(tmp_path):
    _copy_in_ledger(tmp_path, caption_seen="101B G 3m")
    server = FakeServer([UPDATE])
    worker, _ = _worker(tmp_path, server, probe=lambda uuid: "101B P 3m\nmodifié sur l'iPhone")
    worker._last_caption_scan = pm.time.monotonic()
    assert worker.run_once() == "failed"
    assert server.calls[-1] == ("/7/fail", {"lease_token": "tok", "error": "edited_in_photos", "defer": True})
    assert worker.texts == [] and worker.favorites == []
    # The next pass reports the edit before anything else.
    assert worker._last_caption_scan == float("-inf")


def test_update_records_the_caption_it_wrote(tmp_path):
    _copy_in_ledger(tmp_path, caption_seen="101B G 3m")
    server = FakeServer([{**UPDATE, "metadata": {**UPDATE["metadata"], "caption": "101B P 3m"}}])
    worker, _ = _worker(tmp_path, server, probe=lambda uuid: "101B G 3m\r")
    worker._last_caption_scan = pm.time.monotonic()
    assert worker.run_once() == "updated"
    assert pm.Ledger(tmp_path / "state").get(42)["caption_seen"] == "101B P 3m"


def test_update_without_a_known_caption_reports_a_photos_edit_first(tmp_path):
    # First text write failed (or the copy predates the scan): no caption_seen yet.
    _copy_in_ledger(tmp_path)
    server = FakeServer([UPDATE])
    worker, _ = _worker(tmp_path, server, probe=lambda uuid: "101B P 3m\nmodifié sur l'iPhone")
    worker._last_caption_scan = pm.time.monotonic()
    assert worker.run_once() == "failed"
    assert server.calls[-1] == ("/7/fail", {"lease_token": "tok", "error": "edited_in_photos", "defer": True})
    assert worker.texts == [] and worker._last_caption_scan == float("-inf")

    # Photos already shows the app's text: nothing to report, the update goes ahead.
    server = FakeServer([UPDATE])
    worker, _ = _worker(tmp_path, server, probe=lambda uuid: "101B G 3m")
    worker._last_caption_scan = pm.time.monotonic()
    assert worker.run_once() == "updated"
    assert pm.Ledger(tmp_path / "state").get(42)["caption_seen"] == "101B G 3m"


def test_update_without_a_ledger_entry_adopts_the_copy_and_reports_its_edit(tmp_path):
    server = FakeServer([UPDATE])
    worker, _ = _worker(tmp_path, server, probe=lambda uuid: "101B P 3m",
                        captions={LOCAL_UUID: ("101B P 3m", None)})
    worker._last_caption_scan = pm.time.monotonic()
    assert worker.run_once() == "failed"
    assert server.calls[-1] == ("/7/fail", {"lease_token": "tok", "error": "edited_in_photos", "defer": True})
    assert worker.texts == []
    entry = pm.Ledger(tmp_path / "state").get(42)
    assert (entry["status"], entry["local_uuid"], entry["reported"]) == ("imported", LOCAL_UUID, True)
    # The next pass reports it with no known previous caption.
    worker.run_once()
    assert server.calls[-2] == ("/caption-edits", {"edits": [{
        "local_uuid": LOCAL_UUID, "caption": "101B P 3m", "previous": None, "edited_at": None}]})


def test_update_defers_an_edit_arriving_between_the_check_and_the_write(tmp_path):
    _copy_in_ledger(tmp_path, caption_seen="101B G 3m")
    server = FakeServer([UPDATE])
    worker, _ = _worker(tmp_path, server, probe=lambda uuid: "101B G 3m\r")
    calls = []

    def guarded_writer(uuid, meta, expected=None):
        calls.append(expected)
        raise pm.MirrorError("edited_in_photos")

    worker.text_writer = guarded_writer
    worker._last_caption_scan = pm.time.monotonic()
    assert worker.run_once() == "failed"
    # The write is guarded by the exact caption just read.
    assert calls == ["101B G 3m\r"]
    assert server.calls[-1] == ("/7/fail", {"lease_token": "tok", "error": "edited_in_photos", "defer": True})
    assert worker._last_caption_scan == float("-inf")
    assert pm.Ledger(tmp_path / "state").get(42)["caption_seen"] == "101B G 3m"


# -- shared albums ---------------------------------------------------------

SHARED = {**JOB, "target": "shared:41"}


def _poster(tmp_path, server, *, runner=None, max_total=5, mode="import", clock=lambda: 1000.0):
    from src.config import SharedAlbumTarget
    target = SharedAlbumTarget(diver_id=41, shortcut="DiveAnalyser King Louis", max_total=max_total)
    config = NS(photos_mirror=PhotosMirrorConfig(mode=mode, shared_albums=[target]),
                media=NS(temp_dir=str(tmp_path / "tmp"), ffmpeg_path="ffmpeg", ffprobe_path="ffprobe"),
                photos=NS(library_path="/nowhere"), agent=NS(id="mac-media-01"))
    posted = []

    def default_runner(target, video, comment):
        posted.append((target.shortcut, video.name, video.read_bytes(), comment.read_text()))

    poster = pm.SharedAlbumPoster(config, target, post=server, runner=runner or default_runner,
                                  root=tmp_path / "state", clock=clock)
    return poster, posted


def test_config_reads_shared_albums():
    assert PhotosMirrorConfig(shared_albums=[{"diver_id": 41, "shortcut": "S"}]).shared_albums[0].max_total == 5
    with pytest.raises(ValueError, match="twice"):
        PhotosMirrorConfig(shared_albums=[{"diver_id": 41, "shortcut": "S"}, {"diver_id": 41, "shortcut": "T"}])
    with pytest.raises(ValueError, match="shortcut"):
        PhotosMirrorConfig(shared_albums=[{"diver_id": 41, "shortcut": " "}])


def test_shared_post_runs_the_shortcut_with_clip_and_comment(tmp_path, fake_media):
    server = FakeServer([SHARED, {**SHARED, "job_id": 8, "dive_id": 43, "filename_stem": "diveanalyser-mirror-43"}])
    poster, posted = _poster(tmp_path, server, max_total=1)
    assert poster.run_once() == "imported"
    assert server.calls[0] == ("/lease", {"target": "shared:41", "updates_only": False})
    assert posted == [("DiveAnalyser King Louis", "diveanalyser-mirror-42.mp4", b"clip",
                       f"{META['title']}\n{META['caption']}")]
    assert server.calls[-1] == ("/7/complete", {
        "lease_token": "tok", "local_uuid": None, "sha256": pm.hashlib.sha256(b"clip").hexdigest(),
        "size_bytes": 4, "metadata_sha256": "d" * 64})
    assert not list((tmp_path / "state" / "shared-41" / "pending").iterdir())
    # Its own ledger and cap, apart from the library copies.
    assert (tmp_path / "state" / "shared-41" / "ledger.json").exists()
    assert not (tmp_path / "state" / "ledger.json").exists()
    calls = len(server.calls)
    assert poster.run_once() == "lot_complete" and len(server.calls) == calls


def test_shared_post_file_has_no_caption(tmp_path, monkeypatch):
    cmds = []

    def run(cmd, **kwargs):
        cmds.append(cmd)
        Path(cmd[-1]).write_bytes(b"x")
        return NS(returncode=0, stderr=b"")
    monkeypatch.setattr(pm.subprocess, "run", run)
    monkeypatch.setattr(pm, "probe_source", lambda ffprobe, url, etag: ("0:1", POOL))
    monkeypatch.setattr(pm, "probe_output", lambda ffprobe, path, location=None: {"codec": "hevc"})
    poster, _posted = _poster(tmp_path, FakeServer([SHARED]))
    assert poster.run_once() == "imported"
    tags = " ".join(cmds[0])
    assert "description" not in tags and "title" not in tags and "creationdate" in tags and "ISO6709" in tags


def test_server_without_targets_never_gets_a_library_clip_posted(tmp_path, fake_media):
    server = FakeServer([JOB])  # an old server ignores `target` and leases the primary diver's dive
    poster, posted = _poster(tmp_path, server)
    assert poster.run_once() == "failed"
    assert posted == []
    assert server.calls[-1] == ("/7/fail", {"lease_token": "tok", "error": "server_ignores_target", "defer": True})


def test_failed_post_is_retried_with_the_same_bytes(tmp_path, monkeypatch):
    cuts = []

    def run(cmd, **kwargs):
        cuts.append(cmd)
        Path(cmd[-1]).write_bytes(b"clip-%d" % len(cuts))
        return NS(returncode=0, stderr=b"")
    monkeypatch.setattr(pm.subprocess, "run", run)
    monkeypatch.setattr(pm, "probe_source", lambda ffprobe, url, etag: ("0:1", POOL))
    monkeypatch.setattr(pm, "probe_output", lambda ffprobe, path, location=None: {"codec": "hevc"})
    attempts = []

    def runner(target, video, comment):
        attempts.append((video.read_bytes(), comment.read_text()))
        if len(attempts) == 1:
            raise pm.MirrorError("shortcut_failed")
    corrected = {**META, "title": "103B · Avant 1½ salto carpé · 3 m", "sha256": "e" * 64}
    server = FakeServer([SHARED, {**SHARED, "metadata": corrected}])
    poster, _ = _poster(tmp_path, server, runner=runner)
    assert poster.run_once() == "failed"
    assert server.calls[-1] == ("/7/fail", {"lease_token": "tok", "error": "shortcut_failed", "defer": False})
    assert poster.run_once() == "imported"
    # Cut once; the retry handed the poster the very same file, so it can tell it was already sent.
    first = (b"clip-1", f"{META['title']}\n{META['caption']}")
    # Even after a correction in the app, the retry hands the first text with the first bytes.
    assert len(cuts) == 1 and attempts == [first, first]
    assert server.calls[-1][1]["sha256"] == pm.hashlib.sha256(b"clip-1").hexdigest()


def test_expired_icloud_session_defers_without_using_an_attempt(tmp_path, fake_media, monkeypatch):
    from src.config import SharedAlbumTarget
    target = SharedAlbumTarget(diver_id=41, album="King Louis", command=["/bin/post", "{video}", "{comment}", "{album}"])
    monkeypatch.setattr(pm.subprocess, "run", lambda cmd, **kw: NS(
        returncode=1, stdout="", stderr="Connexion iCloud absente ou expirée. Relancer avec --login.\n"))
    with pytest.raises(pm.MirrorError) as caught:
        pm.run_poster(target, Path("/v.mp4"), Path("/c.txt"))
    assert caught.value.reason == "icloud_login_required" and caught.value.defer


def test_shared_dry_run_writes_its_own_report(tmp_path):
    server = FakeServer([SHARED])
    poster, posted = _poster(tmp_path, server, mode="dry_run")
    assert poster.run_once() == "dry_run"
    assert server.calls == [("/preview", {"target": "shared:41"})]
    assert (tmp_path / "state" / "shared-41" / "dry_run_report.json").exists()


def test_post_command_runs_the_shortcut_or_the_configured_command():
    from src.config import SharedAlbumTarget
    shortcut = SharedAlbumTarget(diver_id=41, shortcut="S")
    assert pm.post_command(shortcut, Path("/v.mp4"), Path("/c.txt")) == [
        "shortcuts", "run", "S", "--input-path", "/v.mp4", "--input-path", "/c.txt"]
    command = SharedAlbumTarget(diver_id=41, album="King Louis", command=["/bin/post", "{video}", "{comment}", "{album}"])
    assert pm.post_command(command, Path("/v.mp4"), Path("/c.txt")) == ["/bin/post", "/v.mp4", "/c.txt", "King Louis"]
    with pytest.raises(ValueError, match="one of them"):
        SharedAlbumTarget(diver_id=41)
    with pytest.raises(ValueError, match="video"):
        SharedAlbumTarget(diver_id=41, command=["/bin/post"])
