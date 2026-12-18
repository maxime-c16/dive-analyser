"""Synthetic unit tests for motion-only diver fall detection."""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

from experiments.diver_id import fall_motion
from experiments.diver_id.fall_motion import find_falls


def _make_background(n_frames: int, height: int = 480, width: int = 270, seed: int = 0) -> np.ndarray:
    """Create a textured static pool-like background with mild sensor noise."""
    rng = np.random.default_rng(seed)
    y_grad = np.linspace(150.0, 105.0, height, dtype=np.float32)[:, None]
    x_pat = 10.0 * np.sin(np.linspace(0, 4 * math.pi, width, dtype=np.float32))[None, :]
    base = np.clip(y_grad + x_pat, 30, 220)
    # Add some static horizontal pool architecture bands.
    base[120:130, :] = 185.0
    base[280:290, :] = 70.0
    frames = np.broadcast_to(base[None, :, :], (n_frames, height, width)).copy()
    frames += rng.normal(0.0, 1.5, size=frames.shape).astype(np.float32)
    return np.clip(frames, 0, 255).astype(np.uint8)


def _draw_blob(
    frames: np.ndarray,
    frame_idx: int,
    cx: float,
    cy: float,
    rx: float = 6.0,
    ry: float = 11.0,
    intensity: int = 25,
) -> None:
    if 0 <= frame_idx < len(frames):
        cv2.ellipse(
            frames[frame_idx],
            (round(cx), round(cy)),
            (max(2, round(rx)), max(2, round(ry))),
            0.0,
            0.0,
            360.0,
            int(intensity),
            -1,
        )


def _add_parabolic_fall(
    frames: np.ndarray,
    fps: float,
    t_start: float,
    t_end: float,
    x0: float,
    y0: float,
    vx: float,
    vy0: float,
    ay: float,
    rx: float = 6.0,
    ry: float = 12.0,
    intensity: int = 25,
    jitter_px: float = 0.0,
    splash: bool = True,
    seed: int = 42,
) -> tuple[list[float], list[float]]:
    """Draw a compact blob following a gravity parabola plus optional post-entry splash."""
    rng = np.random.default_rng(seed)
    f_start = max(0, round(t_start * fps))
    f_end = min(len(frames) - 1, round(t_end * fps))
    for fi in range(f_start, f_end + 1):
        dt = fi / fps - t_start
        x = x0 + vx * dt + (float(rng.normal(0, jitter_px)) if jitter_px > 0 else 0.0)
        y = y0 + vy0 * dt + 0.5 * ay * dt * dt + (float(rng.normal(0, jitter_px)) if jitter_px > 0 else 0.0)
        _draw_blob(frames, fi, x, y, rx=rx, ry=ry, intensity=intensity)

    dur = t_end - t_start
    entry_x = x0 + vx * dur
    entry_y = y0 + vy0 * dur + 0.5 * ay * dur * dur

    if splash:
        # Expanding upward white splash plume right after water entry.
        for k in range(1, round(0.3 * fps) + 1):
            fi = f_end + k
            if fi >= len(frames):
                break
            frac = k / max(1, round(0.3 * fps))
            _draw_blob(
                frames,
                fi,
                entry_x,
                entry_y - 16.0 * frac,
                rx=10.0 + 18.0 * frac,
                ry=8.0 + 10.0 * frac,
                intensity=235,
            )

    return [x0, y0], [entry_x, entry_y]


def _add_slow_walker(
    frames: np.ndarray,
    fps: float,
    t_start: float,
    t_end: float,
    x0: float,
    y0: float,
    vx: float,
    vy: float,
    rx: float = 8.0,
    ry: float = 18.0,
) -> None:
    """Draw a person walking at constant slow speed (flat or down stairs)."""
    for fi in range(max(0, round(t_start * fps)), min(len(frames), round(t_end * fps) + 1)):
        dt = fi / fps - t_start
        _draw_blob(frames, fi, x0 + vx * dt, y0 + vy * dt, rx=rx, ry=ry, intensity=30)


def _add_exposure_flicker(frames: np.ndarray, seed: int = 7) -> np.ndarray:
    """Apply random global brightness and gain flicker to every frame."""
    rng = np.random.default_rng(seed)
    out = frames.astype(np.float32)
    for fi in range(len(out)):
        gain = 1.0 + 0.12 * math.sin(0.9 * fi) + float(rng.normal(0, 0.03))
        bias = 14.0 * math.cos(1.3 * fi) + float(rng.normal(0, 5.0))
        out[fi] = np.clip(out[fi] * gain + bias, 0, 255)
    return out.astype(np.uint8)


