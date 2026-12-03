import numpy as np

from src.dive_detector import crossing
from src.dive_detector.occlusion import Occlusion, event_score, is_obstructed


LANES = [[16, 144, 120, 166], [176, 304, 120, 166]]


def textured(seed):
    # Independent coarse features imitate a pool structure and a close object.
    rng = np.random.default_rng(seed)
    cells = rng.integers(30, 200, (80, 80), dtype=np.uint8)
    return cells.repeat(4, axis=0).repeat(4, axis=1)


def test_loses_both_zones_when_lens_is_covered():
    reference = textured(2)
    detector = Occlusion(reference, LANES)
    covered = textured(7)
    assert detector.score(covered, covered)[1] > 0.95
    flat = np.full_like(reference, 155)
    assert detector.score(flat, flat) == (1, 1, 1, 1)


def test_leaves_visible_zone_and_exposure_changes_alone():
    reference = textured(2)
    detector = Occlusion(reference, LANES)
    covered = textured(7)
    covered[:, 160:] = reference[:, 160:]
    assert detector.score(covered, covered)[2] == 0
    brighter = reference + 20
    assert detector.score(brighter, brighter) == (0, 0, 0, 0)


def test_event_requires_sustained_obstruction_and_fails_open_at_boundary():
    scores = np.zeros((30, 4), dtype=np.float32)
    scores[8:22, 1] = 1
    assert event_score(scores, 15) == (0, 1, 0, 0)
    assert event_score(scores, 8) == (0, 0, 0, 0)
    assert event_score(scores, 3) == (0, 0, 0, 0)


def test_large_foreground_must_cover_all_zones():
    reference = textured(2)
    detector = Occlusion(reference, LANES)
    covered = reference.copy()
    covered[65:245, 50:270] = 15
    assert is_obstructed(*detector.score(covered, covered))
    covered[:, 160:] = reference[:, 160:]
    assert not is_obstructed(*detector.score(covered, covered))


def test_cropped_zone_without_background_evidence_stays_eligible():
    reference = textured(2)
    cropped = np.full_like(reference, 255)
    cropped[:, :160] = 0
    detector = Occlusion(reference, LANES, cropped)
    covered = textured(7)
    assert not is_obstructed(*detector.score(covered, covered))


def test_proposals_omit_only_the_event_inside_the_obstruction(monkeypatch):
    signal = np.zeros((1, 150))
    signal[0, 30] = signal[0, 90] = 20
    scores = np.zeros((150, 4))
    scores[79:102, 1:3] = 1
    monkeypatch.setattr(crossing, "crossing_strength", lambda *args, **kwargs: (signal, scores))
    events = crossing.proposals(
        "ffmpeg", "video", [LANES[0]], None, 0, 10, 10,
        profiles=[], occlusion=Occlusion(None, LANES),
    )
    assert events == [(2.2, 20)]
