from datetime import timedelta

from app.models.calendar import EventResource
from app.services import calendar_alerts as alerts, calendar_steps as steps
from tests.test_calendar_domain import TODAY, cal, flags  # noqa: F401
from tests.test_calendar_task05 import API, deliveries, factory, inbox, interest, place_on, run


def add_step(cal, key="fed", editor="admin", **overrides):
    eid = cal["events"][key].id
    path = f"{API}/events/{eid}"
    c = cal["login"](editor)
    event = c.get(path).json()
    item = {
        "kind": "registration", "label": "PSV entry", "deadline_kind": "official_entry",
        "url": "https://example.test/entry",
        "due_at": f"{TODAY + timedelta(days=9)}T19:00:00+01:00",
        **overrides,
    }
    existing = [{**{k: row[k] for k in ("id", "kind", "label", "url", "restricted_to_club",
                 "deadline_kind", "due_at", "opens_at", "edition_label")},
                 "verified": bool(row["source_verified_at"])} for row in event["resources"]]
    result = c.patch(path, json={"expected_version": event["version"], "resources": [*existing, item]})
    assert result.status_code == 200, result.text
    event = result.json()
    return event, next(row for row in event["resources"] if row["label"] == item["label"])


def test_quick_patch_keeps_other_resources_and_personal_progress(cal):
    event, step = add_step(cal)
    eid, sid = event["id"], step["id"]
    path = f"{API}/events/{eid}/resources/{sid}"
    for _ in range(2):
        r = cal["login"]("alice").put(f"{path}/completion", json={"completed": True})
        assert r.status_code == 200, r.text
        assert r.json()["my_completed"] is True
    payload = {"expected_version": event["version"], "url": "https://example.test/new"}
    assert cal["login"]("alice").patch(path, json=payload).status_code == 403
    r = cal["login"]("admin").patch(path, json=payload)
    assert r.status_code == 200, r.text
    updated = r.json()["resources"][0]
    assert (updated["id"], updated["due_at"], updated["url"]) == (sid, step["due_at"], payload["url"])
    assert updated["my_completed"] is False
    assert cal["login"]("admin").patch(path, json=payload).status_code == 409
    assert cal["login"]("alice").get(f"{API}/events/{eid}").json()["resources"][0]["my_completed"] is True


def test_reminders_are_distinct_and_done_suppresses_later_reminder(cal):
    place_on(cal, "fed", TODAY + timedelta(days=11))
    event, first = add_step(cal)
    _, second = add_step(cal, label="Dive sheets", kind="dive_sheets", deadline_kind="dive_sheet", due_at=None,
                         opens_at=f"{TODAY + timedelta(days=5)}T09:00:00+01:00")
    interest(cal, "alice", "fed")
    interest(cal, "bob", "fed", "maybe")
    db = cal["db"]
    first_times = dict((phase, at) for phase, at, _ in steps.moments(db.get(EventResource, first["id"]), event["timezone"]))
    second_times = dict((phase, at) for phase, at, _ in steps.moments(db.get(EventResource, second["id"]), event["timezone"]))
    run(cal, now=first_times["d7"])
    run(cal, now=first_times["d7"])
    rows = deliveries(cal, kind="step")
    assert len(rows) == 1
    assert rows[0].details == {"step_id": first["id"], "phase": "d7"}
    msg = next(row for row in inbox(cal, "alice") if row["calendar"]["kind"] == "step")
    assert msg["calendar"]["step_label"] == first["label"]
    assert inbox(cal, "bob") == []
    r = cal["login"]("alice").put(
        f"{API}/events/{event['id']}/resources/{first['id']}/completion", json={"completed": True})
    assert r.status_code == 200, r.text
    run(cal, now=second_times["open"])
    run(cal, now=first_times["d1"])
    assert {row.details["phase"] for row in deliveries(cal, kind="step")} == {"d7", "open"}


def test_pending_step_is_rechecked_before_send(cal):
    place_on(cal, "fed", TODAY + timedelta(days=11))
    event, step = add_step(cal)
    interest(cal, "alice", "fed")
    db = cal["db"]
    _, now, _ = next(steps.moments(db.get(EventResource, step["id"]), event["timezone"]))
    with factory(cal)() as session:
        assert steps.plan(session, now, 10, alerts.REMINDER_GRACE, alerts._new_delivery) == 1
        session.commit()
    path = f"{API}/events/{event['id']}/resources/{step['id']}"
    response = cal["login"]("admin").patch(path, json={"expected_version": event["version"], "due_at": None})
    assert response.status_code == 200, response.text
    run(cal, now=now)
    assert deliveries(cal, kind="step")[0].suppressed_reason == "changed"