def _add_water_ripples(frames: np.ndarray, y_top: int = 330, seed: int = 11) -> None:
    """Add persistent shimmering specular ripples across the water region."""
    rng = np.random.default_rng(seed)
    h, w = frames.shape[1], frames.shape[2]
    for fi in range(len(frames)):
        for _ in range(35):
            rx = int(rng.integers(2, 7))
            ry = int(rng.integers(1, 3))
            cx = int(rng.integers(rx, w - rx))
            cy = int(rng.integers(y_top + ry, h - ry))
            cv2.ellipse(frames[fi], (cx, cy), (rx, ry), 0, 0, 360, 225, -1)


def test_single_parabolic_fall_with_noise() -> None:
    fps = 30.0
    frames = _make_background(150, seed=1)
    takeoff, entry = _add_parabolic_fall(
        frames,
        fps=fps,
        t_start=1.6,
        t_end=2.4,
        x0=120.0,
        y0=130.0,
        vx=18.0,
        vy0=10.0,
        ay=340.0,
        jitter_px=1.2,
        splash=True,
    )

    cands = find_falls(frames, fps=fps, target=2.45, tolerance=0.6)
    assert len(cands) == 1
    c = cands[0]
    assert c["score"] >= 0.55
    assert abs(c["end"] - 2.4) <= 0.15
    assert abs(c["start"] - 1.6) <= 0.15
    assert math.hypot(c["takeoff"][0] - takeoff[0], c["takeoff"][1] - takeoff[1]) <= 18.0
    assert math.hypot(c["entry"][0] - entry[0], c["entry"][1] - entry[1]) <= 18.0
    assert c["ambiguous"] is False
    assert len(c["points"]) >= 12
    assert all(len(p) == 5 for p in c["points"])


def test_springboard_upward_arc_takeoff() -> None:
    fps = 30.0
    frames = _make_background(150, seed=2)
    # Diver jumps UP (vy0 = -150 px/s) from y=250, rises ~35px, then accelerates down into water at y=395.
    takeoff, entry = _add_parabolic_fall(
        frames,
        fps=fps,
        t_start=1.2,
        t_end=2.3,
        x0=100.0,
        y0=250.0,
        vx=30.0,
        vy0=-150.0,
        ay=320.0,
        splash=True,
    )

    cands = find_falls(frames, fps=fps, target=2.3, tolerance=0.6)
    assert len(cands) >= 1
    c = cands[0]
    assert abs(c["end"] - 2.3) <= 0.15
    assert abs(c["start"] - 1.2) <= 0.25
    assert math.hypot(c["takeoff"][0] - takeoff[0], c["takeoff"][1] - takeoff[1]) <= 24.0
    assert math.hypot(c["entry"][0] - entry[0], c["entry"][1] - entry[1]) <= 18.0


def test_rejects_slow_walkers_and_stairs() -> None:
    fps = 30.0
    frames = _make_background(150, seed=3)
    # Horizontal walker on deck.
    _add_slow_walker(frames, fps, 0.5, 4.0, x0=40.0, y0=260.0, vx=32.0, vy=0.0)
    # Person walking down stairs at constant slow downward speed (30 px/s).
    _add_slow_walker(frames, fps, 1.0, 4.2, x0=190.0, y0=160.0, vx=-12.0, vy=32.0)

    cands = find_falls(frames, fps=fps)
    assert cands == []


def test_rejects_flicker_ripples_and_splash_only() -> None:
    fps = 30.0
    frames = _make_background(150, seed=4)
    _add_water_ripples(frames, y_top=320)
    # Standalone splash erupting upward then falling slightly.
    for k in range(12):
        fi = 70 + k
        _draw_blob(frames, fi, 140.0, 370.0 - 18.0 * math.sin(math.pi * k / 11.0), rx=14 + k, ry=10 + k, intensity=240)
    frames = _add_exposure_flicker(frames)

    cands = find_falls(frames, fps=fps)
    assert cands == []


