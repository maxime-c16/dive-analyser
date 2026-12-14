"""Download one immutable session original with bounded parallel B2 range reads."""

import asyncio
import os
import re
import shutil
import tempfile
from pathlib import Path
from urllib.parse import urlsplit

RANGE_BYTES = 16 * 1024 * 1024
PARALLEL_RANGES = 8
RANGED_MIN_BYTES = 64 * 1024 * 1024
DOWNLOAD_TIMEOUT_S = 30 * 60
PREVIEW_SOURCE_TTL_S = 30 * 60


class SessionSourceError(RuntimeError):
    pass


async def _curl(url: str, etag: str, path: Path, size: int, span: tuple[int, int] | None) -> tuple[str, str]:
    cmd = [
        "curl", "--silent", "--fail", "--retry", "2", "--retry-max-time", "180",
        "--connect-timeout", "15", "--speed-limit", "32768", "--speed-time", "45",
        "--max-filesize", str(span[1] - span[0] + 1 if span else size),
        "--header", f'If-Match: "{etag}"',
        "--output", str(path), "--write-out", "%{http_code}\n%header{content-range}", url,
    ]
    if span is not None:
        cmd[1:1] = ["--range", f"{span[0]}-{span[1]}"]
    process = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL
    )
    try:
        output, _ = await process.communicate()
    except asyncio.CancelledError:
        if process.returncode is None:
            process.kill()
        await process.wait()
        raise
    code, _, content_range = output.decode("ascii", "replace").partition("\n")
    if process.returncode != 0:
        raise SessionSourceError(f"B2 GET failed (HTTP {code}, curl {process.returncode})")
    return code, content_range.strip()


def _write_range(part: Path, target: int, offset: int) -> None:
    with part.open("rb") as source:
        while chunk := source.read(1024 * 1024):
            remaining = memoryview(chunk)
            while remaining:
                n = os.pwrite(target, remaining, offset)
                if n <= 0:
                    raise OSError("Could not write session range")
                offset += n
                remaining = remaining[n:]


async def _download_ranges(url: str, etag: str, path: Path, size: int) -> None:
    offsets = iter(range(0, size, RANGE_BYTES))

    with path.open("wb") as target:
        target.truncate(size)

        async def receive(slot: int) -> None:
            part = path.with_suffix(f".part-{slot}")
            try:
                for start in offsets:
                    end = min(start + RANGE_BYTES, size) - 1
                    status, header = await _curl(url, etag, part, size, (start, end))
                    if status != "206" or header != f"bytes {start}-{end}/{size}" or part.stat().st_size != end - start + 1:
                        raise SessionSourceError("B2 returned an invalid byte range")
                    # All ranges are disjoint and the write finishes before the fd closes.
                    _write_range(part, target.fileno(), start)
            finally:
                part.unlink(missing_ok=True)

        tasks = [asyncio.create_task(receive(slot)) for slot in range(PARALLEL_RANGES)]
        try:
            await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def download_session_source(job: dict, directory: Path) -> Path:
    size = int(job["size_bytes"])
    etag = job["etag"]
    if size <= 0 or re.fullmatch(r"[a-zA-Z0-9-]{1,80}", etag or "") is None:
        raise SessionSourceError("Invalid source identity")
    reserve_bytes = PARALLEL_RANGES * RANGE_BYTES + 512 * 1024 * 1024
    if shutil.disk_usage(directory).free < size + reserve_bytes:
        raise SessionSourceError("Insufficient disk space for session original")

    path = directory / "session.mov"
    url = job["source_url"]
    try:
        async with asyncio.timeout(DOWNLOAD_TIMEOUT_S):
            if size >= RANGED_MIN_BYTES:
                try:
                    await _download_ranges(url, etag, path, size)
                    return path
                except SessionSourceError:
                    path.unlink(missing_ok=True)
            status, _ = await _curl(url, etag, path, size, None)
            if status != "200" or path.stat().st_size != size:
                raise SessionSourceError("B2 returned an invalid original length")
            return path
    except (OSError, TimeoutError) as exc:
        raise SessionSourceError(type(exc).__name__) from None


def session_object_key(url: str, etag: str | None) -> tuple[str, str, str] | None:
    """Identify a pinned original across renewals without retaining signed credentials."""
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username is not None:
        return None
    if not re.fullmatch(r"[a-zA-Z0-9-]{1,80}", etag or ""):
        return None
    return parts.netloc, parts.path, etag


class PreviewSource:
    """One completed detection download, owned by the media loop for up to 30 minutes."""

    def __init__(self):
        self._directory = None
        self._expiry = None
        self._key = None
        self._path = None
        self._size = 0

    def clear(self):
        if self._expiry is not None:
            self._expiry.cancel()
            self._expiry = None
        self._key = self._path = None
        if self._directory is not None:
            self._directory.cleanup()
            self._directory = None

    def retain(self, job: dict, source: Path, reserve: int) -> None:
        key = session_object_key(job["source_url"], job["etag"])
        if key is None or shutil.disk_usage(source.parent).free < reserve:
            return
        self.clear()
        # Rename on the same volume, never copy a multi-GB original.
        self._directory = tempfile.TemporaryDirectory(
            prefix="session-preview-", dir=source.parent.parent, ignore_cleanup_errors=True,
        )
        self._expiry = asyncio.get_running_loop().call_later(PREVIEW_SOURCE_TTL_S, self.clear)
        self._path = source.replace(Path(self._directory.name) / "session.mov")
        self._size = int(job["size_bytes"])
        self._key = key

    def lookup(self, job: dict) -> Path | None:
        if self._key is None or self._path is None:
            return None
        if session_object_key(job["source_url"], job.get("source_etag")) != self._key:
            return None
        try:
            if self._path.stat().st_size == self._size:
                return self._path
        except OSError:
            pass
        self.clear()
        return None
