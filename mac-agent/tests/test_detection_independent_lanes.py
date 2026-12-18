"""Opt-in per-lane proposals recover close dives from separate boards."""

import argparse
import json

import numpy as np
import pytest

from src.dive_detector import __main__ as cli
from src.dive_detector import crossing
from src.dive_detector.occlusion import Occlusion


LANES = [[16, 144, 120, 166], [176, 304, 120, 166]]
THRESHOLD = 10
SPACING = 36  # 2.4 s, the spacing of the non-stable cameras


def bump(signal, lane, frame, height):
    # A crossing stays visible for a few frames, like the lagged product in video_signal.
    for offset, scale in zip(range(-3, 4), (0.25, 0.5, 0.8, 1, 0.8, 0.5, 0.25)):
        signal[lane, frame + offset] = max(signal[lane, frame + offset], height * scale)


def fake_strength(signal, coverage=None):
    """Serve each decoded chunk (with its margins) from one session-long timeline."""
    calls = []

    def strength(command, lanes, **kwargs):
        a = round(float(command[5]) * crossing.FPS)
        b = a + round(float(command[9]) * crossing.FPS)
        calls.append((a, b))
        visibility = np.empty(0) if coverage is None else coverage[a:b]
        return signal[: len(lanes), a:b], visibility

    strength.calls = calls
    return strength


def run(monkeypatch, signal, *, end=None, coverage=None, occlusion=None, **kwargs):
    monkeypatch.setattr(crossing, "crossing_strength", fake_strength(signal, coverage))
    end = signal.shape[1] / crossing.FPS if end is None else end
    return crossing.proposals(
        "ffmpeg", "video", LANES, None, 0, end, THRESHOLD,
        profiles=[], spacing=SPACING, occlusion=occlusion, **kwargs,
    )


def close_pair(n=300, first=60, gap=15):
    signal = np.zeros((2, n), dtype=np.float32)
    bump(signal, 0, first, 20)
    bump(signal, 1, first + gap, 18)
    return signal


def test_default_output_merges_close_dives_and_flag_recovers_the_second(monkeypatch):
    signal = close_pair()
    assert run(monkeypatch, signal) == [(60 / 15 + 0.2, 20)]
    recovered = []
    events = run(
        monkeypatch, signal, independent_lanes=True,
        on_recovered=lambda *row: recovered.append(row),
    )
    assert events == [(60 / 15 + 0.2, 20), (75 / 15 + 0.2, 18)]
    assert recovered == [(75 / 15 + 0.2, 18, 1)]


def test_flag_is_a_no_op_without_close_dives_or_with_one_lane(monkeypatch):
    signal = np.zeros((2, 600), dtype=np.float32)
    bump(signal, 0, 60, 20)
    bump(signal, 1, 200, 15)
    bump(signal, 0, 400, 12)
    bump(signal, 1, 402, 11)  # the same descent seen by both lanes
    default = run(monkeypatch, signal)
    assert len(default) == 3
    assert run(monkeypatch, signal, independent_lanes=True) == default

    monkeypatch.setattr(crossing, "crossing_strength", fake_strength(close_pair()))
    single = crossing.proposals(
        "ffmpeg", "video", LANES[:1], None, 0, 20, THRESHOLD, profiles=[], spacing=SPACING,
        independent_lanes=True,
    )
    assert single == [(60 / 15 + 0.2, 20)]


def test_overlapping_lanes_seeing_the_same_descent_stay_one_event():
    signal = np.zeros((2, 200), dtype=np.float32)
    bump(signal, 0, 60, 20)
    bump(signal, 1, 61, 14)
    # A later bump that the first lane also sees is the tail of one descent
    # through overlapping zones, not a second diver.
    bump(signal, 1, 75, 18)
    bump(signal, 0, 76, 10)
    kept = [(60, crossing.lane_of(signal, 60))]
    assert crossing.independent_lane_peaks(signal, signal, kept, THRESHOLD, SPACING) == []


def test_stacked_lanes_crossed_in_sequence_stay_one_event():
    signal = np.zeros((2, 200), dtype=np.float32)
    bump(signal, 0, 60, 20)
    bump(signal, 1, 66, 19)  # the lower zone, 0.4 s later
    kept = [(60, 0)]
    assert crossing.independent_lane_peaks(signal, signal, kept, THRESHOLD, SPACING) == []


def test_weak_echo_next_to_a_strong_dive_is_suppressed():
    signal = np.zeros((2, 200), dtype=np.float32)
    bump(signal, 0, 60, 80)
    bump(signal, 1, 80, 12)  # above threshold, but far weaker than the dive
    assert crossing.independent_lane_peaks(signal, signal, [(60, 0)], THRESHOLD, SPACING) == []


def test_rescue_proposals_block_lane_peaks_nearby():
    signal = close_pair()
    assert crossing.independent_lane_peaks(signal, signal, [(60, None)], THRESHOLD, SPACING) == []


def test_three_lanes_keep_each_board_once():
    signal = np.zeros((3, 200), dtype=np.float32)
    bump(signal, 0, 60, 20)
    bump(signal, 1, 75, 18)
    bump(signal, 2, 90, 16)
    extra = crossing.independent_lane_peaks(signal, signal, [(60, 0)], THRESHOLD, SPACING)
    assert [(frame, lane) for frame, _, lane in extra] == [(75, 1), (90, 2)]


