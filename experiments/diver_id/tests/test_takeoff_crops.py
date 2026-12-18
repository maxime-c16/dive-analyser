from pathlib import Path
import sys

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import takeoff_crops as tc

FPS = tc.MFPS


def parabola_blobs(t0=1.0, t1=2.2, x0=100.0, y_top=200.0, c=150.0, vx=20.0, size=12.0, apex=1.25):
    rows = []
    for f in range(round(t0 * FPS), round(t1 * FPS) + 1):
        t = f / FPS
        rows.append((f, x0 + vx * (t - apex), y_top + c * (t - apex) ** 2, size, size / 2, size * size / 2))
    return np.array(rows, float)


def noise_blobs(n=300, seed=0, frames=(0, 90)):
    rng = np.random.default_rng(seed)
    f = rng.integers(*frames, n)
    return np.c_[f, rng.uniform(0, 360, n), rng.uniform(450, 640, n), rng.uniform(4, 10, n), rng.uniform(4, 10, n), rng.uniform(20, 60, n)]


def test_fit_fall_finds_gravity_parabola_among_water_noise():
    fall = parabola_blobs()
    blobs = np.vstack([fall, noise_blobs()])
    fit = tc.fit_fall(blobs, target=2.2 * FPS)
    assert fit is not None
    assert abs(fit["c"] - 150) < 15
    assert abs(fit["apex"] - 1.25) < .06
    assert abs(fit["end"] / FPS - 2.2) < .1
    x, y = tc.fall_point(fit, 1.25)
    assert abs(x - 100) < 4 and abs(y - 200) < 4


def test_fit_fall_rejects_walk_and_noise_only():
    walk = np.array([(f, 50 + 2 * f, 300.0, 30, 10, 200) for f in range(90)], float)
    assert tc.fit_fall(np.vstack([walk, noise_blobs(seed=3)]), target=70) is None


def test_fit_fall_prefers_the_fall_ending_on_time():
    late = parabola_blobs(t0=1.0, t1=2.2, x0=100)
    early = parabola_blobs(t0=.2, t1=1.4, x0=280, apex=.45)
    fit = tc.fit_fall(np.vstack([late, early]), target=2.2 * FPS)
    assert fit is not None and abs(tc.fall_point(fit, 1.25)[0] - 100) < 5


def test_falls_reports_a_competing_dive_elsewhere():
    one = parabola_blobs(x0=80)
    two = parabola_blobs(x0=290, vx=-15)
    best, other = tc.falls(np.vstack([one, two]), target=2.2 * FPS)
    assert best is not None and other is not None
    alone, none = tc.falls(one, target=2.2 * FPS)
    assert alone is not None and none is None


def test_motion_blobs_follow_a_moving_square_not_static_flicker():
    rng = np.random.default_rng(0)
    frames = np.full((30, 120, 80), 120, np.uint8)
    frames[:, 90:] = rng.integers(100, 140, (30, 30, 80))  # flickering water
    for t in range(14):
        frames[t, 4 + 6 * t:16 + 6 * t, 30:38] = 230
    blobs = tc.motion_blobs(frames)
    big = blobs[blobs[:, 5] >= 60]
    assert len(big) >= 8
    ys = [big[big[:, 0] == t][:, 2].min() for t in (4, 9) if (big[:, 0] == t).any()]
    assert len(ys) == 2 and ys[1] > ys[0]


def box(cx, cy, h=100, w=35, conf=.8):
    return [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2, conf]


def test_find_anchors_skips_people_still_there_after_entry():
    times = {f: f / 15 for f in range(15)}
    diver, coach = box(200, 300), box(240, 300)
    dets = {f: np.array([diver, coach]) for f in times}

    def path_at(t):
        return 205.0, 290.0

    found = tc.find_anchors(dets, times, path_at, 100, [np.array([coach])], apex=.9)
    assert found and found[0][1] == 0
    assert len({n for _, n, _ in found}) == 1  # one candidate per person
    assert tc.find_anchors(dets, times, path_at, 100, [np.array([coach, diver])], apex=.9) == []


def test_find_anchors_needs_upright_body_of_the_expected_size_before_the_top():
    times = {f: f / 15 for f in range(15)}
    dets = {f: np.array([box(200, 300, h=20, w=8), box(200, 300, h=60, w=100)]) for f in times}
    assert tc.find_anchors(dets, times, lambda t: (200, 300), 100, [], apex=.9) == []
    late = {14: np.array([box(200, 300)])}  # after the top: in the air
    assert tc.find_anchors(late, times, lambda t: (200, 300), 100, [], apex=.6) == []


def test_follow_back_keeps_the_expected_size():
    times = {f: f / 15 for f in range(3)}
    images = {f: np.full((400, 400, 3), 128, np.uint8) for f in times}
    dets = {2: np.array([box(200, 200, h=60, w=25)]), 1: np.array([box(200, 200, h=50, w=20)]),
            0: np.array([box(200, 200, h=45, w=18)])}
    assert len(tc.follow_back(dets, images, [1, 0], (2, 0), [], times)) == 3
    assert len(tc.follow_back(dets, images, [1, 0], (2, 0), [], times, height=140)) == 1


