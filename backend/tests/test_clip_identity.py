"""Diver appearance vectors: worker jobs, storage and the review page's view."""
from __future__ import annotations

import base64

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.session_clip_triage import SessionClipCandidate, SessionClipIdentity
from app.services import clip_identity
from tests.test_member_dive_visibility import workspace
from tests.test_session_clip_triage import ORIGIN, OTHER_WORKER_KEY, WORKER_KEY, clip_env

JOBS = "/api/v1/media/clip-identity/jobs"
POLL = {"agent_id": "mac-media-01", "limit": 1, "model": clip_identity.MODEL, "assets": "ab12"}
WORKER = {"X-API-Key": WORKER_KEY}


@pytest.fixture(autouse=True)
def _fresh_identity_state(monkeypatch):
    monkeypatch.setattr(clip_identity, "FIT_IN_BACKGROUND", False)
    monkeypatch.setattr(clip_identity, "_metric", (0.0, None, 0))
    clip_identity._poll_marker().unlink(missing_ok=True)
    # Tests use short vectors.
    monkeypatch.setattr(clip_identity, "DIMENSIONS", 3)


def _clips(env, count):
    rows = [
        SessionClipCandidate(session_video_id=env["video_id"], start_s=20.0 * i, end_s=20.0 * i + 6,
                             detector_meta={"t_s": 20.0 * i + 4})
        for i in range(1, count + 1)
    ]
    env["db"].add_all(rows)
    env["db"].commit()
    return [row.id for row in rows]


def _encode(vector):
    return base64.b64encode(np.asarray(vector, dtype="<f4").tobytes()).decode()


def _result(job, vector, **extra):
    return {
        "agent_id": "mac-media-01", "lease": job["lease"], "model": clip_identity.MODEL,
        "source_etag": job["source_etag"], "detection_s": job["detection_s"],
        "crops": 8 if vector is not None else 0, "doubt": False, "ambiguous": False, "subject_conf": 0.9,
        "vector": _encode(vector) if vector is not None else None, **extra,
    }


def _write(client, row, body):
    """A triage write as the page sends it: automatic assignments and take-backs have their own route."""
    if "auto_assigned" not in body:
        return client.patch(f"/api/v1/clip-triage/candidates/{row}", headers=ORIGIN, json=body)
    return client.post(f"/api/v1/clip-triage/candidates/{row}/automatic", headers=ORIGIN, json={
        "op": body.get("auto_op", "page-op-1"), **({"diver_id": body["diver_id"]} if body["auto_assigned"] else {}),
    })


def test_worker_leases_each_clip_once_and_stale_results_are_refused(clip_env):
    db = clip_env["db"]
    first, second = _clips(clip_env, 2)
    blind = SessionClipCandidate(session_video_id=clip_env["video_id"], start_s=500, end_s=506)
    db.add(blind)
    db.commit()
    blind = blind.id
    worker = TestClient(app)
    assert worker.post(JOBS, headers={"X-API-Key": OTHER_WORKER_KEY}, json=POLL).status_code == 403
    assert worker.post(JOBS, headers=WORKER, json={**POLL, "model": "other"}).json() == {"jobs": []}

    job = worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"][0]
    assert job["candidate_id"] == first
    assert job["detection_s"] == 24.0
    assert job["source_etag"] == "etag-v1"
    assert job["video_id"] == clip_env["video_id"]
    assert job["source_url"].startswith("https://b2.example/")
    other = worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"][0]
    assert other["candidate_id"] == second
    # Both leased, and a clip without a detection time is settled without work.
    assert worker.post(JOBS, headers=WORKER, json=POLL).json() == {"jobs": []}
    assert db.get(SessionClipIdentity, blind).done is True

    url = f"/api/v1/media/clip-identity/{first}"
    assert worker.post(url, headers=WORKER, json=_result({**job, "lease": "x" * 32}, [1, 0, 0])).status_code == 409
    assert worker.post(url, headers=WORKER, json=_result({**job, "detection_s": 30.0}, [1, 0, 0])).status_code == 409
    assert worker.post(url, headers=WORKER, json=_result(job, [0, 0, 0])).status_code == 422
    assert worker.post(url, headers=WORKER, json=_result(job, [3, 4, 0])).status_code == 204
    db.expire_all()
    stored = db.get(SessionClipIdentity, first)
    assert stored.done and stored.crops == 8
    assert np.allclose(np.frombuffer(stored.vector, dtype="<f4"), [.6, .8, 0])
    assert worker.post(url, headers=WORKER, json=_result(job, [1, 0, 0])).status_code == 409

    # No crops is an answer too: the clip is not leased again.
    empty = worker.post(f"/api/v1/media/clip-identity/{second}", headers=WORKER, json=_result(other, None))
    assert empty.status_code == 204
    assert worker.post(JOBS, headers=WORKER, json=POLL).json() == {"jobs": []}


