"""Scan a local session original and emit timestamped proposals."""

import argparse
import json
import math
from pathlib import Path
import subprocess
import sys

import cv2
import numpy as np

from .camera_match import UnknownCamera, camera_spans, match_recording
from .crossing import FPS, STABLE_VISUAL_THRESHOLDS, VISUAL_THRESHOLDS, proposals
from .occlusion import Occlusion

VISUAL = VISUAL_THRESHOLDS | STABLE_VISUAL_THRESHOLDS


def decoder_profiles(stream, *, mac, use_fast=True):
    standard = "fps=15,scale=320:320"
    software = ([], standard)
    if not mac:
        return [software]
    hardware = (["-hwaccel", "videotoolbox"], standard)
    # For AVC through 1080p, avoid transferring every full-resolution frame
    # from VideoToolbox. Bound CPU use and keep the hardware retry available.
    width, height = stream.get("width") or 0, stream.get("height") or 0
    if (
        use_fast and stream.get("codec_name") == "h264"
        and stream.get("pix_fmt") in ("yuv420p", "yuv420p10le")
        and 0 < min(width, height) <= 1080 and max(width, height) <= 1920
    ):
        return [(["-threads", "4"], standard), hardware, software]
    side_data = stream.get("side_data_list", [])
    display = next((item for item in side_data if "rotation" in item), {})
    # Match the linear part of an upright, unmirrored quarter-turn matrix.
    # A roll or mirror needs the standard autorotate graph.
    matrix = [line.partition(":")[2].split() for line in display.get("displaymatrix", "").strip().splitlines()]
    quarter_turn = len(matrix) == 3 and matrix[:2] == [["0", "65536", "0"], ["-65536", "0", "0"]]
    # No display transform means the same late transfer works in landscape.
    # A matrix with zero rotation could still be mirrored, so exclude it.
    upright = not any("displaymatrix" in item or "rotation" in item for item in side_data)
    # Keep the frames on the GPU until fps drops unused frames. This profile
    # preserves the exact orientation and gray pixels of the standard graph
    # for the measured portrait iPhone HEVC Main 10 format.
    if (
        use_fast
        and stream.get("codec_name") == "hevc"
        and stream.get("pix_fmt") == "yuv420p10le"
        and (upright or (display.get("rotation") == -90 and quarter_turn))
    ):
        late_transfer = (
            [*hardware[0], "-hwaccel_output_format", "videotoolbox_vld", "-noautorotate"],
            "fps=15,hwdownload,format=p010le," + ("" if upright else "transpose=clock,") + "scale=320:320",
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
    source = (args.ffmpeg, args.video, 0, end, geometry, args.assets / "camera_references.npz")
    spans = (
        [(0, end, match_recording(*source), None)]
        if args.global_camera else camera_spans(*source, backgrounds=True)
    )
    profiles = decoder_profiles(stream, mac=sys.platform == "darwin", use_fast=not args.standard_decode)
    model = None
    if any(view is not None and view[0] not in VISUAL for _, _, view, _ in spans):
        with np.load(args.assets / "crossing_model.npz", allow_pickle=False) as weights:
            model = [weights[key] for key in weights.files]
    camera_seconds = {}
    rows = []
    occlusion_report = []
    independent_lanes = getattr(args, "independent_lanes", False)
    recovered = []
    for start, stop, view, background in spans:
        if view is None:
            if on_progress is not None:
                on_progress(stop / end)
            continue
        camera, alignment = view
        camera_seconds[camera] = camera_seconds.get(camera, 0) + stop - start
        valid_pixels = None
        if background is not None and alignment is not None:
            height, width = background.shape
            valid_pixels = cv2.warpPerspective(
                np.full_like(background, 255), alignment, (width, height),
            )

        def segment_progress(fraction, start=start, stop=stop):
            on_progress((start + fraction * (stop - start)) / end)

        rows.extend(proposals(
            args.ffmpeg,
            args.video,
            geometry[camera],
            None if camera in VISUAL else model,
            start,
            stop,
            VISUAL.get(camera, 0.35),
            [136, 192, 153, 176] if camera == "insep-sep29" else None,
            profiles=profiles,
            spacing=math.ceil(min(1.4 if camera in STABLE_VISUAL_THRESHOLDS else 2.4, stop - start) * FPS),
            stable_camera=camera in STABLE_VISUAL_THRESHOLDS or camera == "insep-nov24",
            alignment=alignment,
            on_progress=segment_progress if on_progress is not None else None,
            occlusion=None if args.global_camera else Occlusion(background, geometry[camera], valid_pixels),
            on_occlusion=(
                lambda t, score, *signals: occlusion_report.append(
                    [round(t, 3), round(float(score), 5), *map(float, signals)]
                )
            ) if args.occlusion_report is not None else None,
            independent_lanes=independent_lanes,
            on_recovered=(
                lambda t, score, lane, camera=camera: recovered.append(
                    [round(t, 3), round(float(score), 5), camera, lane]
                )
            ) if independent_lanes else None,
        ))
    if args.occlusion_report is not None:
        args.occlusion_report.write_text(json.dumps({
            "events": occlusion_report,
            "spans": [[start, stop, view[0] if view else None] for start, stop, view, _ in spans],
        }, allow_nan=False))
    result = {
        "camera": max(camera_seconds, key=camera_seconds.get),
        "events": [[round(t, 3), round(float(score), 5)] for t, score in rows],
    }
    if independent_lanes:
        # Events added by per-lane peaks, also listed in "events".
        result["recovered"] = sorted(recovered)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("video", type=Path)
    parser.add_argument("--assets", required=True, type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--seconds", type=float)
    parser.add_argument("--standard-decode", action="store_true")
    parser.add_argument("--global-camera", action="store_true", help="Use one camera calibration for benchmarking")
    parser.add_argument("--occlusion-report", type=Path, help="Record local calibration and occlusion diagnostics")
    parser.add_argument("--progress", action="store_true", help="Report PROGRESS lines on stderr")
    parser.add_argument(
        "--independent-lanes", action="store_true",
        help="Offline scans: also propose close dives from separate boards using per-lane peaks",
    )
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
