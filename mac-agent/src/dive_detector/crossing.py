"""Propose review clips from downward crossings and nearby sound changes."""

import argparse
import json
import math
import subprocess
import sys
from bisect import bisect_right
from pathlib import Path

import cv2
import numpy as np
from scipy.ndimage import maximum_filter1d, median_filter
from scipy.signal import find_peaks

from .camera_match import SIZE, UnknownCamera, match_recording
from .forest import probabilities
from .occlusion import SAMPLE_STEP, event_score, is_obstructed

FPS = 15
CHUNK_SECONDS = 300
CAMERAS = Path(__file__).with_name("crossing_cameras.json")
VISUAL_THRESHOLDS = {"snmt-oct04": 10.0, "f0s003-visual": 9.0}
STABLE_VISUAL_THRESHOLDS = {
    "snmt-nov25": 10.0,
    "insep-platform-nov10": 9.0,
    "snmt-nov14": 10.0,
    "snmt-dec05-portrait-wide": 7.0,
    "snmt-dec05-portrait-boards": 8.0,
    "dec06-raised-railing": 8.0,
    "insep-water-level": 10.0,
}


def video_signal(command, lanes, *, stable_camera=False, alignment=None, occlusion=None):
    rows = [[] for _ in lanes]
    moving = []
    previous = None
    coverage = []
    with subprocess.Popen(command, stdout=subprocess.PIPE) as decoder:
        while frame_bytes := decoder.stdout.read(SIZE * SIZE):
            source = np.frombuffer(frame_bytes, np.uint8).reshape(SIZE, SIZE)
            frame = source
            if alignment is not None:
                frame = cv2.warpPerspective(frame, alignment, (SIZE, SIZE))
            if occlusion is not None:
                # Sample the small background model at 5 Hz in the same decode.
                score = occlusion.score(frame, source) if len(coverage) % SAMPLE_STEP == 0 else coverage[-1]
                coverage.append(score)
            motion = cv2.absdiff(frame, previous if previous is not None else frame)
            previous = frame
            if stable_camera:
                moving.append(np.mean(motion[::4, ::4] > 12) > 0.18)
            motion = cv2.blur(motion, (5, 3))
            for samples, (left, right, upper, lower) in zip(rows, lanes):
                samples.append(
                    np.stack(
                        [
                            motion[y - 2 : y + 3, left:right].max(axis=0)
                            for y in (upper, lower)
                        ]
                    )
                )
        if decoder.wait():
            raise RuntimeError("FFmpeg could not decode the video.")
    if previous is None:
        raise ValueError("No frames in the requested interval.")
    # A camera move can inflate the noise floor of the whole chunk. Leave a
    # short margin around broad motion so it also cannot generate a crossing.
    static = ~maximum_filter1d(np.asarray(moving), 9) if stable_camera else None
    signals = []
    for samples in rows:
        motion = np.asarray(samples, dtype=np.float32)
        if static is not None and not static.any():
            signals.append(np.zeros(len(motion), dtype=np.float32))
            continue
        baseline = motion if static is None else motion[static]
        motion /= np.maximum(np.percentile(baseline, 90, axis=0), 4)
        if static is not None:
            motion[~static] = 0
        upper = maximum_filter1d(motion[:, 0], 21, axis=1)
        earlier = np.zeros_like(upper)
        for lag in range(1, 9):
            np.maximum(earlier[lag:], upper[:-lag], out=earlier[lag:])
        signals.append(np.sqrt(np.max(earlier * motion[:, 1], axis=1)))
    return np.asarray(signals), np.asarray(coverage, dtype=np.float32)


def audio_features(command):
    audio = np.frombuffer(subprocess.check_output(command), np.int16)
    if not len(audio):
        raise ValueError("This detector requires a synchronized audio track.")
    frames = np.lib.stride_tricks.sliding_window_view(np.pad(audio, (0, 1024)), 1024)[
        ::800
    ]
    frequencies = np.fft.rfftfreq(1024, 1 / 12000)
    power = np.abs(np.fft.rfft(frames * np.hanning(1024))) ** 2
    levels = np.column_stack(
        [
            np.log1p(power[:, (frequencies >= lo) & (frequencies < hi)].mean(axis=1))
            for lo, hi in [(125, 400), (400, 1000), (1000, 2200), (2200, 5700)]
        ]
    )
    levels -= median_filter(levels, (75, 1), mode="nearest")
    return levels / np.maximum(1, np.percentile(levels, 85, axis=0))


def decode_command(ffmpeg, video, start, duration):
    command = [
        ffmpeg,
        "-nostdin",
        "-v",
        "error",
        "-ss",
        str(start),
        "-i",
        str(video),
        "-t",
        str(duration),
    ]
    return command


