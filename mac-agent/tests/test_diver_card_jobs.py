"""Tests for the diver card: who is the diver, and the Mac worker around it."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

np = pytest.importorskip("numpy")
cv2 = pytest.importorskip("cv2")

from src import diver_card, diver_card_jobs  # noqa: E402
from src.sync_client import SyncHTTPError  # noqa: E402

WIDTH, HEIGHT = 540, 960
COACH = [40, 500, 110, 700, 0.9]  # stands on the deck for the whole clip


def _diver(frame, hit=24):
    """Upright at the board tip, then falling from the detection frame."""
    if frame < hit:
        return [300, 200, 350, 340, 0.8]
    drop = (frame - hit) * 45
    return [295, 200 + drop, 355, 320 + drop, 0.7]


def _scene(frames=46, hit=24):
    return [[COACH, _diver(f, hit)] if _diver(f, hit)[3] < HEIGHT else [COACH] for f in range(frames)]


def test_the_falling_person_is_the_diver_not_the_bystander():
    picks = diver_card.find_diver(_scene(), 24, HEIGHT)
    assert picks and all(box[0] == 300 and frame < 24 for frame, box in picks)
    # The detector may fire at take-off or at the entry: both still find the fall.
    assert diver_card.find_diver(_scene(), 30, HEIGHT)
    # Nobody falls: no diver, whoever stands there.
    assert diver_card.find_diver([[COACH, _diver(0)] for _ in range(46)], 24, HEIGHT) == []


def test_card_is_the_take_off_crop_with_a_descriptor_or_a_wide_frame():
    frames = []
    for boxes in _scene():
        frame = np.full((HEIGHT, WIDTH, 3), 90, np.uint8)
        for x1, y1, x2, y2, _ in boxes:
            frame[int(y1):int(y2), int(x1):int(x2)] = (30, 30, 220) if x1 > 200 else (200, 60, 30)
        frames.append(frame)
    card = diver_card.build_card(frames, _scene(), 24)
    assert card["kind"] == "diver" and len(card["descriptor"]) == diver_card.DESCRIPTOR_SIZE
    image = cv2.imdecode(np.frombuffer(card["jpeg"], np.uint8), cv2.IMREAD_COLOR)
    assert image.shape[0] <= diver_card.CARD_HEIGHT and image.shape[0] > image.shape[1]
    blue, _, red = image[image.shape[0] // 2, image.shape[1] // 2]
    assert red > 150 > blue  # the diver's colour, not the coach's

    far = [[[x1, y1, x2, y1 + (y2 - y1) * 0.5, c] for x1, y1, x2, y2, c in boxes] for boxes in _scene()]
    assert diver_card.find_diver(far, 24, HEIGHT) and diver_card.build_card(frames, far, 24)["kind"] == "wide"

    wide = diver_card.build_card(frames, [[COACH] for _ in frames], 24)
    assert wide["kind"] == "wide" and wide["descriptor"] is None
    assert cv2.imdecode(np.frombuffer(wide["jpeg"], np.uint8), cv2.IMREAD_COLOR).shape[:2] == diver_card.WIDE_SIZE[::-1]


def test_window_and_decode_command(tmp_path):
    assert diver_card_jobs.window(100.0) == (97.6, pytest.approx(4.6), 24)
    assert diver_card_jobs.window(1.0) == (0.0, pytest.approx(3.2), 10)
    cmd = diver_card_jobs.build_frames_command(
        ffmpeg_path="ffmpeg", source_url="https://b2.example/s.mov?X-Amz-Signature=secret",
        start_s=97.6, duration_s=4.6, out_dir=tmp_path, source_etag="etag-1",
    )
    assert cmd[cmd.index("-ss") + 1] == "97.600" and cmd[cmd.index("-t") + 1] == "4.600"
    assert cmd.index("-ss") < cmd.index("-i")  # input seek: only the slice is read from B2
    assert cmd[cmd.index("-headers") + 1] == 'If-Match: "etag-1"\r\n'
    assert cmd[cmd.index("-vf") + 1].startswith("fps=10,")
    assert "-hwaccel" not in diver_card_jobs.build_frames_command(
        ffmpeg_path="ffmpeg", source_url="x", start_s=0, duration_s=2, out_dir=tmp_path, hwaccel=False
    )


def _config(tmp_path):
    return SimpleNamespace(media=SimpleNamespace(temp_dir=str(tmp_path / "tmp"), ffmpeg_path="ffmpeg"))


JOB = {
    "candidate_id": 7, "start_s": 96.0, "end_s": 102.0, "detection_s": 100.0,
    "source_url": "https://b2.example/s.mov?X-Amz-Signature=secret", "source_etag": "etag-1",
}


@pytest.mark.asyncio
async def test_worker_publishes_one_card_and_cleans_up(tmp_path, monkeypatch):
    model = tmp_path / "person.onnx"
    client = SimpleNamespace(next_clip_card_jobs=AsyncMock(return_value=[JOB]), upload_clip_card=AsyncMock())
    monkeypatch.setattr(diver_card_jobs, "model_path", lambda: model)

    # No model on this Mac: the worker does not even ask for jobs.
    assert await diver_card_jobs.process_diver_card_once(_config(tmp_path), client, "mac-1") == 0
    client.next_clip_card_jobs.assert_not_called()

    model.write_bytes(b"onnx")
    monkeypatch.setattr(diver_card_jobs, "_detector", lambda path, modified: "detector")
    monkeypatch.setattr(diver_card_jobs, "decode_frames", AsyncMock(return_value=(["f"], 24)))
    seen = {}

    def make_card(paths, hit, detect):
        seen.update(paths=paths, hit=hit, detect=detect)
        return {"kind": "diver", "jpeg": b"\xff\xd8jpeg", "descriptor": [0.5]}

    monkeypatch.setattr(diver_card_jobs, "make_card", make_card)
    assert await diver_card_jobs.process_diver_card_once(_config(tmp_path), client, "mac-1") == 1
    assert seen == {"paths": ["f"], "hit": 24, "detect": "detector"}
    client.upload_clip_card.assert_awaited_once_with(
        candidate_id=7, agent_id="mac-1", start_s=96.0, end_s=102.0, kind="diver",
        jpeg_b64="/9hqcGVn", descriptor=[0.5],
    )
    assert not (tmp_path / "tmp" / "diver-card-7").exists()


@pytest.mark.asyncio
async def test_undecodable_window_is_published_as_none_and_stale_upload_is_dropped(tmp_path, monkeypatch):
    model = tmp_path / "person.onnx"
    model.write_bytes(b"onnx")
    client = SimpleNamespace(next_clip_card_jobs=AsyncMock(return_value=[JOB]), upload_clip_card=AsyncMock())
    monkeypatch.setattr(diver_card_jobs, "model_path", lambda: model)
    monkeypatch.setattr(diver_card_jobs, "_detector", lambda path, modified: None)
    monkeypatch.setattr(diver_card_jobs, "decode_frames", AsyncMock(side_effect=RuntimeError("moov atom not found")))

    assert await diver_card_jobs.process_diver_card_once(_config(tmp_path), client, "mac-1") == 1
    assert client.upload_clip_card.await_args.kwargs["kind"] == "none"
    assert client.upload_clip_card.await_args.kwargs["jpeg_b64"] is None

    client.upload_clip_card = AsyncMock(side_effect=SyncHTTPError("stale", status_code=409))
    assert await diver_card_jobs.process_diver_card_once(_config(tmp_path), client, "mac-1") == 0
