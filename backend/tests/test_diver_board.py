"""DiverID board: worker cards, the session board, hints and bulk actions."""
from __future__ import annotations

import base64
import io

import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

from app.main import app
from app.models.session_clip_triage import SessionClipCandidate, SessionClipDiverCard
from app.services import diver_cards
from tests.test_member_dive_visibility import workspace  # noqa: F401
from tests.test_session_clip_triage import API_KEY, ORIGIN, OTHER_WORKER_KEY, WORKER_KEY, clip_env  # noqa: F401

WORKER = {"X-API-Key": WORKER_KEY}


def _jpeg(colour=(200, 30, 30), size=(120, 300)) -> str:
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "JPEG")
    return base64.b64encode(out.getvalue()).decode()


def _descriptor(seed: int) -> list[float]:
    """A unit colour signature per `seed`, with a little per-call noise-free offset."""
    values = np.zeros(diver_cards.DESCRIPTOR_SIZE, dtype=np.float32)
    values[seed * 10 : seed * 10 + 10] = 1.0
    values[diver_cards.COLOUR_SIZE :] = [0.2 + 0.01 * seed, 0.7, 0.2]
    return [float(v) for v in values]


def _detect(api, video_id, times):
    api.post(
        f"/api/v1/session-videos/{video_id}/clip-runs",
        headers={"X-API-Key": API_KEY},
        json={
            "detector_name": "Depth crossing", "detector_version": "crossing-v1",
            "candidates": [{"start_s": t - 4, "end_s": t + 2, "meta": {"t_s": t}} for t in times],
        },
    )


def _card(api, cid, start_s, end_s, **body):
    return api.post(
        f"/api/v1/media/clip-cards/{cid}", headers=WORKER,
        json={"agent_id": "mac-media-01", "start_s": start_s, "end_s": end_s, **body},
    )


def test_worker_cards_reach_the_board_and_only_managers_see_them(clip_env):
    diver_cards._claims.clear()
    api = TestClient(app)
    alice = clip_env["as_user"]("alice")
    video_id, session_id = clip_env["video_id"], clip_env["session_id"]
    _detect(api, video_id, [100.0, 160.0])

    assert api.post(
        "/api/v1/media/clip-cards/jobs", headers={"X-API-Key": OTHER_WORKER_KEY}, json={"agent_id": "mac-media-paused"}
    ).status_code in (401, 403)
    jobs = api.post(
        "/api/v1/media/clip-cards/jobs", headers=WORKER, json={"agent_id": "mac-media-01", "limit": 4}
    ).json()["jobs"]
    assert [(j["start_s"], j["end_s"], j["detection_s"]) for j in jobs] == [(96.0, 102.0, 100.0), (156.0, 162.0, 160.0)]
    assert jobs[0]["source_url"].startswith("https://b2.example/") and jobs[0]["source_etag"] == "etag-v1"
    # Handed-out jobs are not handed out again while the agent works on them.
    assert api.post(
        "/api/v1/media/clip-cards/jobs", headers=WORKER, json={"agent_id": "mac-media-01"}
    ).json()["jobs"] == []

    first, second = jobs[0]["candidate_id"], jobs[1]["candidate_id"]
    ok = {"kind": "diver", "jpeg_b64": _jpeg(), "descriptor": _descriptor(1)}
    assert _card(api, first, 95.0, 102.0, **ok).status_code == 409  # stale window
    assert _card(api, first, 96.0, 102.0, kind="diver", jpeg_b64=_jpeg()).status_code == 422  # no descriptor
    assert _card(api, first, 96.0, 102.0, kind="wide", jpeg_b64="AAAA").status_code == 422  # not a JPEG
    assert _card(api, first, 96.0, 102.0, kind="diver", jpeg_b64=_jpeg(), descriptor=[1.0]).status_code == 422
    assert _card(api, first, 96.0, 102.0, kind="wide", jpeg_b64=_jpeg(size=(900, 900))).status_code == 422
    assert clip_env["db"].query(SessionClipDiverCard).count() == 0

    assert _card(api, first, 96.0, 102.0, **ok).status_code == 204
    assert _card(api, second, 156.0, 162.0, kind="none").status_code == 204

    board = alice.get("/api/v1/clip-triage/board", params={"session_id": session_id}).json()
    assert board["unnamed"] == 2 and board["total"] == 2 and board["cards_ready"] == 2
    assert [(i["id"], i["kind"]) for i in board["items"]] == [(first, "diver"), (second, "none")]
    assert board["items"][1]["card_url"] is None
    served = alice.get(board["items"][0]["card_url"])
    assert served.status_code == 200 and served.headers["content-type"] == "image/jpeg"
    assert served.headers["cache-control"] == "private, max-age=300"

    bob = clip_env["as_user"]("bob")
    assert bob.get(board["items"][0]["card_url"]).status_code == 404
    assert bob.get("/api/v1/clip-triage/board", params={"session_id": session_id}).status_code == 404
    assert bob.post(
        "/api/v1/clip-triage/board/apply", headers=ORIGIN,
        json={"ids": [first], "action": "assign", "diver_id": clip_env["bob_diver_id"]},
    ).json() == {"done": [], "failed": [{"id": first, "status": 404}]}

    # A re-rendered card replaces the file; a card whose candidate is gone is swept.
    assert _card(api, first, 96.0, 102.0, kind="wide", jpeg_b64=_jpeg((10, 10, 200))).status_code == 204
    folder = diver_cards.card_path(first, 96000, 102000).parent
    assert len(list(folder.glob(f"{first}-*.jpg"))) == 1
    db = clip_env["db"]
    db.query(SessionClipCandidate).filter_by(id=first).delete()
    db.commit()
    assert diver_cards.cleanup_cards(db) == 1
    assert not list(folder.glob(f"{first}-*.jpg"))


