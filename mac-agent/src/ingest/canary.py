"""Photos and journal helpers shared by the ingest, cleanup and mirror code.

Nothing here prints caption text, credentials or presigned URLs.
"""

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path


from .caption import (
    CurrentStableCaptionProvider,
)
from .coordinator import (
    INGEST_IMPL_VERSION,
    RENDITION_SEMANTICS,
)
from .state_store import IngestStateStore

ENV_FILE_MAX_MODE = 0o600


def utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


def load_env_file(path: str) -> dict[str, str]:
    env_path = Path(path).expanduser()
    mode = env_path.stat().st_mode & 0o777
    if mode & 0o077:
        raise SystemExit(
            f"refusing env file {env_path}: mode {oct(mode)} must be 0600 or stricter"
        )
    values: dict[str, str] = {}
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise SystemExit(f"malformed env line in {env_path}")
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip().strip('"').strip("'")
    required = ("B2_APPLICATION_KEY_ID", "B2_APPLICATION_KEY")
    missing = [key for key in required if not values.get(key)]
    if missing:
        raise SystemExit(f"env file missing required keys: {missing}")
    return values


def get_photos_db(library_path: str):
    import osxphotos

    return osxphotos.PhotosDB(str(library_path))


def build_stable_provider(library_path: str) -> CurrentStableCaptionProvider:
    def describe(video_uuid: str) -> str | None:
        db = get_photos_db(library_path)
        matches = db.photos(uuid=[video_uuid])
        return matches[0].description if matches else None

    return CurrentStableCaptionProvider(describe)