def blank(n):
    img = np.zeros((400, 400, 3), np.uint8)
    img[:, :] = (40 * n % 255, 90, 160)
    return img


def test_follow_back_stops_rather_than_switching():
    times = {f: f / 15 for f in range(6)}
    images = {f: np.full((400, 400, 3), 128, np.uint8) for f in times}
    dets = {5: np.array([box(200, 200)])}
    for f in range(3, 5):
        dets[f] = np.array([box(200 - 2 * (5 - f), 200)])
    for f in range(0, 3):  # two lookalikes either side
        dets[f] = np.array([box(184, 200), box(208, 200)])
    track = tc.follow_back(dets, images, [4, 3, 2, 1, 0], (5, 0), [], times)
    assert [f for f, _ in track] == [5, 4, 3]


def test_follow_back_does_not_take_someone_who_stays():
    times = {f: f / 15 for f in range(4)}
    images = {f: np.full((400, 400, 3), 128, np.uint8) for f in times}
    stay = box(205, 200)
    dets = {3: np.array([box(200, 200)]), 2: np.array([stay]), 1: np.array([stay]), 0: np.array([stay])}
    track = tc.follow_back(dets, images, [2, 1, 0], (3, 0), [stay], times)
    assert track == [(3, 0)]


def test_choose_drops_cut_and_crowded_boxes_and_spreads():
    times = {f: f / 15 for f in range(20)}
    dets = {}
    for f in range(20):
        dets[f] = np.array([box(100, 150)])
    dets[3] = np.array([box(100, 150), box(110, 150)])  # someone in front
    dets[4] = np.array([[0, 100, 35, 200, .9]])  # cut by the edge
    track = [(f, 0) for f in range(20)]
    picks = tc.choose(track, dets, times, side=400, count=5, takeoff=2.0)
    frames = [p[0] for p in picks]
    assert 3 not in frames and 4 not in frames
    assert len(picks) == 5 and frames == sorted(frames)
    assert all(times[f] <= 2.0 - .4 for f in frames)
    late = tc.choose([(f, 0) for f in range(15, 20)], dets, times, side=400, count=5, takeoff=.5)
    assert late == []


def test_confidence_bounds():
    assert tc.confidence(None, False, 1.0, [], [], 1.0) == 0.0
    fall = {"n": 40}
    sure = tc.confidence(fall, False, 1.2, [(0, 0)] * 6, [(0, 0)] * 25, 1.0)
    doubt = tc.confidence(fall, True, 1.2, [(0, 0)] * 6, [(0, 0)] * 25, 1.0)
    assert 0 < doubt < sure <= 1


def test_same_person_when_tracks_share_a_box():
    dets = {0: np.array([box(100, 100), box(300, 100)]), 1: np.array([box(102, 100), box(300, 100)])}
    assert tc.same_person([(1, 0), (0, 0)], [(0, 0)], dets)
    assert not tc.same_person([(1, 0), (0, 0)], [(1, 1), (0, 1)], dets)


def test_choose_takes_weaker_views_only_when_needed_and_reports_quality():
    times = {f: f / 15 for f in range(30)}
    crouch = {f: np.array([box(100, 150, h=60, w=55)]) for f in range(30)}  # seated or crouched
    picks = tc.choose([(f, 0) for f in range(30)], crouch, times, side=400, count=5, takeoff=2.0)
    assert len(picks) == 5 and all(0 < q < .6 for *_, q in picks)
    mixed = dict(crouch)
    for f in range(0, 24, 4):
        mixed[f] = np.array([box(100, 150)])  # upright now and then
    picks = tc.choose([(f, 0) for f in range(30)], mixed, times, side=400, count=5, takeoff=2.0)
    assert all(q >= .5 for *_, q in picks) and len(picks) == 5


def test_box_quality_prefers_whole_upright_unhidden_boxes():
    clean = tc.box_quality(box(100, 150), [], 400)
    assert clean > .9
    assert tc.box_quality(box(100, 150, h=60, w=55), [], 400) < .6 * clean
    assert tc.box_quality([0, 100, 35, 200, .9], [], 400) < .6 * clean
    assert tc.box_quality(box(100, 150), [box(110, 150)], 400) == 0
    assert 0 < tc.box_quality(box(100, 150), [box(128, 150)], 400) < clean
    # someone close to the camera whose big box holds the diver counts a quarter
    assert 0 < tc.box_quality(box(100, 150), [[0, 0, 400, 400, .9]], 400) < clean
    assert tc.box_quality(box(100, 150, h=30, w=12), [], 400) == 0