def test_close_dives_across_a_chunk_boundary_are_found_once(monkeypatch):
    boundary = crossing.CHUNK_SECONDS * crossing.FPS
    signal = np.zeros((2, boundary + 600), dtype=np.float32)
    bump(signal, 0, boundary - 8, 20)
    bump(signal, 1, boundary + 7, 18)
    bump(signal, 0, boundary + 300, 20)  # one dive past the boundary, no neighbour
    strength = fake_strength(signal)
    monkeypatch.setattr(crossing, "crossing_strength", strength)
    events = crossing.proposals(
        "ffmpeg", "video", LANES, None, 0, signal.shape[1] / crossing.FPS, THRESHOLD,
        profiles=[], spacing=SPACING, independent_lanes=True,
    )
    assert len(strength.calls) == 2
    assert [round(t, 3) for t, _ in events] == [
        round((boundary - 8) / 15 + 0.2, 3),
        round((boundary + 7) / 15 + 0.2, 3),
        round((boundary + 300) / 15 + 0.2, 3),
    ]


def test_segment_bounds_apply_to_recovered_events(monkeypatch):
    signal = close_pair(gap=20)
    # The second dive peaks inside the decoded range but after the segment end.
    events = run(monkeypatch, signal, end=82 / 15, independent_lanes=True)
    assert events == [(60 / 15 + 0.2, 20)]


def test_recovered_event_inside_an_obstruction_is_dropped(monkeypatch):
    signal = close_pair()
    coverage = np.zeros((300, 4), dtype=np.float32)
    coverage[66:90, 1:3] = 1  # the camera is covered around the second dive only
    recovered = []
    events = run(
        monkeypatch, signal, coverage=coverage, occlusion=Occlusion(None, LANES),
        independent_lanes=True, on_recovered=lambda *row: recovered.append(row),
    )
    assert events == [(60 / 15 + 0.2, 20)]
    assert recovered == []

    coverage[:] = 0
    assert len(run(
        monkeypatch, signal, coverage=coverage, occlusion=Occlusion(None, LANES),
        independent_lanes=True,
    )) == 2


def test_model_cameras_score_each_lane_with_one_audio_decode(monkeypatch):
    signal = close_pair()
    decodes = []

    def bands(command):
        decodes.append(command)
        return np.zeros((signal.shape[1], 4))

    monkeypatch.setattr(crossing, "audio_bands", bands)
    # Stand-in forest: column 12 is the strongest crossing over the last five
    # frames, so each probability peak sits two frames after the crossing.
    monkeypatch.setattr(crossing, "probabilities", lambda model, x: np.expm1(x[:, 12]) / 20)
    monkeypatch.setattr(crossing, "crossing_strength", fake_strength(signal))

    def scan(**kwargs):
        return crossing.proposals(
            "ffmpeg", "video", LANES, ["model"], 0, 20, 0.35,
            profiles=[], spacing=SPACING, **kwargs,
        )

    default = scan()
    assert len(decodes) == 1 and len(default) == 1
    decodes.clear()
    events = scan(independent_lanes=True)
    assert len(decodes) == 1
    assert [round(t, 3) for t, _ in events] == [round(62 / 15, 3), round(77 / 15, 3)]


def scan_args(tmp_path, **overrides):
    values = dict(
        video=tmp_path / "session.mov", assets=tmp_path, ffmpeg="ffmpeg", ffprobe="ffprobe",
        seconds=None, standard_decode=False, global_camera=True, occlusion_report=None,
        progress=False, independent_lanes=False,
    )
    values.update(overrides)
    return argparse.Namespace(**values)


@pytest.mark.parametrize("enabled", [False, True])
def test_cli_flag_reaches_proposals_and_reports_recovered_events(monkeypatch, tmp_path, enabled):
    probe = {"streams": [{"codec_type": "video", "codec_name": "hevc"}], "format": {"duration": "30"}}
    monkeypatch.setattr(cli.subprocess, "check_output", lambda *a, **k: json.dumps(probe).encode())
    monkeypatch.setattr(cli, "match_recording", lambda *a: ("snmt-oct04", None))
    seen = {}

    def proposals(*args, independent_lanes=False, on_recovered=None, **kwargs):
        seen["independent_lanes"] = independent_lanes
        if on_recovered is not None:
            on_recovered(5.2, 18.0, 1)
        return [(4.2, 20.0), (5.2, 18.0)] if independent_lanes else [(4.2, 20.0)]

    monkeypatch.setattr(cli, "proposals", proposals)
    result = cli.scan(scan_args(tmp_path, independent_lanes=enabled))
    assert seen["independent_lanes"] is enabled
    if enabled:
        assert result["events"] == [[4.2, 20.0], [5.2, 18.0]]
        assert result["recovered"] == [[5.2, 18.0, "snmt-oct04", 1]]
    else:
        assert result == {"camera": "snmt-oct04", "events": [[4.2, 20.0]]}


def test_cli_parses_independent_lanes(monkeypatch, tmp_path):
    captured = {}
    monkeypatch.setattr(cli, "scan", lambda args, progress: captured.setdefault("args", args) and {})
    monkeypatch.setattr(
        cli.sys, "argv", ["dive_detector", "video.mov", "--assets", str(tmp_path), "--independent-lanes"],
    )
    assert cli.main() == 0
    assert captured["args"].independent_lanes is True
