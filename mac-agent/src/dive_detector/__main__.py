"""Scan a local session original and emit timestamped proposals."""

import argparse
import json
import math
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np

from .camera_match import UnknownCamera, match_recording
from .crossing import FPS, NOVEMBER_VISUAL_THRESHOLDS, VISUAL_THRESHOLDS, proposals

VISUAL = VISUAL_THRESHOLDS | NOVEMBER_VISUAL_THRESHOLDS


def decoder_profiles(stream, *, mac, use_fast=True):
    standard = "fps=15,scale=320:320"
    software = ([], standard)
    if not mac:
        return [software]
    hardware = (["-hwaccel", "videotoolbox"], standard)
    side_data = stream.get("side_data_list", [])
    display = next((item for item in side_data if "rotation" in item), {})
    # Match the linear part of an upright, unmirrored quarter-turn matrix.
    # A roll or mirror needs the standard autorotate graph.
    matrix = [line.partition(":")[2].split() for line in display.get("displaymatrix", "").strip().splitlines()]
    quarter_turn = len(matrix) == 3 and matrix[:2] == [["0", "65536", "0"], ["-65536", "0", "0"]]
    # Keep the frames on the GPU until fps drops unused frames. This profile
    # preserves the exact orientation and gray pixels of the standard graph
    # for the measured portrait iPhone HEVC Main 10 format.
    if (
        use_fast
        and stream.get("codec_name") == "hevc"
        and stream.get("pix_fmt") == "yuv420p10le"
        and display.get("rotation") == -90
        and quarter_turn
    ):
        late_transfer = (
            [*hardware[0], "-hwaccel_output_format", "videotoolbox_vld", "-noautorotate"],
            "fps=15,hwdownload,format=p010le,transpose=clock,scale=320:320",
        )
        return [late_transfer, hardware, software]
    return [hardware, software]


def report_progress(fraction):
    """One stderr line per decoded chunk; the worker turns it into a progress bar."""
    print(f"PROGRESS {min(1.0, max(0.0, fraction)):.4f}", file=sys.stderr, flush=True)


def scan(args, on_progress=None):
    probe = json.loads(subprocess.check_output([
        args.ffprobe, "-v", "error", "-show_streams", "-show_format",
        "-of", "json", str(args.video),
    ]))
    stream = next(item for item in probe["streams"] if item.get("codec_type") == "video")
    duration = float(probe["format"]["duration"])
    end = duration if args.seconds is None else min(duration, args.seconds)
    if not math.isfinite(end) or end < 0.5:
        raise ValueError("Invalid source duration.")

    cv2.setNumThreads(1)
    geometry = json.loads(Path(__file__).with_name("crossing_cameras.json").read_text())
    camera, alignment = match_recording(
        args.ffmpeg, args.video, 0, end, geometry, args.assets / "camera_references.npz"
    )
    model = None
    if camera not in VISUAL:
        with np.load(args.assets / "crossing_model.npz", allow_pickle=False) as weights:
            model = [weights[key] for key in weights.files]
    rows = proposals(
        args.ffmpeg,
        args.video,
        geometry[camera],
        model,
        0,
        end,
        VISUAL.get(camera, 0.35),
        [136, 192, 153, 176] if camera == "insep-sep29" else None,
        profiles=decoder_profiles(stream, mac=sys.platform == "darwin", use_fast=not args.standard_decode),
        spacing=math.ceil(min(1.4 if camera in NOVEMBER_VISUAL_THRESHOLDS else 2.4, end) * FPS),
        stable_camera=camera in NOVEMBER_VISUAL_THRESHOLDS or camera == "insep-nov24",
        alignment=alignment,
        on_progress=on_progress,
    )
    return {
        "camera": camera,
        "events": [[round(t, 3), round(float(score), 5)] for t, score in rows],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--assets", required=True, type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--seconds", type=float)
    parser.add_argument("--standard-decode", action="store_true")
    parser.add_argument("--progress", action="store_true", help="Report PROGRESS lines on stderr")
    args = parser.parse_args()
    try:
        print(json.dumps(scan(args, report_progress if args.progress else None), allow_nan=False))
    except UnknownCamera:
        return 2
    except (OSError, ValueError, RuntimeError, StopIteration, KeyError, subprocess.SubprocessError) as exc:
        print(f"Session scan failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