def test_restricted_step_remains_private(cal):
    event, step = add_step(cal, key="ocomm", editor="omanager", restricted_to_club=True)
    path = f"{API}/events/{event['id']}/resources/{step['id']}/completion"
    assert cal["login"]("alice").put(path, json={"completed": True}).status_code == 404
    assert cal["login"]("outsider").put(path, json={"completed": True}).status_code == 200


def test_planning_resumes_past_completed_and_duplicate_targets(cal, monkeypatch):
    place_on(cal, "fed", TODAY + timedelta(days=11))
    event, step = add_step(cal)
    interest(cal, "alice", "fed")
    interest(cal, "bob", "fed")
    interest(cal, "coach", "fed")
    r = cal["login"]("coach").put(
        f"{API}/events/{event['id']}/resources/{step['id']}/completion", json={"completed": True})
    assert r.status_code == 200, r.text
    db = cal["db"]
    _, now, _ = next(steps.moments(db.get(EventResource, step["id"]), event["timezone"]))
    session_factory = factory(cal)
    pages = []
    read_page = steps._recipient_page

    def track_page(*args):
        rows = read_page(*args)
        pages.append([tuple(row) for row in rows])
        return rows

    monkeypatch.setattr(steps, "_recipient_page", track_page)

    def plan(batch=1, commit=True):
        with session_factory() as session:
            count = steps.plan(session, now, batch, alerts.REMINDER_GRACE, alerts._new_delivery)
            if commit:
                session.commit()
            return count

    assert plan() == 0  # Coach's completed step still consumes one scan slot.
    assert plan(commit=False) == 1
    assert plan() == 1  # Rolling back Alice's delivery rolls back the cursor.
    assert plan() == 1  # Bob still gets a turn, even though prior rows filled the page.
    assert plan() == 0  # End of sweep.
    assert plan() == 0  # Wrap, then read the already-completed first recipient.
    assert plan() == 0  # Already-planned Alice also consumes only one scan slot.
    assert all(len(page) <= 1 for page in pages)
    assert [row.user_id for row in deliveries(cal, kind="step")] == [
        cal["users"]["alice"].id, cal["users"]["bob"].id]


def test_planning_resumes_between_two_simultaneous_phases(cal):
    place_on(cal, "fed", TODAY + timedelta(days=11))
    event, first = add_step(cal)
    db = cal["db"]
    _, now, _ = next(steps.moments(db.get(EventResource, first["id"]), event["timezone"]))
    # The opening date and J-7 also happen at the same time for this step.
    opening = now.isoformat() + "Z"
    path = f"{API}/events/{event['id']}/resources/{first['id']}"
    r = cal["login"]("admin").patch(path, json={"expected_version": event["version"], "opens_at": opening})
    assert r.status_code == 200, r.text
    interest(cal, "alice", "fed")
    session_factory = factory(cal)
    for _ in range(2):
        with session_factory() as session:
            assert steps.plan(session, now, 1, alerts.REMINDER_GRACE, alerts._new_delivery) == 1
            session.commit()
    assert {row.details["phase"] for row in deliveries(cal, kind="step")} == {"open", "d7"}


def test_legacy_registration_field_does_not_duplicate_or_remove_step(cal):
    event, step = add_step(cal)
    client = cal["login"]("admin")
    path = f"{API}/events/{event['id']}"
    for url in (step["url"], None):
        result = client.patch(path, json={"expected_version": event["version"], "registration_url": url})
        assert result.status_code == 200, result.text
        assert result.json()["version"] == event["version"]
        assert [row["id"] for row in result.json()["resources"]] == [step["id"]]

    result = client.patch(path, json={"expected_version": event["version"],
                                      "registration_url": "https://example.test/other"})
    assert result.status_code == 200, result.text
    assert len(result.json()["resources"]) == 2
    result = client.patch(path, json={"expected_version": result.json()["version"], "registration_url": None})
    assert result.status_code == 200, result.text
    assert result.json()["resources"] == [step]


def test_quick_patch_cannot_edit_cancelled_event(cal):
    event, step = add_step(cal)
    client = cal["login"]("admin")
    path = f"{API}/events/{event['id']}"
    result = client.post(path + "/cancel", json={"expected_version": event["version"]})
    assert result.status_code == 200, result.text
    result = client.patch(f"{path}/resources/{step['id']}",
                          json={"expected_version": result.json()["version"], "label": "Not editable"})
    assert result.status_code == 409, result.text
    assert result.json()["detail"]["code"] == "event_cancelled"
