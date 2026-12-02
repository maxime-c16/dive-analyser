"""Chronophotography tiles on synthetic clips with real ffmpeg (see chrono_tiles)."""
import shutil
import subprocess

import numpy as np
import pytest
from PIL import Image

from app.services import animated_visuals as av
from app.services import chrono_tiles as ct

pytestmark = pytest.mark.skipif(not shutil.which('ffmpeg'), reason='ffmpeg required')


def run(args, cap, **kwargs):
    return subprocess.run(args, check=True, timeout=cap, **kwargs)


def _clip(path, graph, seconds=4):
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', graph, '-t', str(seconds),
                    '-r', '30', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-y', str(path)], check=True)
    return path


def _dive(tmp_path):
    """Static pool; a body walks slowly on the board (0-1.5 s), falls under gravity, enters at y~520."""
    return _clip(tmp_path / 'dive.mp4',
        "color=c=0x2a6fb0:s=360x640:d=4[bg];color=c=white:s=24x60:d=4[b];"
        "[bg][b]overlay=x='if(lt(t,1.5),60+40*t,120+60*(t-1.5))'"
        ":y='if(lt(t,1.5),200,200-400*(t-1.5)+900*pow(t-1.5,2))':enable='lt(t,2.35)'")  # enters at y~520


def test_full_dive_is_stamped_and_keeps_fading_after_the_last_pose(tmp_path):
    frames = ct.render(_dive(tmp_path), None, run)
    poses = frames[1:-len(ct.TAIL) - 1]
    assert len(poses) >= 10 and all(ms == ct.POSE_MS for _, ms in poses)
    bg = np.asarray(frames[-1][0], np.int16)
    # Approach and flight both stay on the canvas: far more than one body (24x60 px) is stamped.
    final = poses[-1][0]
    stamped = np.abs(np.asarray(final, np.int16) - bg).sum(-1) > 30
    assert stamped.sum() > 4 * 24 * 60  # poses overlap in flight
    # Approach poses (board band, before the fall) are stamped, then fade with the trail.
    board = np.abs(np.asarray(final, np.int16)[205:255] - bg[205:255]).sum(-1)
    assert 20 < board.max() < 400
    # The trail keeps fading after the last pose, down to the empty pool.
    residue = [np.abs(np.asarray(f, np.int16) - bg).mean() for f, _ in frames[-len(ct.TAIL) - 2:]]
    assert all(a > b for a, b in zip(residue, residue[1:]))
    assert residue[-1] == 0 and frames[-1][1] == ct.EMPTY_MS
    assert len({f.size for f, _ in frames}) == 1


def test_tile_bytes_fit_the_cap_and_carry_per_frame_timing(tmp_path):
    data = av.render_tile(_dive(tmp_path), tmp_path)
    assert data and len(data) <= av.MAX_BYTES
    path = tmp_path / 'tile.webp'
    path.write_bytes(data)
    with Image.open(path) as image:
        assert image.n_frames > av.STOP_MOTION_FRAMES
        image.seek(1)
        image.load()
        assert image.info['duration'] == ct.POSE_MS


def test_moving_camera_falls_back_to_slow_stills(tmp_path):
    clip = _clip(tmp_path / 'pan.mp4', "testsrc2=s=720x640:r=30,scroll=h=0.004,crop=360:640:0:0")
    with pytest.raises(ct.Unfit, match='moving camera'):
        ct.render(clip, None, run)
    data, kind = av.tile(clip, tmp_path)
    assert kind == 'stills' and data
    path = tmp_path / 'tile.webp'
    path.write_bytes(data)
    with Image.open(path) as image:
        assert image.n_frames == av.STOP_MOTION_FRAMES
        image.seek(1)
        image.load()
        assert image.info['duration'] == av.FRAME_MS


def test_a_sequence_shot_over_the_byte_cap_falls_back_to_stills(tmp_path, monkeypatch):
    """Busy water can keep a sequence shot above MAX_BYTES even at 240 px: never tile-less."""
    clip = _dive(tmp_path)
    assert av.tile(clip, tmp_path)[1] == 'chrono'
    real_encode = av.encode
    monkeypatch.setattr(av, 'encode', lambda frames, deadline=None:
                        None if len(frames) > av.STOP_MOTION_FRAMES else real_encode(frames, deadline))
    data, kind = av.tile(clip, tmp_path)
    assert kind == 'stills' and data


def test_static_clip_without_a_fall_is_unfit(tmp_path):
    clip = _clip(tmp_path / 'still.mp4', "color=c=0x2a6fb0:s=360x640:d=4[bg];color=c=white:s=24x60:d=4[b];"
                 "[bg][b]overlay=x='40+60*t':y=300")
    with pytest.raises(ct.Unfit, match='no dive'):
        ct.render(clip, None, run)


def test_flight_keeps_its_poses_when_the_approach_is_long():
    track = {t: (t, 0.0, float(t * 30), (0, 0, 1, 1)) for t in range(100, 160)}
    picks = ct.pick_poses(0, 170, track)
    assert len(picks) <= ct.MAX_POSES
    dive = [t for t in picks if t >= 100]
    assert len(dive) == ct.MAX_POSES - ct.MAX_POSES // 4  # the approach yields first
    assert picks == sorted(picks) and picks[0] < 100


def test_tile_size_keeps_aspect_and_bounds():
    assert ct.tile_size(406, 720) == (360, 636)
    w, h = ct.tile_size(1920, 1080)
    assert w <= 360 and h <= 720 and w % 4 == 0 and h % 4 == 0
    assert abs(w / h - 16 / 9) < .05
    w, h = ct.tile_size(720, 1280)
    assert (w, h) == (360, 640)


def test_a_track_leaving_through_the_frame_edge_is_not_a_dive():
    # Falls fast, but its lowest point is on the bottom border: someone leaving the shot.
    per_frame = [[] for _ in range(4)] + [[(180.0, 100.0 + 22 * i, 30, (170, 90 + 22 * i, 190, 110 + 22 * i))]
                                          for i in range(24)]
    with pytest.raises(ct.Unfit, match='no dive'):
        ct.find_dive(per_frame, 360, 600)
    lo, hi, track = ct.find_dive(per_frame[:20], 360, 600)
    assert max(track) == 19 and hi == 19  # entry = lowest point; window ends with the clip


@pytest.mark.parametrize('budget, error', [(1.2, 'BudgetExceeded'), (None, 'TimeoutExpired')])
def test_a_stalled_decode_is_killed_at_the_limit(monkeypatch, budget, error):
    """A decoder that never writes must not block the read past the deadline."""
    import time
    real_popen = subprocess.Popen
    monkeypatch.setattr(ct.subprocess, 'Popen', lambda _args, **kw: real_popen(['sleep', '30'], **kw))
    deadline = None if budget is None else time.monotonic() + budget
    cap = 1 if budget is None else 60
    started = time.monotonic()
    with pytest.raises(Exception) as caught:
        list(ct._stream('unused.mp4', 4, 4, 'null', deadline, cap))
    assert type(caught.value).__name__ == error
    assert time.monotonic() - started < 3