def test_a_lost_lease_is_retried_a_bounded_number_of_times(clip_env):
    db = clip_env["db"]
    (clip,) = _clips(clip_env, 1)
    worker = TestClient(app)
    for _ in range(clip_identity.MAX_ATTEMPTS):
        assert len(worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"]) == 1
        row = db.get(SessionClipIdentity, clip)
        row.claimed_until = row.claimed_until - clip_identity.LEASE * 2
        db.commit()
    assert worker.post(JOBS, headers=WORKER, json=POLL).json() == {"jobs": []}


def test_review_page_reads_likeness_states_and_the_automatic_mark(clip_env):
    rows = _clips(clip_env, 6)
    worker = TestClient(app)
    looks = [[1, 0, .1], [1, .1, 0], [1, 0, 0], [0, 1, .1], [.1, 1, 0], [0, 1, 0]]
    for _ in rows:
        job = worker.post(JOBS, headers=WORKER, json={**POLL, "limit": 1}).json()["jobs"][0]
        index = rows.index(job["candidate_id"])
        sent = worker.post(f'/api/v1/media/clip-identity/{job["candidate_id"]}', headers=WORKER,
                           json=_result(job, looks[index], doubt=index == 5))
        assert sent.status_code == 204

    alice = clip_env["as_user"]("alice")
    key = alice.get(f"/api/v1/clip-triage/candidates/{rows[0]}").json()["rotation_key"]

    def patch(row, body):
        return _write(alice, row, body)

    named = patch(rows[0], {"triage_status": "kept", "diver_id": clip_env["alice_diver_id"], "confirm_publish": False})
    assert named.status_code == 200 and named.json()["auto_assigned"] is False
    auto = patch(rows[1], {"triage_status": "kept", "diver_id": clip_env["alice_diver_id"],
                           "confirm_publish": False, "auto_assigned": True})
    assert auto.status_code == 200 and auto.json()["auto_assigned"] is True
    assert patch(rows[2], {"skip": True}).status_code == 200
    assert patch(rows[3], {"triage_status": "rejected"}).status_code == 200

    seen = alice.get("/api/v1/clip-triage/identity", params={"key": key}).json()
    assert seen["rule"] == clip_identity.RULE
    by_id = {clip["id"]: clip for clip in seen["clips"]}
    assert rows[3] not in by_id
    assert [by_id[row]["state"] for row in (rows[0], rows[1], rows[2], rows[4])] == ["named", "named", "other", "pending"]
    assert by_id[rows[0]]["diver_id"] == clip_env["alice_diver_id"]
    assert (by_id[rows[0]]["auto"], by_id[rows[1]]["auto"]) == (False, True)
    assert by_id[rows[5]]["doubt"] is True
    count = len(seen["clips"])
    likeness = np.frombuffer(base64.b64decode(seen["similarity"]), dtype=np.int8).reshape(count, count)
    order = [clip["id"] for clip in seen["clips"]]
    one, two, far = (order.index(rows[i]) for i in (0, 1, 4))
    assert likeness[one, one] == 127
    assert likeness[one, two] > 100 > 0 > likeness[one, far]

    # A reviewer's own answer replaces the automatic mark.
    confirmed = patch(rows[1], {"diver_id": clip_env["alice_diver_id"]})
    assert confirmed.json()["auto_assigned"] is False
    assert alice.get("/api/v1/clip-triage/identity", params={"key": "s999999"}).json()["clips"] == []
    assert clip_env["as_user"]("bob").get("/api/v1/clip-triage/identity", params={"key": key}).json()["clips"] == []
    assert alice.get("/api/v1/clip-triage/identity", params={"key": "x1"}).status_code == 422


def test_likeness_improves_with_reviewer_answers_from_other_sessions():
    rng = np.random.default_rng(0)
    # Two divers per session differ on the first axis; the second axis is loud and says nothing.
    def session(count=40):
        divers = [1 + i % 2 for i in range(count)]
        vectors = rng.normal(0, .05, (count, 8)).astype(np.float32)
        vectors[:, 0] += [1 if diver == 1 else -1 for diver in divers]
        vectors[:, 1] += rng.normal(0, 3, count)
        return vectors, divers

    assert clip_identity.fit_metric([session(20) for _ in range(3)]) is None  # too few answers
    metric = clip_identity.fit_metric([session() for _ in range(5)])
    vectors, divers = session()

    def separation(points):
        points = clip_identity._centred(points)
        cosine = points @ points.T
        same = np.equal.outer(divers, divers)
        return cosine[same].mean() - cosine[~same].mean()

    assert separation(vectors @ metric) > separation(vectors) + .5


def test_review_page_uses_the_learned_likeness_once_it_exists(clip_env, monkeypatch):
    rows = _clips(clip_env, 4)
    worker = TestClient(app)
    for index in range(4):
        job = worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"][0]
        look = [1, 0, 0] if rows.index(job["candidate_id"]) < 2 else [0, 1, 0]
        assert worker.post(f'/api/v1/media/clip-identity/{job["candidate_id"]}', headers=WORKER,
                           json=_result(job, look)).status_code == 204
    alice = clip_env["as_user"]("alice")
    key = alice.get(f"/api/v1/clip-triage/candidates/{rows[0]}").json()["rotation_key"]
    plain = alice.get("/api/v1/clip-triage/identity", params={"key": key}).json()
    assert (plain["learned_from"], plain["rule"]) == (0, clip_identity.RULE)

    monkeypatch.setattr(clip_identity, "_learned_metric", lambda db: (np.eye(3, dtype=np.float32), 200))
    learned = alice.get("/api/v1/clip-triage/identity", params={"key": key}).json()
    assert (learned["learned_from"], learned["rule"]) == (200, clip_identity.LEARNED_RULE)


def test_what_reviewers_make_of_automatic_assignments_is_counted(clip_env):
    rows = _clips(clip_env, 5)
    worker = TestClient(app)
    for _ in rows:
        job = worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"][0]
        assert worker.post(f'/api/v1/media/clip-identity/{job["candidate_id"]}', headers=WORKER,
                           json=_result(job, [1, 0, 0])).status_code == 204
    alice = clip_env["as_user"]("alice")
    mine, other = clip_env["alice_diver_id"], clip_env["bob_diver_id"]

    def patch(row, body):
        done = _write(alice, row, body)
        assert done.status_code == 200, done.text

    db = clip_env["db"]
    stored = {row.candidate_id: row.updated_at for row in db.query(SessionClipIdentity)}
    for row in rows:
        patch(row, {"triage_status": "kept", "diver_id": mine, "confirm_publish": False, "auto_assigned": True})
    stats = "/api/v1/clip-triage/identity/stats"
    assert alice.get(stats).json() == {
        "unreviewed": 5, "confirmed": 0, "changed": 0, "rejected": 0, "undone": 0, "assigned": 5, "precision": None,
    }
    patch(rows[0], {"diver_id": mine})
    patch(rows[1], {"diver_id": other})
    patch(rows[2], {"triage_status": "rejected"})
    patch(rows[3], {"triage_status": "pending"})
    patch(rows[4], {"dive_code": "101B"})  # details alone are not a verdict on the diver
    assert alice.get(stats, params={"days": 7}).json() == {
        "unreviewed": 1, "confirmed": 1, "changed": 1, "rejected": 1, "undone": 1, "assigned": 5, "precision": 0.5,
    }
    # The first verdict stands; a later edit does not rewrite it.
    patch(rows[1], {"diver_id": mine})
    assert alice.get(stats).json()["changed"] == 1
    # Reviewing leaves the worker's own timestamps alone: its pace is read from them.
    db.expire_all()
    assert {row.candidate_id: row.updated_at for row in db.query(SessionClipIdentity)} == stored
    assert clip_env["as_user"]("bob").get(stats).status_code == 404


def test_a_clip_is_sorted_as_soon_as_its_vector_arrives(clip_env):
    rows = _clips(clip_env, 6)
    worker = TestClient(app)
    alice = clip_env["as_user"]("alice")
    looks = [[1, 0, .1], [1, .1, 0], [0, 1, .1], [.1, 1, 0], [1, 0, 0], [0, 1, 0]]

    def send(row, **extra):
        (job,) = worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"]
        assert job["candidate_id"] == row
        sent = worker.post(f"/api/v1/media/clip-identity/{row}", headers=WORKER,
                           json=_result(job, looks[rows.index(row)], **extra))
        assert sent.status_code == 204

    def patch(row, body):
        return _write(alice, row, body)

    def clip(row):
        return alice.get(f"/api/v1/clip-triage/candidates/{row}").json()

    for row in rows[:4]:
        send(row)
    assert all(clip(row)["triage_status"] == "pending" for row in rows[:4])
    # Alice names two clips of herself; the two others stay open and unlike hers.
    for row in rows[:2]:
        assert patch(row, {"triage_status": "kept", "diver_id": clip_env["alice_diver_id"],
                           "confirm_publish": False}).status_code == 200

    send(rows[4])
    sorted_clip = clip(rows[4])
    assert (sorted_clip["triage_status"], sorted_clip["diver_id"], sorted_clip["auto_assigned"]) == (
        "kept", clip_env["alice_diver_id"], True)
    send(rows[5], doubt=True)
    assert all(clip(row)["triage_status"] == "pending" for row in (rows[2], rows[3], rows[5]))

    # Taken back by the reviewer: later vectors never assign it again.
    assert patch(rows[4], {"triage_status": "pending"}).status_code == 200
    row = clip_env["db"].get(SessionClipIdentity, rows[5])
    row.done = False
    clip_env["db"].commit()
    send(rows[5])
    assert clip(rows[4])["triage_status"] == "pending"


def test_the_ready_alert_waits_for_vectors_and_counts_sorted_clips(clip_env):
    from datetime import datetime, timedelta

    from app.models.session_clip_triage import SessionDetectionJob
    from app.services import notification_service, session_detection

    db = clip_env["db"]
    rows = _clips(clip_env, 5)
    video = db.get(clip_identity.SessionVideo, clip_env["video_id"])
    owner = db.get(clip_identity.AppUser, video.owner_user_id)
    now = datetime.utcnow()
    db.add(SessionDetectionJob(session_video_id=video.id, source_etag=video.etag, status="complete",
                               proposal_count=5, queued_at=now, finished_at=now, next_settlement_at=now))
    db.commit()

    def settle():
        found = session_detection.notify_session_ready_if_settled(
            db, session_id=video.session_id, owner_user_id=owner.id, recorded_date=video.recorded_date)
        return [notification_service.parse_detection_payload(row) for row in found]

    def active(at=None):
        return session_detection._session_has_active_work(db, video.session_id, owner, at or datetime.utcnow())

    # No worker has ever produced a vector: nothing to wait for.
    assert not active()

    worker = TestClient(app)
    alice = clip_env["as_user"]("alice")
    looks = [[1, 0, .1], [1, .1, 0], [0, 1, .1], [1, 0, 0], [1, .05, .05]]

    def send(row):
        (job,) = worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"]
        assert job["candidate_id"] == row
        assert worker.post(f"/api/v1/media/clip-identity/{row}", headers=WORKER,
                           json=_result(job, looks[rows.index(row)])).status_code == 204

    for row in rows[:3]:
        send(row)
    # Two clips still wait for their vector: the alert holds, but not forever.
    assert active() and settle() == []
    # A last attempt still being computed holds it too.
    last = SessionClipIdentity(candidate_id=rows[3], model=clip_identity.MODEL, source_etag=video.etag, detection_s=84,
                               attempts=clip_identity.MAX_ATTEMPTS, lease="x", claimed_until=now + timedelta(minutes=5))
    db.add(last)
    done = SessionClipIdentity(candidate_id=rows[4], model=clip_identity.MODEL, source_etag=video.etag, detection_s=104,
                               done=True)
    db.add(done)
    db.commit()
    assert active()
    db.delete(last)
    db.delete(done)
    db.commit()
    assert not active(datetime.utcnow() + clip_identity.REVIEW_HOLD + timedelta(minutes=1))

    for row in rows[:2]:
        assert alice.patch(f"/api/v1/clip-triage/candidates/{row}", headers=ORIGIN, json={
            "triage_status": "kept", "diver_id": clip_env["alice_diver_id"], "confirm_publish": False,
        }).status_code == 200
    for row in rows[3:]:
        send(row)
    db.expire_all()
    (ready,) = settle()
    assert (ready["outcome"], ready["count"], ready["sorted"]) == ("ready", 1, 2)
    note = db.query(notification_service.Notification).filter_by(type="session_detection").one()
    assert notification_service.render_detection_notification(note)[1].endswith(
        "1 plongeon à trier · 2 déjà classés par DiverID")


def test_a_late_automatic_write_never_replaces_a_reviewers_answer(clip_env):
    rows = _clips(clip_env, 5)
    worker = TestClient(app)
    alice = clip_env["as_user"]("alice")
    for row in rows:
        (job,) = worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"]
        assert worker.post(f"/api/v1/media/clip-identity/{row}", headers=WORKER,
                           json=_result(job, [1, 0, .01 * rows.index(row)])).status_code == 204

    def patch(row, body):
        return _write(alice, row, body)

    auto = {"triage_status": "kept", "diver_id": clip_env["alice_diver_id"], "sync_partner_id": None,
            "confirm_publish": False, "auto_assigned": True}
    named, skipped, rejected, undone, free = rows
    assert patch(named, {"triage_status": "kept", "diver_id": clip_env["bob_diver_id"],
                         "confirm_publish": False}).status_code in (200, 403, 404)
    mine = patch(named, {"triage_status": "kept", "diver_id": clip_env["alice_diver_id"], "confirm_publish": False})
    assert mine.status_code == 200
    assert patch(skipped, {"skip": True}).status_code == 200
    assert patch(rejected, {"triage_status": "rejected"}).status_code == 200
    assert patch(undone, auto).json()["auto_assigned"] is True
    assert patch(undone, {"triage_status": "pending", "auto_assigned": False}).json()["triage_status"] == "pending"

    for row, status in ((named, "kept"), (skipped, "pending"), (rejected, "rejected"), (undone, "pending")):
        late = patch(row, auto)
        assert late.status_code == 200
        assert (late.json()["triage_status"], late.json()["auto_assigned"]) == (status, False)
        assert late.json()["auto_declined"] is True
    assert patch(skipped, auto).json()["skipped_at"] is not None

    # Taking back an automatic assignment leaves a clip a reviewer named since.
    assert patch(named, {"triage_status": "pending", "auto_assigned": False}).json()["triage_status"] == "kept"
    # Anything beyond naming a diver is refused outright.
    assert alice.post(f"/api/v1/clip-triage/candidates/{free}/automatic", headers=ORIGIN, json={
        "op": "page-op-1", "diver_id": clip_env["alice_diver_id"], "dive_code": "101B"}).status_code == 422
    landed = patch(free, auto).json()
    assert landed["auto_assigned"] is True and "auto_declined" not in landed
    # The same write again, after a lost answer, is still this page's own; another page's is not.
    assert "auto_declined" not in patch(free, auto).json()
    assert patch(free, {**auto, "auto_op": "other-page-1"}).json()["auto_declined"] is True
    # Only the page that made it takes it back.
    other = patch(free, {"triage_status": "pending", "auto_assigned": False, "auto_op": "other-page-1"}).json()
    assert (other["triage_status"], other["auto_assigned"]) == ("kept", True)
    back = patch(free, {"triage_status": "pending", "auto_assigned": False}).json()
    assert (back["triage_status"], back["diver_id"]) == ("pending", None)
    # Decided in another session than the recording is in now: left alone.
    moved = alice.post(f"/api/v1/clip-triage/candidates/{free}/automatic", headers=ORIGIN, json={
        "op": "page-op-2", "diver_id": clip_env["alice_diver_id"], "key": "s999999"}).json()
    assert (moved["triage_status"], moved["auto_declined"]) == ("pending", True)


def test_the_switch_stops_jobs_likeness_and_automatic_writes(clip_env, monkeypatch):
    rows = _clips(clip_env, 3)
    worker = TestClient(app)
    alice = clip_env["as_user"]("alice")
    for row in rows:
        (job,) = worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"]
        assert worker.post(f"/api/v1/media/clip-identity/{row}", headers=WORKER,
                           json=_result(job, [1, 0, 0])).status_code == 204
    key = alice.get(f"/api/v1/clip-triage/candidates/{rows[0]}").json()["rotation_key"]
    assert len(alice.get("/api/v1/clip-triage/identity", params={"key": key}).json()["clips"]) == 3

    monkeypatch.setattr(clip_identity, "enabled", lambda: False)
    clip_env["db"].query(SessionClipIdentity).update({SessionClipIdentity.done: False})
    clip_env["db"].commit()
    assert worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"] == []
    assert alice.get("/api/v1/clip-triage/identity", params={"key": key}).json()["clips"] == []
    late = _write(alice, rows[0], {
        "triage_status": "kept", "diver_id": clip_env["alice_diver_id"], "confirm_publish": False, "auto_assigned": True,
    })
    assert late.json()["triage_status"] == "pending"


def test_a_diver_the_reviewer_cannot_see_still_competes(clip_env):
    rows = _clips(clip_env, 4)
    worker = TestClient(app)
    for row in rows:
        (job,) = worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"]
        assert worker.post(f"/api/v1/media/clip-identity/{row}", headers=WORKER,
                           json=_result(job, [1, 0, .01 * rows.index(row)])).status_code == 204
    db = clip_env["db"]
    for row in rows[:2]:
        cand = db.get(SessionClipCandidate, row)
        cand.triage_status, cand.diver_id = "kept", clip_env["bob_diver_id"]
    db.commit()
    video = db.get(clip_identity.SessionVideo, clip_env["video_id"])
    key = clip_identity.triage._rotation_timeline(video)[0]
    clips = clip_identity._likeness(db, key, {video.id: video}, {clip_env["alice_diver_id"]})[0]
    seen = {clip["id"]: clip for clip in clips}
    assert [(seen[row]["state"], seen[row]["diver_id"]) for row in rows[:2]] == [("named", -1), ("named", -1)]
    assert clip_env["bob_diver_id"] not in {clip["diver_id"] for clip in clips}
    # The hidden diver wins these clips, so nobody visible gets them.
    assert clip_identity.sortable(clips, np.full((4, 4), 127), clip_identity.RULE) == []


def test_server_and_page_sort_the_same_clips():
    import json
    from pathlib import Path

    case = json.loads((Path(__file__).parents[2] / "frontend/src/components/session-video/diverLikeness.fixture.json").read_text())
    count = len(case["clips"])
    found = clip_identity.sortable(case["clips"], np.array(case["steps"]).reshape(count, count), case["rule"])
    assert [[clip, diver] for clip, diver, _ in found] == case["sorted"]


def test_details_saved_as_a_draft_keep_the_automatic_mark(clip_env):
    rows = _clips(clip_env, 1)
    worker = TestClient(app)
    alice = clip_env["as_user"]("alice")
    (job,) = worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"]
    assert worker.post(f"/api/v1/media/clip-identity/{rows[0]}", headers=WORKER,
                       json=_result(job, [1, 0, 0])).status_code == 204

    def patch(body):
        return _write(alice, rows[0], body).json()

    assert patch({"triage_status": "kept", "diver_id": clip_env["alice_diver_id"], "sync_partner_id": None,
                  "confirm_publish": False, "auto_assigned": True})["auto_assigned"] is True
    # What the details step sends for an unfinished draft.
    draft = patch({"triage_status": "kept", "dive_code": "101B", "confirm_publish": False})
    assert (draft["auto_assigned"], draft["dive_code"]) == (True, "101B")
    assert clip_env["db"].get(SessionClipIdentity, rows[0]).auto_outcome is None
    assert patch({"diver_id": clip_env["alice_diver_id"]})["auto_assigned"] is False


def test_a_clip_out_of_attempts_is_tried_again_a_day_later(clip_env):
    from datetime import datetime, timedelta

    (clip,) = _clips(clip_env, 1)
    worker = TestClient(app)
    db = clip_env["db"]
    for _ in range(clip_identity.MAX_ATTEMPTS):
        assert len(worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"]) == 1
        # Leased, the last attempt included: still being worked on.
        assert clip_identity.progress(db, [clip_env["video_id"]])["later"] == 0
        db.query(SessionClipIdentity).update({SessionClipIdentity.claimed_until: datetime.utcnow() - timedelta(minutes=1)})
        db.commit()
    assert worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"] == []
    # Nothing is due now: the clip is not done, it waits for tomorrow.
    assert clip_identity.progress(db, [clip_env["video_id"]]) == {"done": 0, "total": 1, "later": 1, "eta_seconds": None}
    db.query(SessionClipIdentity).update({SessionClipIdentity.updated_at: datetime.utcnow() - timedelta(days=2)})
    db.commit()
    assert clip_identity.progress(db, [clip_env["video_id"]])["later"] == 0  # due again
    (job,) = worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"]
    assert job["candidate_id"] == clip
    db.expire_all()
    assert db.get(SessionClipIdentity, clip).attempts == 1


def test_skip_takes_back_a_fresh_automatic_name_and_stray_results_are_refused(clip_env):
    _clips(clip_env, 2)
    worker = TestClient(app)
    alice = clip_env["as_user"]("alice")
    # Another export of the model than the first worker's gets no work.
    (job,) = worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"]
    assert worker.post(JOBS, headers=WORKER, json={**POLL, "assets": "cd34"}).json()["jobs"] == []
    first = f"/api/v1/media/clip-identity/{job['candidate_id']}"
    assert worker.post(first, headers=WORKER, json=_result(job, [1, 0, 0, 0])).status_code == 422
    assert worker.post(first, headers=WORKER, json=_result(job, [1, 0, 0])).status_code == 204

    # DiverID named the clip on screen a moment before the reviewer skipped it.
    named = _write(alice, job["candidate_id"], {"auto_assigned": True, "diver_id": clip_env["alice_diver_id"]}).json()
    assert named["auto_assigned"] is True
    skipped = _write(alice, job["candidate_id"], {"skip": True}).json()
    assert (skipped["triage_status"], skipped["diver_id"], skipped["auto_assigned"]) == ("pending", None, False)
    assert skipped["skipped_at"] is not None
    clip_env["db"].expire_all()
    assert clip_env["db"].get(SessionClipIdentity, job["candidate_id"]).auto_outcome == "undone"

    # A recording deleted while the worker computed keeps no new vector.
    (job,) = worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"]
    clip_env["db"].get(clip_identity.SessionVideo, clip_env["video_id"]).deleted_at = clip_identity.datetime.utcnow()
    clip_env["db"].commit()
    late = worker.post(f"/api/v1/media/clip-identity/{job['candidate_id']}", headers=WORKER, json=_result(job, [1, 0, 0]))
    assert late.status_code == 409


def test_a_held_alert_is_released_before_storage_is_reached(monkeypatch, clip_env):
    from app.services import session_detection, session_videos

    swept = []
    monkeypatch.setattr(session_detection, "sweep_settlements", lambda db, notifications: swept.append(True))

    def no_storage():
        raise RuntimeError("bucket unreachable")

    monkeypatch.setattr(session_videos, "storage_client", no_storage)
    with pytest.raises(RuntimeError):
        session_videos.reconcile(clip_env["db"])
    assert swept == [True]


def test_a_refused_assignment_names_the_diver_that_no_longer_exists(clip_env):
    (clip,) = _clips(clip_env, 1)
    refused = _write(clip_env["as_user"]("alice"), clip, {"triage_status": "kept", "diver_id": 999999})
    assert (refused.status_code, refused.json()["detail"]) == (404, "Diver not found")
    assert refused.headers["x-missing-divers"] == "999999"


def test_the_session_card_reads_how_far_the_worker_is(clip_env):
    from datetime import datetime


def test_the_session_card_reads_how_far_the_worker_is(clip_env, monkeypatch):
    from datetime import datetime, timedelta

    from app.models.session_clip_triage import SessionDetectionJob
    from app.services import session_detection

    # Results stored within milliseconds say nothing about the worker's pace: keep the default.
    monkeypatch.setattr(clip_identity, "PACE_WINDOW", timedelta(seconds=-1))
    db, worker = clip_env["db"], TestClient(app)
    _clips(clip_env, 4)
    video = db.get(clip_identity.SessionVideo, clip_env["video_id"])
    owner_id, session_id, now = video.owner_user_id, video.session_id, datetime.utcnow()
    # An earlier recording of the same session: the worker reaches it last.
    earlier = clip_identity.SessionVideo(
        session_id=session_id, owner_user_id=owner_id, bucket=video.bucket, object_key="inbox/earlier.MOV", etag="etag-e",
        status="ready", recorded_at=video.recorded_at - timedelta(hours=1), recorded_date=video.recorded_date,
        duration_seconds=600.0, size_bytes=1)
    db.add(earlier)
    db.flush()
    db.add_all([SessionClipCandidate(session_video_id=earlier.id, start_s=20.0 * i, end_s=20.0 * i + 6,
                                     detector_meta={"t_s": 20.0 * i + 4}) for i in (1, 2)])
    db.add_all([SessionDetectionJob(session_video_id=row.id, source_etag=row.etag, status="complete",
                                    proposal_count=2, queued_at=now, finished_at=now) for row in (video, earlier)])
    db.commit()

    def card():
        db.expire_all()
        return session_detection.identity_progress(db, session_id, db.get(clip_identity.AppUser, owner_id))

    def settle(vector):
        job = worker.post(JOBS, headers=WORKER, json=POLL).json()["jobs"][0]
        assert worker.post(f"/api/v1/media/clip-identity/{job['candidate_id']}", headers=WORKER,
                           json=_result(job, vector)).status_code == 204

    assert card() is None  # no worker: nothing to wait for
    assert session_detection.has_scanned_clips(db, session_id, db.get(clip_identity.AppUser, owner_id))  # keep asking
    worker.post(JOBS, headers=WORKER, json={**POLL, "model": "other"})
    assert card() is None
    settle([1, 0, 0])
    assert card() == {"done": 1, "total": 6, "later": 0, "eta_seconds": 225}
    for _ in range(3):
        settle(None)
    # The newer recording is finished: it stays in the count, the wait is the earlier one's.
    assert card() == {"done": 4, "total": 6, "later": 0, "eta_seconds": 90}
    settle(None)
    settle(None)
    assert card() is None