def edit_fingerprint(photo) -> str:
    """Edit fingerprint v2 (P3 bounded repair).

    The v1 formula ({hasadjustments, duration}) was blind to media edits on
    already-edited assets when osxphotos does not expose duration
    (osxphotos 0.76.1: duration unavailable -> v1 fingerprint unchanged after
    a re-trim). v2 adds a SHA-256 of the Photos adjustment RENDER plist
    (photo.adjustments_path) — the stored edit recipe — which changes on a
    new media edit and is NOT touched by caption edits. Falls back to v1
    inputs when the plist is unavailable. Historical evidence keeps the
    fingerprint value recorded at its capture time.
    """
    import hashlib

    material: dict = {
        "fingerprint_version": 2,
        "hasadjustments": bool(getattr(photo, "hasadjustments", False)),
        "duration": photo_duration(photo),
    }
    adjustments_path = getattr(photo, "adjustments_path", None)
    adjustment_render_sha256 = None
    if adjustments_path:
        try:
            from pathlib import Path as _Path

            render = _Path(adjustments_path)
            if render.is_file():
                adjustment_render_sha256 = hashlib.sha256(
                    render.read_bytes()
                ).hexdigest()
        except OSError:
            adjustment_render_sha256 = None
    material["adjustment_render_sha256"] = adjustment_render_sha256
    return hashlib.sha256(
        json.dumps(material, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def photo_duration(photo) -> float:
    for attribute in ("duration", "video_duration", "mov_duration"):
        value = getattr(photo, attribute, None)
        if isinstance(value, (int, float)) and value > 0:
            return float(value)
    return 0.0


def photo_provenance(photo) -> dict:
    return {
        "uuid": photo.uuid,
        "original_filename": photo.original_filename,
        "duration_seconds": round(photo_duration(photo), 3),
        "hasadjustments": bool(getattr(photo, "hasadjustments", False)),
        "ismissing": bool(getattr(photo, "ismissing", False)),
        "incloud": bool(getattr(photo, "incloud", False)),
        "favorited": bool(getattr(photo, "favorite", False)),
        "date": str(photo.date) if photo.date else None,
        "edited_provenance": "PHOTOS_EDITED_RENDITION_CANDIDATE",
    }


def ffprobe_metadata(path: Path, ffprobe_bin: str) -> dict:
    proc = subprocess.run(
        [
            ffprobe_bin,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=60,
    )
    if proc.returncode != 0:
        raise SystemExit(f"ffprobe failed: {proc.stderr[-400:]}")
    data = json.loads(proc.stdout)
    video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    fmt = data.get("format", {})
    return {
        "codec": video.get("codec_name"),
        "width": video.get("width"),
        "height": video.get("height"),
        "duration_seconds": float(fmt["duration"]) if fmt.get("duration") else None,
        "container": fmt.get("format_name"),
        "bit_rate": int(fmt["bit_rate"]) if fmt.get("bit_rate") else None,
        "start_pts": video.get("start_pts"),
        "start_time": video.get("start_time"),
        "nb_frames": video.get("nb_frames"),
    }


def parse_caption_metadata(raw: str) -> dict:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from metadata import parse_dive_caption

    parsed = parse_dive_caption(raw)
    if parsed is None:
        return {"parser": "legacy_parse_dive_caption_v1", "result": None}
    return {
        "parser": "legacy_parse_dive_caption_v1",
        "result": {
            key: getattr(parsed, key)
            for key in (
                "dive_code",
                "height",
                "phase1_performance",
                "phase2_performance",
                "is_sync",
                "is_smack",
                "person_name",
            )
            if hasattr(parsed, key)
        },
    }


def stage_commit_document(cfg: dict, video_uuid: str) -> dict:
    os_cfg = cfg["object_store"]
    state_dir = Path(os_cfg["state_dir"]).expanduser()
    state_store = IngestStateStore(state_dir / f"{video_uuid}.json")
    state_store.load(video_uuid)
    doc = state_store.doc
    if not (doc.get("remote") or {}).get("verified"):
        raise SystemExit("refusing to stage commit: journal is not REMOTE_VERIFIED")
    media = doc["media"]
    caption = doc["caption"]
    payload = {
        "video_uuid": video_uuid,
        "ingest_impl_version": INGEST_IMPL_VERSION,
        "rendition_semantics": RENDITION_SEMANTICS,
        "caption": {
            "raw": caption["raw"],
            "sha256": caption["sha256"],
            "provider": caption["provider"],
        },
        "blob": {
            "sha256": media["sha256"],
            "byte_size": media["byte_size"],
            "object_key": media["object_key"],
            "storage_backend": os_cfg.get("storage_backend", "b2"),
            "bucket": os_cfg["bucket"],
        },
        "remote_verified": bool((doc.get("remote") or {}).get("verified")),
    }
    evidence_path = state_dir / f"{video_uuid}.evidence.json"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    media_meta = evidence.get("media_metadata") or {}
    extra = {
        "environment": os_cfg.get("environment", "dev"),
        "codec": media_meta.get("codec"),
        "width": media_meta.get("width"),
        "height": media_meta.get("height"),
        "duration_seconds": media_meta.get("duration_seconds"),
        "photos_edit_fingerprint": evidence.get("edit_fingerprint"),
        "source_provenance": {
            "photos_asset_uuid": (evidence.get("photo") or {}).get("uuid"),
            "original_filename": (evidence.get("photo") or {}).get("original_filename"),
            "rendition_semantics": evidence.get("rendition_semantics"),
            "hasadjustments": (evidence.get("photo") or {}).get("hasadjustments"),
            "photos_duration_seconds": (evidence.get("photo") or {}).get(
                "duration_seconds"
            ),
            "materialized_duration_seconds": media_meta.get("duration_seconds"),
            "duration_match": evidence.get("rendition_duration_match"),
            "captured_at": evidence.get("captured_at"),
        },
        "shadow_provider": (evidence.get("shadow") or {}).get("provider"),
        "shadow_raw": (evidence.get("shadow") or {}).get("shadow_raw"),
        "shadow_sha256": (evidence.get("shadow") or {}).get("shadow_sha256"),
        "shadow_available": (evidence.get("shadow") or {}).get("available"),
        "parser_version": (evidence.get("parsed") or {}).get("parser"),
        "parsed_json": (evidence.get("parsed") or {}).get("result"),
    }
    return {"payload": payload, "extra": extra}
