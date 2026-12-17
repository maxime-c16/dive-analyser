"""Run from mac-agent with PYTHONPATH=. python scripts/bench_triage_previews.py.

Real synthetic input, ffprobe and FFmpeg. No credentials, API or personal data.
The optional delay models one round trip per lease and upload, not bandwidth.
"""
import argparse
import asyncio
import json
import subprocess
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from src.clip_preview_jobs import process_clip_preview_once


async def run(root, count, delay):
    source = root / "input.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=60:d=10",
        "-c:v", "libx264", "-preset", "ultrafast", "-y", str(source),
    ], check=True)
    jobs = [dict(candidate_id=i, start_s=i % 5, end_s=i % 5 + 5, source_url=str(source)) for i in range(count)]
    published = {}
    polls = 0

    async def lease(agent_id, limit, preview_version):
        nonlocal polls
        await asyncio.sleep(delay)
        polls += 1
        batch = jobs[:limit]
        del jobs[:limit]
        return batch

    async def upload(candidate_id, mp4_path, **kwargs):
        size = Path(mp4_path).stat().st_size
        await asyncio.sleep(delay)
        published[candidate_id] = (time.perf_counter() - start, size)

    config = SimpleNamespace(media=SimpleNamespace(temp_dir=str(root), ffmpeg_path="ffmpeg", ffprobe_path="ffprobe"))
    client = SimpleNamespace(next_clip_preview_jobs=lease, upload_clip_preview=upload)
    with patch("src.personal_clip_jobs.flush_personal_suggestions", AsyncMock()):
        start = time.perf_counter()
        while jobs:
            await process_clip_preview_once(config, client, "bench")
    if len(published) != count:
        raise RuntimeError("Missing previews")
    print(json.dumps(dict(clips=count, polls=polls, first_s=round(published[0][0], 3),
                          total_s=round(time.perf_counter() - start, 3),
                          bytes=sum(size for _, size in published.values()))))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--clips", type=int, default=12)
    parser.add_argument("--delay-ms", type=int, default=0)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as work:
        asyncio.run(run(Path(work), args.clips, args.delay_ms / 1000))
