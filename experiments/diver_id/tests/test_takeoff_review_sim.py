from pathlib import Path
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from takeoff_review_sim import REJECT, Day, best_two, centred, review, wilson


def day(noise: float, seed: int = 3, reject: bool = False) -> Day:
    rng = np.random.default_rng(seed)
    centres = rng.normal(size=(4, 32))
    labels = [str(d) for d in range(4) for _ in range(12)]
    rows = np.stack([centres[int(d)] + noise * rng.normal(size=32) for d in labels])
    if reject:
        rows = np.vstack([rows, rng.normal(size=(3, 32))])
        labels += [REJECT] * 3
    rows = centred(rows)
    return Day(len(labels) + 5, labels, [True] * len(labels), rows @ rows.T, np.zeros((len(labels), 0)), [])


def test_clear_groups_need_few_taps_and_sort_correctly():
    found = review(day(.2), .5, .4)
    assert found["no_crops"] == 5
    assert found["human"] + found["auto"] == 48
    assert found["human"] <= 12
    assert found["right"] == found["auto"]


def test_overlapping_groups_fall_back_to_the_reviewer():
    found = review(day(3.0), .5, .4)
    assert found["auto"] <= 4
    assert found["human"] >= 44


def test_doubted_clips_and_rejects_are_never_assigned():
    sample = day(.2, reject=True)
    sample.sure[:6] = [False] * 6
    found = review(sample, .5, .4)
    assert found["rejects_assigned"] == 0
    assert found["human"] >= 6 + 3


def test_one_reference_is_not_enough():
    assert best_two(np.array([.9, .1]), ["a", "b"], 3, 2) is None
    assert best_two(np.array([.9, .8, .1]), ["a", "a", "b"], 3, 2)[0] == "a"
    assert best_two(np.array([.9, .8]), [REJECT, REJECT], 3, 1) is None


def test_wilson_bound_is_below_the_rate():
    assert 0 < wilson(95, 97) < 95 / 97
    assert wilson(0, 0) == 0
