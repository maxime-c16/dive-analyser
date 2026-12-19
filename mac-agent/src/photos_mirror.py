"""Copy the primary diver's app-only clips back into Apple Photos.

The server leases one dive at a time. This worker re-cuts it from the
original session recording with a stream copy (HEVC/HDR and Dolby Vision
kept, no re-encode), imports it with PhotoKit into a dedicated album, and
reports the new Photos UUID so video sync ignores the copy.

What Photos gets, and how:
- capture date, favorite (perfect dive or first success), the recording's own
  GPS location and the album: PhotoKit, at import;
- title, caption and keywords: written in the file, then set and read back
  through Photos' AppleScript (PhotoKit cannot write text). If AppleScript
  is not allowed yet, the import still succeeds and the server hands the
  text out again as an update job.
Corrections made in the app later arrive as update jobs (text + favorite).
Caption edits made on the iPhone flow back: every CAPTION_SCAN_SECONDS the
worker reads its copies' captions and reports those that differ from the last
caption it wrote or saw; the server applies what changed (see
`photos_mirror_edits`). An update job never overwrites such an edit before it
has been reported.
The GPS position is read from the recording on this Mac and never sent to
the server.

Duplicate protection, strongest first:
1. Every imported file is named `diveanalyser-mirror-<dive_id>.mp4`. Photos
   keeps that original filename, and PhotosReader skips such assets, so no
   sync, catalog or ingest path ever sees them, even after a crash.
2. The server maps the reported UUID to the dive and `/videos/sync` ignores it.
3. A local ledger keyed by dive id: a re-leased dive is never imported twice.

Adding to Photos needs no confirmation dialog; removing does. Mode `import`
is therefore capped by `max_total` (ledger count), one clip per pass.

Shared albums (`shared_albums` in the config): another diver's clips are
posted to an iCloud shared album. Neither PhotoKit nor Photos' AppleScript can
add to a shared album, but Photos gives Shortcuts a "Post to Shared Album"
action, so `SharedAlbumPoster` runs a Shortcut with the clip and a comment
file. Those posts are made once and never edited; the file carries no title
or caption, so even if a scan ever saw it, it would not read as a dive.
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
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ISO6709_RE = re.compile(r"^([+-]\d{1,2}(?:\.\d+)?)([+-]\d{1,3}(?:\.\d+)?)([+-]\d+(?:\.\d+)?)?(?:CRS[^/]*)?/?$")
LOCATION_KEY = "com.apple.quicktime.location.ISO6709"
MIN_FREE_BYTES = 2 * 1024**3
CUT_TIMEOUT_SECONDS = 300
HELPER_TIMEOUT_SECONDS = 120
SCRIPT_TIMEOUT_SECONDS = 90
SHORTCUT_TIMEOUT_SECONDS = 600
POST_SETTLE_SECONDS = 900
MAX_CLIP_SECONDS = 120
MAX_TEXT = 1000
MAX_KEYWORDS = 12
SEP = "\x1e"
CAPTION_SCAN_SECONDS = 600
EDIT_BATCH = 50

# Photos' scripting dictionary: the only supported way to set title, caption
# and keywords. Values arrive as argv, never interpolated into the script.
APPLY_TEXT_SCRIPT = """on run argv
    set theId to item 1 of argv
    set guarded to (item 2 of argv) is "1"
    set expected to item 3 of argv
    set theTitle to item 4 of argv
    set theCaption to item 5 of argv
    set theKeywords to {}
    if (count of argv) > 5 then set theKeywords to items 6 thru -1 of argv
    tell application "Photos"
        set m to media item id theId
        if guarded then
            set d to description of m
            if d is missing value then set d to ""
            considering case
                if d is not expected then return (character id 31) & "changed"
            end considering
        end if
        set name of m to theTitle
        set description of m to theCaption
        set keywords of m to theKeywords
        set readBack to (name of m) & (character id 30) & (description of m)
        set ks to keywords of m
        if ks is missing value then set ks to {}
        repeat with k in ks
            set readBack to readBack & (character id 30) & k
        end repeat
        return readBack
    end tell
end run
"""


READ_CAPTION_SCRIPT = """on run argv
    tell application "Photos"
        set d to description of media item id (item 1 of argv)
        if d is missing value then return ""
        return d
    end tell
