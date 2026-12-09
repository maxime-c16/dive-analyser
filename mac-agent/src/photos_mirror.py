"""Copy the primary diver's app-only clips back into Apple Photos.

The server leases one dive at a time. This worker re-cuts it from the
original session recording with a stream copy (HEVC/HDR kept, no re-encode),
imports it with PhotoKit into a dedicated album, and reports the new Photos
UUID so video sync ignores the copy.

Duplicate protection, strongest first:
1. Every imported file is named `diveanalyser-mirror-<dive_id>.mp4`. Photos
   keeps that original filename, and PhotosReader skips such assets, so no
   sync, catalog or ingest path ever sees them, even after a crash.
2. The server maps the reported UUID to the dive and `/videos/sync` ignores it.
3. A local ledger keyed by dive id: a re-leased dive is never imported twice.

Adding to Photos needs no confirmation dialog; removing does. Mode `import`
is therefore capped by `max_total` (ledger count), one clip per pass.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

FILENAME_PREFIX = "diveanalyser-mirror-"
STEM_RE = re.compile(r"^diveanalyser-mirror-[0-9]{1,12}$")
UUID_RE = re.compile(r"^[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}$")
MIN_FREE_BYTES = 2 * 1024**3
CUT_TIMEOUT_SECONDS = 300
HELPER_TIMEOUT_SECONDS = 120
MAX_CLIP_SECONDS = 120


class MirrorError(RuntimeError):
    def __init__(self, reason: str, *, defer: bool = False):
        super().__init__(reason)
        self.reason = reason[:240]
        self.defer = defer


def is_mirror_filename(name: Optional[str]) -> bool:
    return bool(name) and str(name).lower().startswith(FILENAME_PREFIX)


def is_mirror_photo(photo: Any) -> bool:
    """True for our own copies; every library scan must skip them."""
    return is_mirror_filename(getattr(photo, "original_filename", None))


def state_root() -> Path:
    return Path.home() / ".diveanalyzer" / "photos-mirror"


def atomic_json(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".mirror-")
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(document, stream, indent=1, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class Ledger:
    """dive_id -> {status: importing|imported, local_uuid, sha256, size_bytes, reported}."""

    def __init__(self, root: Path):
        self.path = root / "ledger.json"
        self.items: dict[str, dict] = json.loads(self.path.read_text()) if self.path.exists() else {}

    def get(self, dive_id: int) -> Optional[dict]:
        return self.items.get(str(dive_id))

    def put(self, dive_id: int, **fields) -> None:
        self.items[str(dive_id)] = {**self.items.get(str(dive_id), {}), **fields}
        atomic_json(self.path, self.items)

    def imported_count(self) -> int:
        # An interrupted import may exist in Photos, so it counts too.
        return sum(1 for item in self.items.values() if item.get("status") in ("imported", "importing"))


def _if_match_header(etag: Optional[str]) -> list[str]:
    clean = str(etag or "").strip().strip('"').replace("\r", "").replace("\n", "")
    return ["-headers", f'If-Match: "{clean}"\r\n'] if clean else []


def build_cut_command(*, ffmpeg_path: str, source_url: str, source_etag: Optional[str], start_s: float,
                      end_s: float, margin_s: float, out_path: Path, caption: str, creation_date: str,
                      video_codec: Optional[str], audio_map: Optional[str] = "0:a:0?") -> list[str]:
    """Stream-copy cut: the iPhone HEVC/HDR bitstream is kept as is.

    MP4, not MOV: only the MP4 muxer writes the Dolby Vision configuration
    record back (checked with ffmpeg 9 on an iPhone profile 8.4 recording).
    Input seeking snaps to the previous keyframe, hence the small margin.
    Container metadata is dropped (GPS never survives), then only the date
    and caption are written back as QuickTime keys Photos reads on import.
    """
    if not (math.isfinite(start_s) and math.isfinite(end_s)) or start_s < 0 or end_s <= start_s:
        raise MirrorError("invalid_cut_window")
    if end_s - start_s > MAX_CLIP_SECONDS:
        raise MirrorError("clip_too_long")
    start = max(0.0, start_s - margin_s)
    duration = (end_s + margin_s) - start
    try:
        moment = datetime.fromisoformat(creation_date)
    except ValueError:
        raise MirrorError("invalid_creation_date") from None
    if moment.tzinfo is None:
        raise MirrorError("invalid_creation_date")
    utc = moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000Z")
    tag = ["-tag:v", "hvc1"] if (video_codec or "").lower() in ("hevc", "h265") else []
    return [
        ffmpeg_path, "-y", "-nostdin", "-v", "error",
        *_if_match_header(source_etag),
        "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", source_url,
        "-map", "0:v:0", *(["-map", audio_map] if audio_map else []),
        "-c", "copy", *tag, "-strict", "unofficial",
        "-map_metadata", "-1", "-map_chapters", "-1",
        "-metadata", f"creation_time={utc}",
        "-metadata", f"com.apple.quicktime.creationdate={moment.isoformat()}",
        "-metadata", f"com.apple.quicktime.description={caption}",
        "-movflags", "+faststart+use_metadata_tags",
        str(out_path),
    ]


def pick_audio(ffprobe_path: str, source_url: str, source_etag: Optional[str]) -> Optional[str]:
    """First conventional audio track: spatial iPhone recordings may list APAC first."""
    try:
        result = subprocess.run(
            [ffprobe_path, "-v", "error", *_if_match_header(source_etag), "-show_entries",
             "stream=index,codec_type,codec_name,codec_tag_string", "-of", "json", source_url],
            capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise MirrorError("source_probe_timeout", defer=True) from None
    if result.returncode:
        raise MirrorError("source_changed" if "412" in (result.stderr or "") else "source_probe_failed",
                          defer="412" not in (result.stderr or ""))
    streams = json.loads(result.stdout or "{}").get("streams") or []
    return next((f"0:{s['index']}" for s in streams
                 if s.get("codec_type") == "audio" and s.get("codec_name") not in (None, "none", "unknown")
                 and (s.get("codec_tag_string") or "").lower() != "apac"), None)


def probe_output(ffprobe_path: str, path: Path) -> dict:
    result = subprocess.run(
        [ffprobe_path, "-v", "error", "-show_entries",
         "stream=codec_type,codec_name,color_transfer:format=duration:format_tags",
         "-of", "json", str(path)],
        capture_output=True, text=True, timeout=30)
    if result.returncode:
        raise MirrorError("output_probe_failed")
    data = json.loads(result.stdout or "{}")
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
    duration = float((data.get("format") or {}).get("duration") or 0)
    tags = {k.lower() for k in ((data.get("format") or {}).get("tags") or {})}
    if video is None or duration < 0.5:
        raise MirrorError("output_has_no_video")
    if any("location" in k or "iso6709" in k for k in tags):
        raise MirrorError("output_kept_location")
    return {"codec": video.get("codec_name"), "transfer": video.get("color_transfer"), "duration_s": duration}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class PhotosMirror:
    def __init__(self, config, *, post=None, importer=None, finder=None, root: Optional[Path] = None):
        self.config = config
        self.options = config.photos_mirror
        self.root = root or state_root()
        self.post = post or self._post
        self.importer = importer or self._import_in_helper
        self.finder = finder or self._find_by_filename

    # -- transport -------------------------------------------------------
    def _post(self, path: str, payload: dict) -> dict:
        from .sync_client import _curl_post
        server = self.config.server
        status, body = _curl_post(server.url.rstrip("/") + "/api/v1/media/photos-mirror" + path,
                                  {"agent_id": self.config.agent.id, **payload}, server.api_key, 60,
                                  server.ca_cert_path)
        if status != 200:
            raise MirrorError(f"server_{status}", defer=True)
        return json.loads(body)

    # -- Photos -----------------------------------------------------------
    def _import_in_helper(self, path: Path, creation_date: str) -> str:
        request = {"path": str(path), "creation_date": creation_date, "album": self.options.album}
        try:
            result = subprocess.run([sys.executable, "-m", "src.photos_mirror", "--import"],
                                    cwd=Path(__file__).resolve().parent.parent, input=json.dumps(request),
                                    capture_output=True, text=True, timeout=HELPER_TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            raise MirrorError("photos_import_timeout") from None
        if result.returncode:
            reason = (result.stderr or "").strip().splitlines()[-1:] or ["photos_import_refused"]
            raise MirrorError(reason[0][:120])
        local_uuid = json.loads(result.stdout)["local_uuid"]
        if not UUID_RE.fullmatch(local_uuid):
            raise MirrorError("photos_import_bad_uuid")
        return local_uuid

    def _find_by_filename(self, filename: str) -> list[str]:
        from .ingest.canary import get_photos_db
        db = get_photos_db(self.config.photos.library_path)
        return [p.uuid for p in db.photos(movies=True, images=False)
                if (getattr(p, "original_filename", "") or "").lower() == filename.lower()]

    def _caption_applied(self, local_uuid: str, caption: str) -> Optional[bool]:
        try:
            from .ingest.canary import get_photos_db
            matches = get_photos_db(self.config.photos.library_path).photos(uuid=[local_uuid])
            return (matches[0].description or "").strip() == caption if matches else None
        except Exception:
            return None

    # -- passes -----------------------------------------------------------
    def run_once(self) -> str:
        mode = self.options.mode
        if mode == "off":
            return "off"
        if mode == "dry_run":
            report = self.post("/preview", {})
            report["generated_at"] = datetime.now(timezone.utc).isoformat()
            atomic_json(self.root / "dry_run_report.json", report)
            logger.info("Photos mirror dry run: %s clips would be imported", report.get("count"))
            return "dry_run"
        ledger = Ledger(self.root)
        if ledger.imported_count() >= self.options.max_total:
            return "lot_complete"
        job = self.post("/lease", {}).get("job")
        if not job:
            return "idle"
        try:
            self._process(job, ledger)
            return "imported"
        except MirrorError as exc:
            logger.warning("Photos mirror dive %s: %s", job.get("dive_id"), exc.reason)
            try:
                self.post(f"/{int(job['job_id'])}/fail",
                          {"lease_token": job["lease_token"], "error": exc.reason, "defer": exc.defer})
            except MirrorError:
                pass
            return "failed"

    def _complete(self, job: dict, entry: dict) -> None:
        self.post(f"/{int(job['job_id'])}/complete", {
            "lease_token": job["lease_token"], "local_uuid": entry["local_uuid"], "sha256": entry["sha256"],
            "size_bytes": entry["size_bytes"], "caption_applied": entry.get("caption_applied")})

    def _process(self, job: dict, ledger: Ledger) -> None:
        dive_id = int(job["dive_id"])
        stem = str(job["filename_stem"])
        if not STEM_RE.fullmatch(stem) or stem != f"{FILENAME_PREFIX}{dive_id}":
            raise MirrorError("invalid_filename_stem")
        filename = f"{stem}.mp4"
        entry = ledger.get(dive_id)
        if entry and entry.get("status") == "importing":
            # Crashed between the PhotoKit call and the ledger write: look it up.
            found = self.finder(filename)
            if len(found) > 1:
                raise MirrorError("several_copies_in_photos")
            if found:
                ledger.put(dive_id, status="imported", local_uuid=found[0])
                entry = ledger.get(dive_id)
            else:
                entry = None
        if entry and entry.get("status") == "imported":
            self._complete(job, entry)
            ledger.put(dive_id, reported=True)
            return

        media = self.config.media
        work = Path(media.temp_dir).expanduser() / "photos-mirror"
        work.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(work).free < MIN_FREE_BYTES:
            raise MirrorError("low_disk", defer=True)
        out = work / filename
        try:
            audio_map = pick_audio(media.ffprobe_path, job["source_url"], job.get("source_etag"))
            cmd = build_cut_command(
                ffmpeg_path=media.ffmpeg_path, source_url=job["source_url"], source_etag=job.get("source_etag"),
                start_s=float(job["start_s"]), end_s=float(job["end_s"]), margin_s=float(self.options.margin_seconds),
                out_path=out, caption=str(job["caption"]), creation_date=str(job["creation_date"]),
                video_codec=job.get("video_codec"), audio_map=audio_map)
            try:
                cut = subprocess.run(cmd, capture_output=True, timeout=CUT_TIMEOUT_SECONDS)
            except subprocess.TimeoutExpired:
                raise MirrorError("cut_timeout", defer=True) from None
            if cut.returncode:
                stderr = cut.stderr.decode("utf-8", "replace")
                raise MirrorError("source_changed" if "412" in stderr else "cut_failed")
            info = probe_output(media.ffprobe_path, out)
            sha, size = sha256_file(out), out.stat().st_size
            ledger.put(dive_id, status="importing", job_id=int(job["job_id"]), sha256=sha, size_bytes=size,
                       started_at=time.time())
            local_uuid = self.importer(out, str(job["creation_date"]))
            caption_applied = self._caption_applied(local_uuid, str(job["caption"]))
            ledger.put(dive_id, status="imported", local_uuid=local_uuid, caption_applied=caption_applied,
                       codec=info["codec"], transfer=info["transfer"], imported_at=time.time())
        finally:
            out.unlink(missing_ok=True)
        try:
            self._complete(job, ledger.get(dive_id))
            ledger.put(dive_id, reported=True)
        except MirrorError:
            # Already in Photos and in the ledger: the next lease of this dive reports it.
            logger.warning("Photos mirror dive %s imported, server report deferred", dive_id)
        logger.info("Photos mirror dive %s imported (%s, %s)", dive_id, info["codec"], info["transfer"])


async def run_photos_mirror_loop(config, stop_event: asyncio.Event) -> None:
    options = getattr(config, "photos_mirror", None)
    if options is None or options.mode == "off":
        return
    worker = PhotosMirror(config)
    while not stop_event.is_set():
        outcome = "error"
        try:
            outcome = await asyncio.to_thread(worker.run_once)
        except Exception:
            logger.exception("Photos mirror pass failed")
        # Work through a lot quickly; otherwise wait the configured interval.
        delay = 5 if outcome == "imported" else options.interval_seconds
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass


def _helper_import(request: dict) -> str:
    """Runs in a child process so a native Photos stall never blocks the agent."""
    import Photos
    from Foundation import NSDate, NSPredicate, NSRunLoop, NSURL

    if Photos.PHPhotoLibrary.authorizationStatusForAccessLevel_(Photos.PHAccessLevelReadWrite) != 3:
        raise RuntimeError("photos_read_write_permission_required")
    path = Path(request["path"])
    if not path.is_file() or not is_mirror_filename(path.name):
        raise RuntimeError("invalid_import_file")
    created = datetime.fromisoformat(request["creation_date"]).timestamp()
    album = str(request["album"])
    options = Photos.PHFetchOptions.alloc().init()
    options.setPredicate_(NSPredicate.predicateWithFormat_argumentArray_("localizedTitle == %@", [album]))
    existing = Photos.PHAssetCollection.fetchAssetCollectionsWithType_subtype_options_(
        Photos.PHAssetCollectionTypeAlbum, Photos.PHAssetCollectionSubtypeAlbumRegular, options).firstObject()
    identifiers: list[str] = []
    finished: list[tuple] = []

    def changes():
        request_ = Photos.PHAssetCreationRequest.creationRequestForAsset()
        resource_options = Photos.PHAssetResourceCreationOptions.alloc().init()
        resource_options.setOriginalFilename_(path.name)
        request_.addResourceWithType_fileURL_options_(
            Photos.PHAssetResourceTypeVideo, NSURL.fileURLWithPath_(str(path)), resource_options)
        request_.setCreationDate_(NSDate.dateWithTimeIntervalSince1970_(created))
        placeholder = request_.placeholderForCreatedAsset()
        identifiers.append(str(placeholder.localIdentifier()))
        if existing is not None:
            Photos.PHAssetCollectionChangeRequest.changeRequestForAssetCollection_(existing).addAssets_([placeholder])
        else:
            Photos.PHAssetCollectionChangeRequest.creationRequestForAssetCollectionWithTitle_(album).addAssets_(
                [placeholder])

    Photos.PHPhotoLibrary.sharedPhotoLibrary().performChanges_completionHandler_(
        changes, lambda success, error: finished.append((bool(success), str(error) if error else None)))
    deadline = time.monotonic() + 90
    while not finished and time.monotonic() < deadline:
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.1))
    if not finished:
        raise RuntimeError("photos_import_timeout")
    if not finished[0][0] or not identifiers:
        raise RuntimeError("photos_import_failed")
    return identifiers[0].split("/")[0]


if __name__ == "__main__":
    if sys.argv[1:] != ["--import"]:
        raise SystemExit("expected --import with a JSON request on stdin")
    try:
        print(json.dumps({"local_uuid": _helper_import(json.loads(sys.stdin.read(4096)))}), flush=True)
    except Exception as exc:
        print(str(exc)[:120] if str(exc).startswith("photos_") or str(exc).startswith("invalid_")
              else "photos_import_refused", file=sys.stderr)
        raise SystemExit(1)
