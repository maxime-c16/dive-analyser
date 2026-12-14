"""Run one whole-session scan in the background on a provisioned media worker."""

import asyncio
import hashlib
import json
import logging
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from .session_source import PreviewSource, download_session_source
from .sync_client import SyncHTTPError

logger = logging.getLogger(__name__)
HEARTBEAT_S = 20
MAX_SCAN_S = 4 * 3600
# Share of the progress bar for fetching the original; the scan fills the rest.
DOWNLOAD_SHARE = 0.15


def detector_assets() -> Path | None:
    root = Path(__file__).resolve().parents[1]
    assets = root / "detector-assets"
    if not assets.is_dir():
        return None
    manifest = root / "src" / "dive_detector" / "assets.sha256"
    try:
        for line in manifest.read_text().splitlines():
            expected, name = line.split()
            with (assets / name).open("rb") as handle:
                if hashlib.file_digest(handle, "sha256").hexdigest() != expected:
                    raise ValueError("Invalid bundle hash")
    except (OSError, ValueError):
        logger.error("Session detection assets are missing or invalid")
        return None
    return assets


def parse_progress_line(line: bytes) -> float | None:
    """`PROGRESS 0.4200` from the detector; anything else (errors) is ignored."""
    parts = line.decode("utf-8", "replace").split()
    if len(parts) != 2 or parts[0] != "PROGRESS":
        return None
    try:
        value = float(parts[1])
    except ValueError:
        return None
    return min(1.0, max(0.0, value)) if value == value else None


async def _read_progress(stream, on_progress) -> None:
    while line := await stream.readline():
        fraction = parse_progress_line(line)
        if fraction is not None:
            on_progress(fraction)


async def _scan(config, source: Path, assets: Path, on_progress=None) -> dict | None:
    command = [
        "nice", "-n", "8", sys.executable, "-m", "src.dive_detector", str(source),
        "--assets", str(assets), "--ffmpeg", config.media.ffmpeg_path, "--ffprobe", config.media.ffprobe_path,
        "--progress",
    ]
    process = await asyncio.create_subprocess_exec(
        *command,
        cwd=Path(__file__).resolve().parents[1],
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    try:
        async with asyncio.timeout(MAX_SCAN_S):
            output, _ = await asyncio.gather(
                process.stdout.read(),
                _read_progress(process.stderr, on_progress or (lambda _fraction: None)),
            )
            await process.wait()
    finally:
        if process.returncode is None:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            await process.wait()
    if process.returncode == 2:
        return None
    if process.returncode:
        raise RuntimeError(f"Session detector exit {process.returncode}")
    return json.loads(output)


async def _heartbeat(request, progress=None) -> None:
    last_success = time.monotonic()
    while True:
        await asyncio.sleep(HEARTBEAT_S)
        try:
            if progress is None:
                await request("heartbeat")
            else:
                await request("heartbeat", progress=round(progress(), 4))
        except SyncHTTPError as exc:
            if exc.status_code in {401, 403, 404, 409}:
                raise
            if time.monotonic() - last_success > 180:
                raise
        except (OSError, TimeoutError, subprocess.TimeoutExpired):
            if time.monotonic() - last_success > 180:
                raise
        else:
            last_success = time.monotonic()


async def _publish(request, result: dict | None) -> None:
    if result is None:
        await request("fail", unsupported=True)
        return
    for attempt in range(3):
        try:
            await request("complete", **result)
            return
        except SyncHTTPError as exc:
            if 400 <= exc.status_code < 500 or attempt == 2:
                raise
        except (OSError, TimeoutError, subprocess.TimeoutExpired):
            if attempt == 2:
                raise
        await asyncio.sleep(2**attempt)


async def run_session_detection(config, sync_client, assets: Path, job: dict, previews: PreviewSource) -> None:
    video_id = job["video_id"]

    async def request(action, **options):
        return await sync_client.session_detection_request(
            action, config.agent.id, video_id=video_id, lease_token=job["lease_token"], **options
        )

    state = {"progress": 0.0}

    def scan_progress(fraction: float) -> None:
        state["progress"] = DOWNLOAD_SHARE + (1 - DOWNLOAD_SHARE) * fraction

    async def process():
        started = time.monotonic()
        parent = Path(config.media.temp_dir).expanduser().resolve()
        with tempfile.TemporaryDirectory(prefix="session-detect-", dir=parent) as work:
            source = await download_session_source(job, Path(work))
            downloaded = time.monotonic()
            state["progress"] = DOWNLOAD_SHARE
            result = await _scan(config, source, assets, scan_progress)
            await _publish(request, result)
            if result and result["events"]:
                try:
                    previews.retain(job, source, config.media.source_vault.internal_stop_free_bytes)
                except OSError:
                    logger.warning("Cannot retain detection source; previews will use remote reads")
        logger.info(
            "Session detection %s: %s in %.1fs (download %.1fs)",
            video_id, "unsupported camera" if result is None else f"{len(result['events'])} proposals",
            time.monotonic() - started, downloaded - started,
        )

    scan_task = asyncio.create_task(process())
    heartbeat_task = asyncio.create_task(_heartbeat(request, lambda: state["progress"]))
    try:
        done, _ = await asyncio.wait((scan_task, heartbeat_task), return_when=asyncio.FIRST_COMPLETED)
        if scan_task in done:
            await scan_task
        else:
            await heartbeat_task
    except Exception as exc:
        # Worker errors can carry HTTP details or signed source URLs. Log their
        # type and report a stable, viewer-safe state.
        logger.warning("Session detection %s failed (%s)", video_id, type(exc).__name__)
        if scan_task.done():
            try:
                await request("fail", unsupported=False)
            except Exception:
                pass  # Lost responses and expired leases are recovered by the server.
    finally:
        for task in (scan_task, heartbeat_task):
            task.cancel()
        await asyncio.gather(scan_task, heartbeat_task, return_exceptions=True)


async def poll_session_detection(config, sync_client, assets: Path, previews: PreviewSource) -> asyncio.Task | None:
    lease = await sync_client.session_detection_request("lease", config.agent.id)
    job = lease.get("job")
    if not job:
        return None
    previews.clear()  # reclaim the previous recording before admitting another download
    return asyncio.create_task(run_session_detection(config, sync_client, assets, job, previews))