end run
"""


def normalize_caption(text: Optional[str]) -> str:
    """Same rule as the server: line endings and edge spaces do not count as an edit."""
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join(line.strip() for line in lines).strip()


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
    """dive_id -> {status: importing|imported, local_uuid, sha256, size_bytes, metadata_sha256, reported}."""

    def __init__(self, root: Path):
        self.path = root / "ledger.json"
        self.items: dict[str, dict] = json.loads(self.path.read_text()) if self.path.exists() else {}

    def get(self, dive_id: int) -> Optional[dict]:
        return self.items.get(str(dive_id))

    def put(self, dive_id: int, **fields) -> None:
        self.items[str(dive_id)] = {**self.items.get(str(dive_id), {}), **fields}
        atomic_json(self.path, self.items)

    def unreported(self) -> list[int]:
        """Dives possibly in Photos whose import the server has not recorded yet."""
        return sorted(int(k) for k, item in self.items.items()
                      if item.get("status") == "importing"
                      or (item.get("status") == "imported" and not item.get("reported")))

    def put_many(self, updates: dict[int, dict]) -> None:
        for dive_id, fields in updates.items():
            self.items[str(dive_id)] = {**self.items.get(str(dive_id), {}), **fields}
        atomic_json(self.path, self.items)

    def imported_count(self) -> int:
        # An interrupted import may exist in Photos, so it counts too.
        return sum(1 for item in self.items.values() if item.get("status") in ("imported", "importing"))


def parse_iso6709(value: Optional[str]) -> Optional[dict]:
    match = ISO6709_RE.fullmatch((value or "").strip())
    if not match:
        return None
    lat, lon = float(match.group(1)), float(match.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    alt = float(match.group(3)) if match.group(3) else None
    return {"iso6709": value.strip(), "latitude": lat, "longitude": lon, "altitude": alt}


def validate_metadata(meta: Any) -> dict:
    if not isinstance(meta, dict):
        raise MirrorError("invalid_metadata")
    title, caption, keywords = meta.get("title"), meta.get("caption"), meta.get("keywords")
    if (not isinstance(title, str) or not isinstance(caption, str) or not caption.strip()
            or len(title) > MAX_TEXT or len(caption) > MAX_TEXT
            or not isinstance(keywords, list) or len(keywords) > MAX_KEYWORDS
            or not all(isinstance(k, str) and 0 < len(k) <= 64 and SEP not in k for k in keywords)
            or not isinstance(meta.get("favorite"), bool) or not SHA256_RE.fullmatch(str(meta.get("sha256")))
            or SEP in title or SEP in caption):
        raise MirrorError("invalid_metadata")
    return meta


def _if_match_header(etag: Optional[str]) -> list[str]:
    clean = str(etag or "").strip().strip('"').replace("\r", "").replace("\n", "")
    return ["-headers", f'If-Match: "{clean}"\r\n'] if clean else []


def build_cut_command(*, ffmpeg_path: str, source_url: str, source_etag: Optional[str], start_s: float,
                      end_s: float, margin_s: float, out_path: Path, metadata: dict, creation_date: str,
                      video_codec: Optional[str], audio_map: Optional[str] = "0:a:0?",
                      location: Optional[dict] = None, text_tags: bool = True) -> list[str]:
    """Stream-copy cut: the iPhone HEVC/HDR bitstream is kept as is.

    MP4, not MOV: only the MP4 muxer writes the Dolby Vision configuration
    record back (checked with ffmpeg 9 on an iPhone profile 8.4 recording).
    Input seeking snaps to the previous keyframe, hence the small margin.
    Container metadata is dropped, then only the date, texts and (when the
    recording had one) the GPS position are written back as QuickTime keys.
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
    tags = {"creation_time": utc, "com.apple.quicktime.creationdate": moment.isoformat()}
    if text_tags:
        tags.update({
            "com.apple.quicktime.title": metadata["title"],
            "com.apple.quicktime.description": metadata["caption"],
            "com.apple.quicktime.keywords": ",".join(metadata["keywords"]),
        })
    if location:
        tags[LOCATION_KEY] = location["iso6709"]
    return [
        ffmpeg_path, "-y", "-nostdin", "-v", "error",
        *_if_match_header(source_etag),
        "-ss", f"{start:.3f}", "-t", f"{duration:.3f}", "-i", source_url,
        "-map", "0:v:0", *(["-map", audio_map] if audio_map else []),
        "-c", "copy", *tag, "-strict", "unofficial",
        "-map_metadata", "-1", "-map_chapters", "-1",
        *[arg for key, value in tags.items() for arg in ("-metadata", f"{key}={value}")],
        "-movflags", "+faststart+use_metadata_tags",
        str(out_path),
    ]