def test_board_hints_from_named_cards_and_bulk_name_skip_reset(clip_env):
    diver_cards._claims.clear()
    api = TestClient(app)
    alice = clip_env["as_user"]("alice")
    video_id, session_id = clip_env["video_id"], clip_env["session_id"]
    alice_diver, bob_diver = clip_env["alice_diver_id"], clip_env["bob_diver_id"]
    times = [100.0 + 60 * i for i in range(10)]
    _detect(api, video_id, times)
    ids = [c.id for c in clip_env["db"].query(SessionClipCandidate).order_by(SessionClipCandidate.start_s)]
    # Clips 0-3 and 8 look like one diver, 4-7 like another, 9 has no usable card.
    looks = [1, 1, 1, 1, 2, 2, 2, 2, 1, None]
    for cid, t, look in zip(ids, times, looks):
        body = {"kind": "wide", "jpeg_b64": _jpeg()} if look is None else {
            "kind": "diver", "jpeg_b64": _jpeg(), "descriptor": _descriptor(look)}
        assert _card(api, cid, t - 4, t + 2, **body).status_code == 204

    def board():
        return alice.get("/api/v1/clip-triage/board", params={"session_id": session_id}).json()

    assert all(item["hint_diver_id"] is None for item in board()["items"])  # nobody named yet

    def apply(**body):
        return alice.post("/api/v1/clip-triage/board/apply", headers=ORIGIN, json=body)

    assert apply(ids=ids[:3], action="assign").status_code == 422  # no diver
    named = apply(ids=ids[:3] + [999999], action="assign", diver_id=alice_diver).json()
    assert named == {"done": ids[:3], "failed": [{"id": 999999, "status": 404}]}
    assert apply(ids=ids[4:7], action="assign", diver_id=bob_diver).json()["done"] == ids[4:7]

    # Named clips stay on the board, in recording order, carrying their name.
    now = board()
    assert [item["id"] for item in now["items"]] == ids and now["unnamed"] == 4 and now["total"] == 10
    assert [item["diver_ids"] for item in now["items"]] == [[alice_diver]] * 3 + [[]] + [[bob_diver]] * 3 + [[]] * 3
    assert [item["hint_diver_id"] for item in now["items"]] == (
        [None] * 3 + [alice_diver] + [None] * 3 + [bob_diver, alice_diver, None]
    )
    assert {d["id"] for d in now["divers"]} == {alice_diver, bob_diver}
    rows = {c.id: c for c in clip_env["db"].query(SessionClipCandidate)}
    clip_env["db"].refresh(rows[ids[0]])
    assert (rows[ids[0]].triage_status, rows[ids[0]].diver_id, rows[ids[0]].extraction_status) == ("kept", alice_diver, "queued")

    # Renaming a named clip is one more assignment.
    assert apply(ids=[ids[0]], action="assign", diver_id=bob_diver).json()["done"] == [ids[0]]
    assert board()["items"][0]["diver_ids"] == [bob_diver]

    # A clip set aside in the classic queue is still an unnamed card here.
    assert apply(ids=[ids[9], ids[8]], action="skip").json()["done"] == [ids[9], ids[8]]
    assert board()["unnamed"] == 4 and board()["complete"] is True
    assert [item["skipped"] for item in board()["items"]] == [False] * 8 + [True, True]
    # Setting aside a named clip takes the name off first; a new name brings it back.
    assert apply(ids=[ids[1]], action="skip").json()["done"] == [ids[1]]
    assert (board()["items"][1]["diver_ids"], board()["items"][1]["skipped"]) == ([], True)
    assert apply(ids=[ids[1]], action="assign", diver_id=alice_diver).json()["done"] == [ids[1]]
    # Synchro: two divers, one dive. Several dives in one clip: one name each.
    assert apply(ids=[ids[7]], action="assign", diver_id=alice_diver, sync_partner_id=bob_diver).json()["done"] == [ids[7]]
    pair = board()["items"][7]
    assert (pair["diver_ids"], pair["synchro"]) == ([alice_diver, bob_diver], True)
    assert apply(ids=[ids[7]], action="reset").json()["done"] == [ids[7]]
    assert apply(ids=[ids[7]], action="assign", diver_id=alice_diver, additional_diver_ids=[bob_diver]).json()["done"] == [ids[7]]
    both = board()["items"][7]
    assert (both["diver_ids"], both["synchro"]) == ([alice_diver, bob_diver], False)
    assert clip_env["db"].query(SessionClipCandidate).filter_by(assignment_parent_id=ids[7]).count() == 1
    assert board()["unnamed"] == 3 and len(board()["items"]) == 10
    listed = alice.get("/api/v1/clip-triage/board/sessions").json()["items"]
    assert [(s["session_id"], s["pending"], s["skipped"]) for s in listed] == [(session_id, 1, 2)]
    assert clip_env["as_user"]("bob").get("/api/v1/clip-triage/board/sessions").json() == {"items": []}
    clip_env["as_user"]("alice")
    # Taking a name off returns the clip to unnamed.
    assert apply(ids=[ids[0]], action="reset").json()["done"] == [ids[0]]
    assert board()["items"][0]["diver_ids"] == [] and board()["unnamed"] == 4
    # A false detection leaves the board, and putting it back returns it.
    assert apply(ids=[ids[3]], action="reject").json()["done"] == [ids[3]]
    clip_env["db"].expire_all()
    rejected = clip_env["db"].get(SessionClipCandidate, ids[3])
    assert (rejected.triage_status, rejected.reject_reason) == ("rejected", "false_positive")
    assert ids[3] not in [item["id"] for item in board()["items"]]
    assert apply(ids=[ids[3]], action="reset").json()["done"] == [ids[3]]
    assert [item["id"] for item in board()["items"]] == ids
    assert alice.post(
        "/api/v1/clip-triage/board/apply", headers={"Origin": "https://elsewhere.example"},
        json={"ids": ids[:1], "action": "skip"},
    ).status_code == 403


def test_hints_need_three_agreeing_named_cards():
    def clip(cid, divers, look, target=False):
        values = np.zeros(diver_cards.DESCRIPTOR_SIZE, dtype=np.float32)
        if look is not None:
            values[look * 10 : look * 10 + 10] = 1.0
        return {"id": cid, "divers": divers, "target": target, "descriptor": None if look is None else values}

    named = [clip(1, [7], 1), clip(2, [7], 1), clip(3, [8], 2)]
    assert diver_cards.hints(named + [clip(10, [], 1, target=True)]) == {}  # only two cards of diver 7
    named.append(clip(4, [7], 1))
    assert diver_cards.hints(named + [clip(10, [], 1, target=True), clip(11, [], None, target=True)]) == {10: 7}
    # A synchro clip (two names) is never a reference.
    assert diver_cards.hints([clip(1, [7, 8], 1), clip(2, [7, 8], 1), clip(3, [7, 8], 1), clip(10, [], 1, target=True)]) == {}
