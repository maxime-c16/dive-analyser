"""Camera recognition: setup footage and re-aimed tripods in a known pool."""
import cv2
import numpy as np
import pytest

from src.dive_detector import camera_match as cm

LANES = [[60, 260, 200, 220], [90, 230, 150, 170]]


def pool_view(seed=7):
    # Permanent structure above the water: random blocks give stable SIFT points.
    rng = np.random.default_rng(seed)
    image = np.full((cm.SIZE, cm.SIZE), 90, np.uint8)
    for _ in range(260):
        x, y = rng.integers(0, cm.SIZE - 12, 2)
        w, h = rng.integers(4, 18, 2)
        cv2.rectangle(image, (int(x), int(y)), (int(x + w), int(y + h)), int(rng.integers(0, 255)), -1)
    return cv2.GaussianBlur(image, (3, 3), 0)


def shifted(image, dx, dy=0):
    matrix = np.float32([[1, 0, dx], [0, 1, dy]])
    return cv2.warpAffine(image, matrix, (cm.SIZE, cm.SIZE), borderMode=cv2.BORDER_REFLECT)


def setup_frame(seed):
    # A face or a bag filling the view while the phone is being placed.
    return np.random.default_rng(seed).integers(0, 255, (cm.SIZE, cm.SIZE), dtype=np.uint8)


@pytest.fixture
def preset():
    reference = pool_view()
    return {"pool": cm.describe(reference)}, {"pool": LANES}, reference


def test_opening_setup_footage_fails_the_quick_match(preset):
    references, geometry, _ = preset
    with pytest.raises(cm.UnknownCamera):
        cm.choose_camera([cm.describe(setup_frame(seed)) for seed in range(3)], references, geometry)


def test_survey_recognizes_the_view_after_the_setup(preset):
    references, geometry, reference = preset
    frames = [setup_frame(seed) for seed in range(3)] + [reference] * 6
    key, transform = cm.survey_camera([cm.describe(f) for f in frames], references, geometry)
    assert key == "pool"
    assert transform is None


def test_survey_accepts_a_re_aimed_camera_and_aligns_the_lines(preset):
    references, geometry, reference = preset
    # Beyond the preset shift but within the re-aimed allowance; the lines stay in view.
    frames = [shifted(reference, -70) for _ in range(6)]
    with pytest.raises(cm.UnknownCamera):
        cm.choose_camera([cm.describe(f) for f in frames], references, geometry)
    key, transform = cm.survey_camera([cm.describe(f) for f in frames], references, geometry)
    assert key == "pool"
    # The scene-to-reference transform undoes the 70 px move.
    moved = cm.project([[100.0, 160.0]], transform)[0]
    assert np.allclose(moved, [170.0, 160.0], atol=2)


def test_survey_rejects_unrelated_footage(preset):
    references, geometry, _ = preset
    scenes = [cm.describe(pool_view(seed)) for seed in range(20, 26)]
    with pytest.raises(cm.UnknownCamera):
        cm.survey_camera(scenes, references, geometry)


def test_line_spread_ignores_corner_jitter():
    # Two frames agree at the lines and disagree at the far image corners.
    base = np.eye(3)
    tilted = np.array([[1, 0, 0], [0, 1, 0], [0, 4e-5, 1]])
    lanes = [[100, 200, 100, 110]]
    assert cm.line_spread([base, tilted], lanes).max() < cm.LINE_TOLERANCE
    assert cm.corner_spread([base, tilted], lanes).max() > cm.line_spread([base, tilted], lanes).max()


def test_survey_times_cover_the_recording():
    times = cm.survey_times(0, 3600)
    assert len(times) == cm.SURVEY_FRAMES
    assert times[0] > 30 and times[-1] < 3600 - 30
    assert len(cm.survey_times(0, 300)) == 8


def test_one_decoded_frame_cannot_set_the_view(preset):
    references, geometry, image = preset
    with pytest.raises(cm.UnknownCamera):
        cm.survey_camera([cm.describe(image)], references, geometry)


def test_camera_spans_recalibrates_reaim_and_ignores_single_occluder(preset, monkeypatch):
    references, geometry, image = preset
    occlusion = cm.survey_times(0, 180)[2]
    reaimed = shifted(image, -35)

    def frame_at(ffmpeg, video, time):
        if abs(time - occlusion) < 3:
            return setup_frame(99)
        return image if time < 90 else reaimed

    monkeypatch.setattr(cm, "frame_at", frame_at)
    monkeypatch.setattr(cm, "load_references", lambda _: references)
    first, second = cm.camera_spans("ffmpeg", "video", 0, 180, geometry, "assets")
    assert first[0] == 0
    assert first[1] == second[0] == pytest.approx(90, abs=1)
    assert first[2] == ("pool", None)
    assert second[1] == 180
    assert second[2][0] == "pool"
    np.testing.assert_allclose(cm.project([[100, 160]], second[2][1]), [[135, 160]], atol=2)