def test_follow_back_bridges_a_short_gap_only_when_nobody_else_is_near():
    times = {f: f / 15 for f in range(30)}
    images = {f: np.full((400, 400, 3), 128, np.uint8) for f in times}
    dets = {f: np.array([box(200, 200)]) for f in times}
    for f in range(20, 26):  # hidden for 0.4 s
        dets[f] = np.zeros((0, 5))
    order = sorted(times, reverse=True)[1:]
    track = tc.follow_back(dets, images, order, (29, 0), [], times)
    assert [f for f, _ in track][-1] == 0
    crowd = {f: (np.array([box(200, 200), box(260, 200)]) if f >= 26 else dets[f]) for f in times}
    crowd[27] = np.array([box(200, 200), box(230, 200)])  # someone close by: no long jumps after this
    track = tc.follow_back(crowd, images, order, (29, 0), [], times)
    assert min(f for f, _ in track) == 26
    for f in range(5, 26):  # hidden for 1.4 s
        dets[f] = np.zeros((0, 5))
    track = tc.follow_back(dets, images, order, (29, 0), [], times)
    assert min(f for f, _ in track) == 26


def test_neighbour_is_someone_of_the_same_size_close_by():
    assert tc.neighbour(box(100, 150), box(130, 150))
    assert not tc.neighbour(box(100, 150), box(200, 150))
    assert not tc.neighbour(box(100, 150), box(120, 150, h=30, w=12))


def test_find_anchors_takes_raised_arms_and_whole_bodies():
    times = {f: f / 15 for f in range(15)}
    arms_up = box(200, 300, h=200, w=40)  # twice the expected height
    head = box(200, 230, h=60, w=30)  # only part of the same body
    dets = {f: np.array([head, arms_up]) for f in times}
    found = tc.find_anchors(dets, times, lambda t: (200.0, 300.0), 100, [], apex=.9)
    assert found and found[0][1] == 1
    near_camera = {f: np.array([box(200, 300), [0, 0, 400, 400, .9]]) for f in times}
    found = tc.find_anchors(near_camera, times, lambda t: (200.0, 300.0), 100, [], apex=.9)
    assert found and found[0][1] == 0


def test_find_anchors_leaves_out_people_close_to_the_camera_and_in_the_water():
    times = {f: f / 15 for f in range(15)}
    coach = box(200, 328, h=300, w=120)  # cut by the bottom of a 480 square, taller than half of it
    dets = {f: np.array([coach]) for f in times}

    def path(t):
        return 200.0, 400.0

    assert tc.find_anchors(dets, times, path, 200, [], apex=.9)
    assert tc.find_anchors(dets, times, path, 200, [], apex=.9, square=480) == []
    assert tc.near_camera(box(200, 300, h=300), 480) is False
    assert tc.below(box(200, 290, h=100), floor=300) is False  # a near board, lower in the picture
    assert tc.below(box(200, 310, h=100), floor=300) is True
    assert tc.below(box(200, 310, h=100), floor=None) is False


def test_lone_anchor_only_when_one_person_is_there():
    times = {f: f / 15 for f in range(15)}
    far = {f: np.array([box(200, 300, h=400, w=120)]) for f in times}
    assert tc.lone_anchor(far, times, lambda t: (230.0, 300.0), [], apex=.9)[0][1] == 0
    two = {f: np.array([box(200, 300, h=400, w=120), box(500, 300, h=400, w=120)]) for f in times}
    assert tc.lone_anchor(two, times, lambda t: (350.0, 300.0), [], apex=.9) == []


def test_prefer_settles_simultaneous_falls_by_the_usual_place():
    near = tc.fit_fall(parabola_blobs(x0=80), target=2.2 * FPS)
    far = tc.fit_fall(parabola_blobs(x0=290, vx=-15), target=2.2 * FPS)
    usual = [tc.fall_place(far) + .01 * k for k in range(6)]
    main, alt, ratio = tc.prefer(near, far, usual)
    assert main is far and alt is None and ratio < 0
    main, alt, ratio = tc.prefer(near, far, None)
    assert main is near and alt is far and ratio is None
    both = usual + [tc.fall_place(near)] * 6
    main, alt, _ = tc.prefer(near, far, both)
    assert main is near and alt is far
    assert tc.prefer(near, None, usual) == (near, None, None)


def test_moving_measures_motion_inside_the_box_near_that_frame():
    blobs = np.array([(10, 50, 50, 10, 10, 100), (10, 200, 200, 10, 10, 100), (30, 50, 50, 10, 10, 100)], float)
    share = tc.moving(blobs, 10, [40, 40, 60, 60])
    assert share == pytest.approx(100 / 5 / 400)
    assert tc.moving(blobs, 20, [40, 40, 60, 60]) == 0
    assert tc.moving(np.empty((0, 6)), 10, [0, 0, 1, 1]) == 0


def test_confidence_drops_for_a_still_anchor():
    fall = {"n": 40}
    args = (fall, False, 1.2, [(0, 0)] * 6, [(0, 0)] * 25, 1.0)
    assert tc.confidence(*args, spring=0.0) < tc.confidence(*args, spring=.3) == tc.confidence(*args)