def crossing_strength(command, lanes, *, stable_camera, alignment, profiles, occlusion):
    for index, (input_options, filters) in enumerate(profiles):
        try:
            return video_signal(
                command[:4] + input_options + command[4:] + [
                    "-map", "0:v:0", "-vf", filters, "-pix_fmt", "gray", "-f", "rawvideo", "-"
                ],
                lanes,
                stable_camera=stable_camera,
                alignment=alignment,
                occlusion=occlusion,
            )
        except (RuntimeError, ValueError):
            if index + 1 == len(profiles):
                raise
            print("Video decoder failed; using the next decoder for this recording.", file=sys.stderr)
    raise RuntimeError("No decoder available.")


def audiovisual_features(command, gate):
    bands = audio_features(
        command + ["-map", "0:a:0", "-ac", "1", "-ar", "12000", "-f", "s16le", "-"]
    )
    if abs(len(gate) - len(bands)) > FPS:
        raise ValueError("Audio and video durations differ by more than a second.")
    n = min(len(gate), len(bands))
    gate = gate[:n]
    strength = np.log1p(gate)
    rows = np.column_stack(
        [strength, strength - np.log1p(median_filter(gate, 75)), bands[:n]]
    )
    rows = np.pad(rows, ((30, 30), (0, 0)), mode="edge")
    return np.column_stack(
        [
            np.maximum.reduce([rows[30 + i : 30 + i + n] for i in range(lo, hi)])
            for lo, hi in [(-22, -10), (-10, -4), (-4, 1), (1, 6), (6, 14), (14, 24)]
        ]
    )


def pick_peaks(scores, first, threshold, spacing, delay=0):
    peaks = find_peaks(np.pad(scores, 1), height=threshold, distance=spacing)[0] - 1
    return [((first + i) / FPS + delay, scores[i]) for i in peaks]


def proposals(
    ffmpeg,
    video,
    lanes,
    model,
    start,
    end,
    threshold,
    rescue=None,
    *,
    profiles,
    spacing=36,
    stable_camera=False,
    alignment=None,
    on_progress=None,
    occlusion=None,
    on_occlusion=None,
):
    # Decode a context margin on both sides. Suppress competing peaks once on the
    # combined timeline so a dive at a chunk boundary can generate just one clip.
    scores = []
    rescue_scores = []
    coverage = []
    first = round(start * FPS)
    last = round(end * FPS)
    for i in range(first, last, CHUNK_SECONDS * FPS):
        j = min(i + CHUNK_SECONDS * FPS, last)
        a, b = max(first, i - 3 * FPS), min(last, j + 3 * FPS)
        command = decode_command(ffmpeg, video, a / FPS, (b - a) / FPS)
        scan_lanes = lanes if rescue is None else [*lanes, rescue]
        signals, visibility = crossing_strength(
            command, scan_lanes, stable_camera=stable_camera, alignment=alignment, profiles=profiles,
            occlusion=occlusion,
        )
        gate = signals[: len(lanes)].max(axis=0)
        interior = slice(i - a, j - a)
        x = gate if model is None else audiovisual_features(command, gate)
        if j < last and len(x[interior]) != j - i:
            raise ValueError("Incomplete video or audio in an interior chunk.")
        if len(x[interior]):
            scores.append(
                x[interior] if model is None else probabilities(model, x[interior])
            )
            if occlusion is not None:
                coverage.append(visibility[interior][: len(x[interior])])
            if rescue is not None:
                rescue_scores.append(signals[-1, interior][: len(x[interior])])
        if on_progress is not None:
            on_progress((j - first) / max(1, last - first))
    if not scores:
        return []
    votes = np.concatenate(scores)
    rows = pick_peaks(
        votes, first, threshold, spacing=spacing, delay=0.2 if model is None else 0
    )
    if rescue_scores:
        # A clear descent in the far board's flight path can stand on its own.
        # One second preserves adjacent dives while merging the two signals for a dive.
        times = [t for t, _ in rows]
        for t, _ in pick_peaks(
            np.concatenate(rescue_scores), first, 8, spacing=30, delay=0.2
        ):
            left = bisect_right(times, t - 1)
            if left == len(times) or times[left] >= t + 1:
                rows.append((t, threshold))
    rows = sorted((t, score) for t, score in rows if start <= t < end)
    if occlusion is None:
        return rows
    visibility = np.concatenate(coverage)
    visible_rows = []
    for t, score in rows:
        evidence = event_score(visibility, round(t * FPS) - first)
        if on_occlusion is not None:
            on_occlusion(t, score, *evidence)
        if not is_obstructed(*evidence):
            visible_rows.append((t, score))
    return visible_rows