@pytest.mark.parametrize("obstruction", [0, 20])
def test_long_recording_localizes_reaim_even_when_transition_is_hidden(preset, monkeypatch, obstruction):
    references, geometry, image = preset
    duration = 4 * 3600
    checkpoints = cm.survey_times(0, duration)
    midpoint = (checkpoints[10] + checkpoints[11]) / 2
    change = midpoint if obstruction else midpoint + 13.7
    reaimed = shifted(image, -35)

    def frame_at(ffmpeg, video, time):
        if abs(time - change) < obstruction:
            return setup_frame(99)
        return image if time < change else reaimed

    monkeypatch.setattr(cm, "frame_at", frame_at)
    monkeypatch.setattr(cm, "load_references", lambda _: references)
    spans = cm.camera_spans("ffmpeg", "video", 0, duration, geometry, "assets")
    if obstruction:
        assert len(spans) == 3
        assert spans[1][2] is None
        assert spans[1][0] == pytest.approx(change - obstruction, abs=1)
        assert spans[1][1] == pytest.approx(change + obstruction, abs=1)
    else:
        assert len(spans) == 2
        assert spans[0][1] == spans[1][0] == pytest.approx(change, abs=1)


def test_local_match_only_calibrates_visible_part_of_video(preset, monkeypatch):
    references, geometry, image = preset

    def frame_at(ffmpeg, video, time):
        return image if 72 <= time <= 146 else setup_frame(99)

    # Only two of these checkpoints see the pool. The opening and whole-video
    # surveys cannot select a camera, while nearby frames confirm the local view.
    monkeypatch.setattr(cm, "frame_at", frame_at)
    monkeypatch.setattr(cm, "load_references", lambda _: references)
    monkeypatch.setattr(cm, "survey_times", lambda *_: [20, 80, 140, 200])
    setup, pool, departure = cm.camera_spans("ffmpeg", "video", 0, 240, geometry, "assets")

    assert setup[0] == 0 and setup[2] is None
    assert setup[1] == pool[0] and 72 <= pool[0] <= 73
    assert pool[2] == ("pool", None)
    assert pool[1] == departure[0] and 145 <= pool[1] <= 146
    assert departure[1] == 240 and departure[2] is None


def test_survey_fallback_does_not_calibrate_opening_setup(preset, monkeypatch):
    references, geometry, image = preset
    duration = 3600
    setup_end = 63

    def frame_at(ffmpeg, video, time):
        return setup_frame(99) if time < setup_end else image

    monkeypatch.setattr(cm, "frame_at", frame_at)
    monkeypatch.setattr(cm, "load_references", lambda _: references)
    setup, pool = cm.camera_spans("ffmpeg", "video", 0, duration, geometry, "assets")

    assert setup[0] == 0 and setup[2] is None
    assert setup[1] == pool[0] and setup_end <= pool[0] <= setup_end + 1
    assert pool[1] == duration and pool[2] == ("pool", None)


def test_float_matcher_preserves_byte_alignment(preset, monkeypatch):
    references, geometry, image = preset
    scene = cm.describe(shifted(image, -31, 4))
    actual = cm.align(scene, references["pool"], geometry["pool"])
    original = cv2.BFMatcher

    class ByteMatcher:
        def __init__(self, norm):
            self.matcher = original(norm)

        def knnMatch(self, query, train, k):
            return self.matcher.knnMatch(query.astype(np.uint8), train.astype(np.uint8), k=k)

    monkeypatch.setattr(cv2, "BFMatcher", ByteMatcher)
    expected = cm.align(scene, references["pool"], geometry["pool"])
    assert actual is not None and expected is not None
    assert actual[0] == expected[0]
    np.testing.assert_array_equal(actual[1], expected[1])


def test_h264_through_1080p_uses_cpu_before_videotoolbox_only_in_fast_mode():
    from src.dive_detector.__main__ import decoder_profiles

    small = dict(codec_name="h264", pix_fmt="yuv420p", width=480, height=480)
    standard = decoder_profiles(small, mac=True, use_fast=False)
    assert standard[0][0] == ["-hwaccel", "videotoolbox"]
    fast = [(["-threads", "4"], standard[0][1]), *standard]
    assert decoder_profiles(small, mac=True) == fast
    assert decoder_profiles({**small, "width": 1080, "height": 1920}, mac=True) == fast
    assert decoder_profiles({**small, "pix_fmt": "yuv420p10le"}, mac=True) == fast
    assert decoder_profiles(small, mac=False) == [standard[-1]]
    for change in (dict(width=3840), dict(height=2160), dict(codec_name="hevc"), dict(pix_fmt="yuv444p")):
        assert decoder_profiles({**small, **change}, mac=True) == standard


def test_landscape_main10_drops_frames_before_transfer_only_without_display_transform():
    from src.dive_detector.__main__ import decoder_profiles

    stream = dict(codec_name="hevc", pix_fmt="yuv420p10le")
    standard = decoder_profiles(stream, mac=True, use_fast=False)
    fast = decoder_profiles(stream, mac=True)
    assert fast[1:] == standard
    assert fast[0][1] == "fps=15,hwdownload,format=p010le,scale=320:320"
    for transform in ({"rotation": 0}, {"displaymatrix": "mirrored"}, {"rotation": -90}):
        assert decoder_profiles({**stream, "side_data_list": [transform]}, mac=True) == standard