def test_two_simultaneous_falls_and_distractors() -> None:
    fps = 30.0
    frames = _make_background(180, seed=5)
    # Distractors: slow stairs walker + water ripples.
    _add_slow_walker(frames, fps, 0.5, 5.0, x0=30.0, y0=170.0, vx=10.0, vy=28.0)
    _add_water_ripples(frames, y_top=350)

    # Fall 1 on left board ending at t = 2.6s.
    t1_take, t1_ent = _add_parabolic_fall(
        frames, fps, t_start=1.8, t_end=2.6, x0=85.0, y0=140.0, vx=12.0, vy0=-40.0, ay=360.0, splash=True, seed=10
    )
    # Fall 2 on right board ending at t = 3.1s (0.5s later).
    t2_take, t2_ent = _add_parabolic_fall(
        frames, fps, t_start=2.3, t_end=3.1, x0=195.0, y0=130.0, vx=-15.0, vy0=-30.0, ay=380.0, splash=True, seed=20
    )
    frames = _add_exposure_flicker(frames, seed=9)

    # Without target, both falls must be returned as separate candidates.
    all_cands = find_falls(frames, fps=fps)
    assert len(all_cands) >= 2
    ends = sorted(c["end"] for c in all_cands[:2])
    assert abs(ends[0] - 2.6) <= 0.18
    assert abs(ends[1] - 3.1) <= 0.18
    # Confirm distinct spatial entries.
    xs = sorted(c["entry"][0] for c in all_cands[:2])
    assert abs(xs[0] - t1_ent[0]) <= 20.0
    assert abs(xs[1] - t2_ent[0]) <= 20.0
    assert all_cands[0]["ambiguous"] is True

    # With target near fall 1 and tight tolerance, only fall 1 is returned.
    near_first = find_falls(frames, fps=fps, target=2.6, tolerance=0.25)
    assert len(near_first) == 1
    assert abs(near_first[0]["end"] - 2.6) <= 0.15
    assert math.hypot(near_first[0]["takeoff"][0] - t1_take[0], near_first[0]["takeoff"][1] - t1_take[1]) <= 22.0
    assert math.hypot(t2_take[0] - near_first[0]["takeoff"][0], 0.0) > 60.0


def test_60fps_and_edge_cases() -> None:
    fps = 60.0
    frames = _make_background(240, seed=6)
    _add_parabolic_fall(frames, fps, t_start=1.2, t_end=2.0, x0=135.0, y0=130.0, vx=10.0, vy0=-20.0, ay=360.0)
    cands = find_falls(frames, fps=fps, target=2.0, tolerance=0.5)
    assert len(cands) == 1
    assert abs(cands[0]["end"] - 2.0) <= 0.12

    # Static clip, tiny clip, and extreme full-frame occlusion/noise do not crash and return empty.
    assert find_falls(np.full((60, 120, 80), 128, dtype=np.uint8), fps=30.0) == []
    assert find_falls(np.zeros((3, 120, 80), dtype=np.uint8), fps=30.0) == []
    rng = np.random.default_rng(99)
    noisy = _make_background(40, height=120, width=80, seed=14)
    noisy[15:25] = rng.integers(0, 256, size=(10, 120, 80), dtype=np.uint8)
    assert find_falls(noisy, fps=30.0) == []

    with pytest.raises(ValueError, match="3D"):
        find_falls(np.zeros((10, 10), dtype=np.uint8), fps=30.0)


def test_rejects_foreground_arm_wave() -> None:
    fps = 30.0
    frames = _make_background(150, seed=12)
    # Huge foreground person enters halfway through and waves an arm down repeatedly.
    for fi in range(60, 140):
        cv2.rectangle(frames[fi], (10, 220), (115, 479), 20, -1)
        arm_phase = (fi - 60) % 24
        if arm_phase < 10:
            t = arm_phase / fps
            cy = 240.0 + 180.0 * t * t
            _draw_blob(frames, fi, 118.0, cy, rx=7.0, ry=9.0, intensity=35)

    cands = find_falls(frames, fps=fps)
    assert cands == []


def test_cli_outputs_valid_json(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    fps = 30.0
    frames = _make_background(120, seed=13)
    _add_parabolic_fall(frames, fps, t_start=1.1, t_end=1.9, x0=130.0, y0=120.0, vx=10.0, vy0=0.0, ay=360.0)

    monkeypatch.setattr(fall_motion, "decode_gray", lambda _p, fps=30.0: frames)
    monkeypatch.setattr(sys, "argv", ["fall_motion.py", str(Path("dummy.mp4")), "--target", "1.9", "--fps", "30"])
    fall_motion.main()
    payload = json.loads(capsys.readouterr().out)
    assert len(payload) == 1
    assert set(payload[0]) == {"score", "start", "end", "points", "takeoff", "entry", "ambiguous"}