def probe_source(ffprobe_path: str, source_url: str, source_etag: Optional[str]) -> tuple[Optional[str], Optional[dict]]:
    """First conventional audio track (spatial recordings may list APAC first) and the GPS position."""
    try:
        result = subprocess.run(
            [ffprobe_path, "-v", "error", *_if_match_header(source_etag), "-show_entries",
             "stream=index,codec_type,codec_name,codec_tag_string:format_tags", "-of", "json", source_url],
            capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        raise MirrorError("source_probe_timeout", defer=True) from None
    if result.returncode:
        changed = "412" in (result.stderr or "")
        raise MirrorError("source_changed" if changed else "source_probe_failed", defer=not changed)
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams") or []
    audio = next((f"0:{s['index']}" for s in streams
                  if s.get("codec_type") == "audio" and s.get("codec_name") not in (None, "none", "unknown")
                  and (s.get("codec_tag_string") or "").lower() != "apac"), None)
    tags = (data.get("format") or {}).get("tags") or {}
    raw = next((v for k, v in tags.items() if k.lower() in (LOCATION_KEY.lower(), "location")), None)
    return audio, parse_iso6709(raw)


def probe_output(ffprobe_path: str, path: Path, expected_location: Optional[dict] = None) -> dict:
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
    tags = {k.lower(): v for k, v in ((data.get("format") or {}).get("tags") or {}).items()}
    if video is None or duration < 0.5:
        raise MirrorError("output_has_no_video")
    allowed = expected_location["iso6709"] if expected_location else None
    if any(("location" in k or "iso6709" in k) and v != allowed for k, v in tags.items()):
        raise MirrorError("output_unexpected_location")
    return {"codec": video.get("codec_name"), "transfer": video.get("color_transfer"), "duration_s": duration}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _run_helper(args: list[str], request: dict) -> dict:
    try:
        result = subprocess.run([sys.executable, "-m", "src.photos_mirror", *args],
                                cwd=Path(__file__).resolve().parent.parent, input=json.dumps(request),
                                capture_output=True, text=True, timeout=HELPER_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise MirrorError("photos_helper_timeout") from None
    if result.returncode:
        reason = (result.stderr or "").strip().splitlines()[-1:] or ["photos_helper_refused"]
        raise MirrorError(reason[0][:120])
    return json.loads(result.stdout)


class PhotosMirror:
    def __init__(self, config, *, post=None, importer=None, finder=None, text_writer=None,
                 favorite_setter=None, caption_reader=None, caption_probe=None, root: Optional[Path] = None):
        self.config = config
        self.options = config.photos_mirror
        self.root = root or state_root()
        self.post = post or self._post
        self.importer = importer or self._import_in_helper
        self.finder = finder or self._find_by_filename
        self.text_writer = text_writer or apply_text
        self.favorite_setter = favorite_setter or self._favorite_in_helper
        self.caption_reader = caption_reader or self._read_captions
        self.caption_probe = caption_probe or read_caption
        self._last_caption_scan = float("-inf")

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
    def _import_in_helper(self, path: Path, creation_date: str, favorite: bool, location: Optional[dict]) -> str:
        local_uuid = _run_helper(["--import"], {
            "path": str(path), "creation_date": creation_date, "album": self.options.album,
            "favorite": favorite, "location": location})["local_uuid"]
        if not UUID_RE.fullmatch(local_uuid):
            raise MirrorError("photos_import_bad_uuid")
        return local_uuid

    def _favorite_in_helper(self, local_uuid: str, favorite: bool) -> None:
        _run_helper(["--favorite"], {"local_uuid": local_uuid, "favorite": favorite})

    def _find_by_filename(self, filename: str) -> list[str]:
        from .ingest.canary import get_photos_db
        db = get_photos_db(self.config.photos.library_path)
        return [p.uuid for p in db.photos(movies=True, images=False)
                if (getattr(p, "original_filename", "") or "").lower() == filename.lower()]

    def _read_captions(self, local_uuids: set[str]) -> dict[str, tuple[str, Optional[str]]]:
        """uuid -> (caption, last modification in UTC ISO) for the copies still in the library."""
        from .ingest.canary import get_photos_db
        db = get_photos_db(self.config.photos.library_path)
        found = {}
        for photo in db.photos(uuid=sorted(local_uuids), movies=True, images=False):
            modified = getattr(photo, "date_modified", None)
            found[photo.uuid] = (photo.description or "",
                                 modified.astimezone(timezone.utc).isoformat() if modified else None)
        return found

    def _apply_text(self, local_uuid: str, meta: dict) -> bool:
        try:
            self.text_writer(local_uuid, meta)
            return True
        except MirrorError as exc:
            logger.warning("Photos mirror text not applied to %s: %s", local_uuid, exc.reason)
            return False

    # -- passes -----------------------------------------------------------
    def run_once(self) -> str:
        mode = self.options.mode
        if mode == "off":
            return "off"
        if mode == "dry_run":
            report = self.post("/preview", {})
            report["generated_at"] = datetime.now(timezone.utc).isoformat()
            atomic_json(self.root / "dry_run_report.json", report)
            logger.info("Photos mirror dry run: %s clips would be imported",
                        report.get("total", report.get("count")))
            return "dry_run"
        ledger = Ledger(self.root)
        if time.monotonic() - self._last_caption_scan >= CAPTION_SCAN_SECONDS:
            self._last_caption_scan = time.monotonic()
            try:
                self.scan_captions(ledger)
            except MirrorError as exc:
                logger.warning("Photos mirror caption scan: %s", exc.reason)
            except Exception:  # never block imports and updates
                logger.exception("Photos mirror caption scan failed")
        lot_complete = ledger.imported_count() >= self.options.max_total
        recover = ledger.unreported()[:50] if lot_complete else []
        # Corrections to copies already in Photos keep flowing after the lot is done,
        # and so do interrupted imports of this lot; nothing new starts.
        request = {"updates_only": False, "dive_ids": recover} if recover else {"updates_only": lot_complete}
        job = self.post("/lease", request).get("job")
        if not job:
            return "lot_complete" if lot_complete else "idle"
        try:
            if job.get("kind") == "update":
                self._update(job, ledger)
                return "updated"
            if lot_complete and int(job.get("dive_id", 0)) not in recover:
                raise MirrorError("lot_complete", defer=True)
            self._process(job, ledger)
            return "imported"
        except MirrorError as exc:
            logger.warning("Photos mirror dive %s: %s", job.get("dive_id"), exc.reason)
            reason, defer = exc.reason, exc.defer
        except Exception as exc:  # release the lease, never strand it
            logger.exception("Photos mirror dive %s: unexpected error", job.get("dive_id"))
            # Counts as an attempt, so the server gives up after its retry limit.
            reason, defer = f"unexpected_{type(exc).__name__}"[:240], False
        try:
            self.post(f"/{int(job['job_id'])}/fail",
                      {"lease_token": job["lease_token"], "error": reason, "defer": defer})
        except MirrorError:
            pass
        return "failed"

    def scan_captions(self, ledger: Ledger) -> int:
        """Report copies whose caption changed in Photos since the worker last wrote or saw it."""
        copies = {item["local_uuid"]: int(key) for key, item in ledger.items.items()
                  if item.get("status") == "imported" and item.get("reported")
                  and UUID_RE.fullmatch(str(item.get("local_uuid") or ""))}
        if not copies:
            return 0
        edits = []
        for local_uuid, (caption, edited_at) in self.caption_reader(set(copies)).items():
            dive_id = copies.get(local_uuid)
            if dive_id is None:
                continue
            seen = ledger.get(dive_id).get("caption_seen")
            text = normalize_caption(caption)
            if seen is not None and text == normalize_caption(seen):
                continue
            edits.append((dive_id, {"local_uuid": local_uuid, "caption": text[:4000],
                                    "previous": seen[:4000] if seen is not None else None,
                                    "edited_at": edited_at}))
        applied = 0
        for start in range(0, len(edits), EDIT_BATCH):
            chunk = edits[start:start + EDIT_BATCH]
            results = self.post("/caption-edits", {"edits": [edit for _dive, edit in chunk]}).get("results") or []
            outcomes = {r.get("local_uuid"): r.get("outcome") for r in results}
            seen_now = {}
            for dive_id, edit in chunk:
                outcome = outcomes.get(edit["local_uuid"])
                if outcome is None or outcome == "pending":
                    continue  # asked again on the next scan
                seen_now[dive_id] = {"caption_seen": edit["caption"]}
                if outcome == "applied":
                    applied += 1
                    logger.info("Photos mirror dive %s: caption edited in Photos applied in the app", dive_id)
                elif outcome != "unchanged":
                    logger.warning("Photos mirror dive %s: caption edited in Photos not applied (%s)",
                                   dive_id, outcome)
            if seen_now:
                ledger.put_many(seen_now)
        return applied

    def _update(self, job: dict, ledger: Optional[Ledger] = None) -> None:
        meta = validate_metadata(job.get("metadata"))
        local_uuid = str(job.get("local_uuid"))
        if not UUID_RE.fullmatch(local_uuid):
            raise MirrorError("invalid_local_uuid")
        dive_id = int(job.get("dive_id", 0))
        entry = ledger.get(dive_id) if ledger is not None else None
        if ledger is not None and not (entry and entry.get("status") == "imported" and entry.get("reported")
                                       and entry.get("local_uuid") == local_uuid):
            # The server only leases updates for copies it holds as imported: record this one
            # (ledger lost or behind) so the caption scan can report its Photos edits.
            stale = bool(entry and entry.get("local_uuid") != local_uuid)
            ledger.put(dive_id, status="imported", local_uuid=local_uuid, reported=True,
                       **({"caption_seen": None} if stale else {}))
            entry = ledger.get(dive_id)
        seen = (entry or {}).get("caption_seen")
        expected = None
        if entry is not None:
            try:
                expected = self.caption_probe(local_uuid)
            except MirrorError as exc:
                raise MirrorError(exc.reason, defer=True) from None
            # Without a known caption (first text write failed, or a copy from before the
            # scan), anything but the text about to be written goes to the server first.
            baseline = seen if seen is not None else meta["caption"]
            if normalize_caption(expected) != normalize_caption(baseline):
                # Edited on the iPhone and not reported yet: report it first, never overwrite it.
                self._last_caption_scan = float("-inf")
                raise MirrorError("edited_in_photos", defer=True)
        self.favorite_setter(local_uuid, meta["favorite"])
        try:
            # The write re-checks the caption it just read, in the same Photos call.
            self.text_writer(local_uuid, meta, expected=expected)
        except MirrorError as exc:
            if exc.reason == "edited_in_photos":
                self._last_caption_scan = float("-inf")
            raise MirrorError(exc.reason, defer=True) from None
        if entry is not None:
            ledger.put(dive_id, caption_seen=meta["caption"])
        self.post(f"/{int(job['job_id'])}/metadata",
                  {"lease_token": job["lease_token"], "metadata_sha256": meta["sha256"]})
        logger.info("Photos mirror dive %s updated", job.get("dive_id"))

    def _complete(self, job: dict, entry: dict) -> None:
        self.post(f"/{int(job['job_id'])}/complete", {
            "lease_token": job["lease_token"], "local_uuid": entry["local_uuid"], "sha256": entry["sha256"],
            "size_bytes": entry["size_bytes"], "metadata_sha256": entry.get("metadata_sha256")})

    def _process(self, job: dict, ledger: Ledger) -> None:
        dive_id = int(job["dive_id"])
        stem = str(job["filename_stem"])
        if not STEM_RE.fullmatch(stem) or stem != f"{FILENAME_PREFIX}{dive_id}":
            raise MirrorError("invalid_filename_stem")
        meta = validate_metadata(job.get("metadata"))
        filename = f"{stem}.mp4"
        entry = ledger.get(dive_id)
        if entry and entry.get("status") == "importing":
            # Crashed between the PhotoKit call and the ledger write: look it up.
            found = self.finder(filename)
            if len(found) > 1:
                raise MirrorError("several_copies_in_photos")
            if found:
                ledger.put(dive_id, status="imported", local_uuid=found[0], metadata_sha256=None)
                entry = ledger.get(dive_id)
            else:
                entry = None
        if entry and entry.get("status") == "imported":
            self._complete(job, entry)
            ledger.put(dive_id, reported=True)
            return

        out = work_file(self.config, filename)
        try:
            info, location = cut_clip(self.config, job, meta, out)
            sha, size = sha256_file(out), out.stat().st_size
            ledger.put(dive_id, status="importing", job_id=int(job["job_id"]), sha256=sha, size_bytes=size,
                       started_at=time.time())
            local_uuid = self.importer(out, str(job["creation_date"]), meta["favorite"], location)
            ledger.put(dive_id, status="imported", local_uuid=local_uuid, codec=info["codec"],
                       transfer=info["transfer"], located=location is not None, imported_at=time.time())
        finally:
            out.unlink(missing_ok=True)
        text_ok = self._apply_text(local_uuid, meta)
        ledger.put(dive_id, metadata_sha256=meta["sha256"] if text_ok else None,
                   caption_seen=meta["caption"] if text_ok else None)
        try:
            self._complete(job, ledger.get(dive_id))
            ledger.put(dive_id, reported=True)
        except MirrorError:
            # Already in Photos and in the ledger: the next lease of this dive reports it.
            logger.warning("Photos mirror dive %s imported, server report deferred", dive_id)
        logger.info("Photos mirror dive %s imported (%s, %s, text %s, located %s)", dive_id, info["codec"],
                    info["transfer"], "ok" if text_ok else "pending", location is not None)


def work_file(config, filename: str) -> Path:
    work = Path(config.media.temp_dir).expanduser() / "photos-mirror"
    work.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(work).free < MIN_FREE_BYTES:
        raise MirrorError("low_disk", defer=True)
    return work / filename


def cut_clip(config, job: dict, meta: dict, out: Path, *, text_tags: bool = True) -> tuple[dict, Optional[dict]]:
    """Re-cut the leased window from the session recording into `out`; returns (probe info, location)."""
    media = config.media
    audio_map, location = probe_source(media.ffprobe_path, job["source_url"], job.get("source_etag"))
    cmd = build_cut_command(
        ffmpeg_path=media.ffmpeg_path, source_url=job["source_url"], source_etag=job.get("source_etag"),
        start_s=float(job["start_s"]), end_s=float(job["end_s"]),
        margin_s=float(config.photos_mirror.margin_seconds), out_path=out, metadata=meta,
        creation_date=str(job["creation_date"]), video_codec=job.get("video_codec"), audio_map=audio_map,
        location=location, text_tags=text_tags)
    try:
        cut = subprocess.run(cmd, capture_output=True, timeout=CUT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise MirrorError("cut_timeout", defer=True) from None
    if cut.returncode:
        stderr = cut.stderr.decode("utf-8", "replace")
        raise MirrorError("source_changed" if "412" in stderr else "cut_failed")
    return probe_output(media.ffprobe_path, out, location), location


def shared_comment(meta: dict) -> str:
    """What the shared album shows under the clip: the French title, then the usual caption."""
    return f"{meta['title']}\n{meta['caption']}" if meta["title"] else meta["caption"]


def post_command(target, video: Path, comment: Path) -> list[str]:
    """The Shortcut receives [clip, comment file], in that order; a command gets them by placeholder."""
    if target.command:
        values = {"video": str(video), "comment": str(comment), "album": target.album}
        # Plain replacement: a literal brace in an argument is never read as a format field.
        out = []
        for arg in target.command:
            for key, value in values.items():
                arg = arg.replace("{" + key + "}", value)
            out.append(arg)
        return out
    return ["shortcuts", "run", target.shortcut, "--input-path", str(video), "--input-path", str(comment)]


def run_poster(target, video: Path, comment: Path) -> None:
    cmd = post_command(target, video, comment)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=SHORTCUT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise MirrorError("shortcut_timeout", defer=True) from None
    if result.returncode:
        detail = " ".join((result.stderr or "").split())[:160]
        logger.warning("Shared album post %r failed: %s", cmd[0] if target.command else target.shortcut, detail)
        raise MirrorError("shortcut_failed")


class SharedAlbumPoster:
    """Posts one diver's clips to an iCloud shared album, one clip per pass."""

    def __init__(self, config, target, *, post=None, runner=None, finder=None, root: Optional[Path] = None,
                 clock=time.time):
        self.config = config
        self.options = config.photos_mirror
        self.target = target
        self.name = f"shared:{int(target.diver_id)}"
        self.root = (root or state_root()) / f"shared-{int(target.diver_id)}"
        library = PhotosMirror(config)
        self.post = post or library.post
        self.runner = runner or run_poster
        self.finder = finder or library.finder
        self.clock = clock

    def run_once(self) -> str:
        mode = self.options.mode
        if mode == "off":
            return "off"
        if mode == "dry_run":
            report = self.post("/preview", {"target": self.name})
            report["generated_at"] = datetime.now(timezone.utc).isoformat()
            atomic_json(self.root / "dry_run_report.json", report)
            logger.info("Shared album %s dry run: %s clips would be posted", self.name, report.get("total"))
            return "dry_run"
        ledger = Ledger(self.root)
        lot_complete = ledger.imported_count() >= self.target.max_total
        recover = ledger.unreported()[:50] if lot_complete else []
        if lot_complete and not recover:
            return "lot_complete"
        request = {"target": self.name, "updates_only": False, **({"dive_ids": recover} if recover else {})}
        job = self.post("/lease", request).get("job")
        if not job:
            return "idle"
        try:
            if job.get("target") != self.name or job.get("kind") != "import":
                # A server without shared albums ignores the target: never post someone else's clip.
                raise MirrorError("server_ignores_target", defer=True)
            if lot_complete and int(job.get("dive_id", 0)) not in recover:
                raise MirrorError("lot_complete", defer=True)
            self._process(job, ledger)
            return "imported"
        except MirrorError as exc:
            logger.warning("Shared album %s dive %s: %s", self.name, job.get("dive_id"), exc.reason)
            reason, defer = exc.reason, exc.defer
        except Exception as exc:
            logger.exception("Shared album %s dive %s: unexpected error", self.name, job.get("dive_id"))
            reason, defer = f"unexpected_{type(exc).__name__}"[:240], False
        try:
            self.post(f"/{int(job['job_id'])}/fail", {"lease_token": job["lease_token"], "error": reason, "defer": defer})
        except MirrorError:
            pass
        return "failed"

    def _find(self, filename: str) -> Optional[str]:
        try:
            found = self.finder(filename)
        except Exception:  # the post itself is what matters; the UUID is an extra guard
            logger.warning("Shared album %s: could not look up %s in Photos", self.name, filename)
            return None
        return found[0] if len(found) == 1 and UUID_RE.fullmatch(str(found[0])) else None

    def _complete(self, job: dict, entry: dict) -> None:
        self.post(f"/{int(job['job_id'])}/complete", {
            "lease_token": job["lease_token"], "local_uuid": entry.get("local_uuid"), "sha256": entry["sha256"],
            "size_bytes": entry["size_bytes"], "metadata_sha256": entry.get("metadata_sha256")})

    def _process(self, job: dict, ledger: Ledger) -> None:
        dive_id = int(job["dive_id"])
        stem = str(job["filename_stem"])
        if not STEM_RE.fullmatch(stem) or stem != f"{FILENAME_PREFIX}{dive_id}":
            raise MirrorError("invalid_filename_stem")
        meta = validate_metadata(job.get("metadata"))
        filename = f"{stem}.mp4"
        entry = ledger.get(dive_id)
        if entry and entry.get("status") == "importing":
            # Interrupted while the Shortcut ran: the post may be in the album already.
            local_uuid = self._find(filename)
            if local_uuid is None and self.clock() - float(entry.get("started_at") or 0) < POST_SETTLE_SECONDS:
                raise MirrorError("post_unconfirmed", defer=True)
            if local_uuid is not None:
                ledger.put(dive_id, status="imported", local_uuid=local_uuid)
                entry = ledger.get(dive_id)
            else:
                logger.warning("Shared album %s dive %s: earlier post not found, posting again", self.name, dive_id)
                entry = None
        if entry and entry.get("status") == "imported":
            self._complete(job, entry)
            ledger.put(dive_id, reported=True)
            return

        out = work_file(self.config, filename)
        comment = out.with_suffix(".txt")
        try:
            cut_clip(self.config, job, meta, out, text_tags=False)
            comment.write_text(shared_comment(meta), encoding="utf-8")
            sha, size = sha256_file(out), out.stat().st_size
            ledger.put(dive_id, status="importing", job_id=int(job["job_id"]), sha256=sha, size_bytes=size,
                       started_at=self.clock())
            try:
                self.runner(self.target, out, comment)
            except MirrorError as exc:
                if exc.reason != "shortcut_timeout":
                    # The Shortcut reported a failure: nothing was posted.
                    ledger.items.pop(str(dive_id), None)
                    atomic_json(ledger.path, ledger.items)
                raise
            ledger.put(dive_id, status="imported", local_uuid=self._find(filename), metadata_sha256=meta["sha256"],
                       imported_at=self.clock())
        finally:
            out.unlink(missing_ok=True)
            comment.unlink(missing_ok=True)
        try:
            self._complete(job, ledger.get(dive_id))
            ledger.put(dive_id, reported=True)
        except MirrorError:
            logger.warning("Shared album %s dive %s posted, server report deferred", self.name, dive_id)
        logger.info("Shared album %s: dive %s posted", self.name, dive_id)


def read_caption(local_uuid: str) -> str:
    """The copy's caption as Photos holds it right now (one AppleScript call)."""
    try:
        result = subprocess.run(["osascript", "-", f"{local_uuid}/L0/001"], input=READ_CAPTION_SCRIPT,
                                capture_output=True, text=True, timeout=SCRIPT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise MirrorError("applescript_timeout") from None
    if result.returncode:
        raise MirrorError("applescript_not_allowed" if "-1743" in (result.stderr or "") else "applescript_failed")
    return result.stdout.rstrip("\n")


def apply_text(local_uuid: str, meta: dict, expected: Optional[str] = None) -> None:
    """Set title, caption and keywords through Photos' AppleScript, then check them.

    With `expected`, the same script first checks the caption is still exactly that,
    so an edit arriving from the iPhone in between is never overwritten."""
    args = [f"{local_uuid}/L0/001", "0" if expected is None else "1", expected or "",
            meta["title"], meta["caption"], *meta["keywords"]]
    try:
        result = subprocess.run(["osascript", "-", *args], input=APPLY_TEXT_SCRIPT, capture_output=True,
                                text=True, timeout=SCRIPT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        # First run: macOS may be waiting for someone to allow Automation of Photos.
        raise MirrorError("applescript_timeout") from None
    if result.returncode:
        stderr = result.stderr or ""
        raise MirrorError("applescript_not_allowed" if "-1743" in stderr else "applescript_failed")
    if result.stdout.rstrip("\n") == "\x1fchanged":
        raise MirrorError("edited_in_photos")
    parts = result.stdout.rstrip("\n").split(SEP)
    title, caption, keywords = (parts + ["", ""])[0], (parts + ["", ""])[1], parts[2:]
    # Photos returns line breaks as \r; compare text, not line endings.
    if (title != meta["title"] or caption.replace("\r", "\n") != meta["caption"]
            or sorted(keywords) != sorted(meta["keywords"])):
        raise MirrorError("applescript_readback_mismatch")


async def run_photos_mirror_loop(config, stop_event: asyncio.Event) -> None:
    options = getattr(config, "photos_mirror", None)
    if options is None or options.mode == "off":
        return
    workers = [PhotosMirror(config)] + [SharedAlbumPoster(config, target) for target in options.shared_albums]
    while not stop_event.is_set():
        outcomes = []
        for worker in workers:
            try:
                outcomes.append(await asyncio.to_thread(worker.run_once))
            except Exception:
                logger.exception("Photos mirror pass failed")
        # Work through a lot quickly; otherwise wait the configured interval.
        delay = 5 if any(o in ("imported", "updated") for o in outcomes) else options.interval_seconds
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass


def _wait(finished: list, seconds: float) -> None:
    from Foundation import NSDate, NSRunLoop
    deadline = time.monotonic() + seconds
    while not finished and time.monotonic() < deadline:
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.1))


def _photos():
    import Photos
    if Photos.PHPhotoLibrary.authorizationStatusForAccessLevel_(Photos.PHAccessLevelReadWrite) != 3:
        raise RuntimeError("photos_read_write_permission_required")
    return Photos


def _helper_import(request: dict) -> str:
    """Runs in a child process so a native Photos stall never blocks the agent."""
    Photos = _photos()
    from Foundation import NSDate, NSPredicate, NSURL

    path = Path(request["path"])
    if not path.is_file() or not is_mirror_filename(path.name):
        raise RuntimeError("invalid_import_file")
    created = datetime.fromisoformat(request["creation_date"]).timestamp()
    album = str(request["album"])
    location = request.get("location")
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
        request_.setFavorite_(bool(request.get("favorite")))
        if location:
            import CoreLocation
            request_.setLocation_(CoreLocation.CLLocation.alloc().initWithLatitude_longitude_(
                float(location["latitude"]), float(location["longitude"])))
        placeholder = request_.placeholderForCreatedAsset()
        identifiers.append(str(placeholder.localIdentifier()))
        if existing is not None:
            Photos.PHAssetCollectionChangeRequest.changeRequestForAssetCollection_(existing).addAssets_([placeholder])
        else:
            Photos.PHAssetCollectionChangeRequest.creationRequestForAssetCollectionWithTitle_(album).addAssets_(
                [placeholder])

    Photos.PHPhotoLibrary.sharedPhotoLibrary().performChanges_completionHandler_(
        changes, lambda success, error: finished.append((bool(success), str(error) if error else None)))
    _wait(finished, 90)
    if not finished:
        raise RuntimeError("photos_import_timeout")
    if not finished[0][0] or not identifiers:
        raise RuntimeError("photos_import_failed")
    return identifiers[0].split("/")[0]


def _helper_favorite(request: dict) -> None:
    Photos = _photos()
    local_uuid = str(request["local_uuid"])
    if not UUID_RE.fullmatch(local_uuid):
        raise RuntimeError("invalid_local_uuid")
    asset = Photos.PHAsset.fetchAssetsWithLocalIdentifiers_options_([local_uuid + "/L0/001"], None).firstObject()
    if asset is None:
        raise RuntimeError("photos_asset_missing")
    finished: list[tuple] = []

    def changes():
        Photos.PHAssetChangeRequest.changeRequestForAsset_(asset).setFavorite_(bool(request["favorite"]))

    Photos.PHPhotoLibrary.sharedPhotoLibrary().performChanges_completionHandler_(
        changes, lambda success, error: finished.append(bool(success)))
    _wait(finished, 45)
    if not finished or not finished[0]:
        raise RuntimeError("photos_favorite_failed")


if __name__ == "__main__":
    if sys.argv[1:] not in (["--import"], ["--favorite"]):
        raise SystemExit("expected --import or --favorite with a JSON request on stdin")
    try:
        request = json.loads(sys.stdin.read(8192))
        if sys.argv[1] == "--import":
            print(json.dumps({"local_uuid": _helper_import(request)}), flush=True)
        else:
            _helper_favorite(request)
            print(json.dumps({"ok": True}), flush=True)
    except Exception as exc:
        message = str(exc)
        print(message[:120] if message.startswith(("photos_", "invalid_")) else "photos_helper_refused",
              file=sys.stderr)
        raise SystemExit(1)
