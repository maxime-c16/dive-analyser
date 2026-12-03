"""Scoped calendar API tokens, event resources API, event search and local MCP tests."""
import http.server
import importlib.util
import io
import json
import os
import stat
import threading
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.models.calendar import CalendarApiToken, CalendarChangeLog, EventResource
from app.models.security_audit_log import SecurityAuditEvent
from app.services import calendar_access as access
from app.services import calendar_tokens as tokens
from app.services import sessions as sessions_authority
from scripts import manage_calendar_tokens as token_cli
from tests.test_calendar_domain import TODAY, cal, flags  # noqa: F401

API = "/api/v1/calendar"
DAY = (TODAY + timedelta(days=10)).isoformat()


def _load_mcp_module():
    path = Path(__file__).parents[2] / "tools" / "calendar-mcp" / "server.py"
    spec = importlib.util.spec_from_file_location("calendar_mcp_server", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _bearer(raw_token: str) -> dict:
    return {"Authorization": f"Bearer {raw_token}"}


# --- Scoped bearer token auth & isolation ------------------------------------------

def test_read_and_write_token_scopes_and_route_isolation(cal):
    db, u, cals = cal["db"], cal["users"], cal["cals"]
    client = cal["client"]
    client.cookies.clear()

    read_raw, _ = tokens.create_token(db, user_id=u["manager"].id, name="readonly", scope="calendar:read")
    write_raw, _ = tokens.create_token(db, user_id=u["manager"].id, name="readwrite", scope="calendar:write")
    admin_raw, _ = tokens.create_token(db, user_id=u["admin"].id, name="admin-cal", scope="calendar:write")
    db.commit()

    # Read token can list calendars and search events, but cannot write (403 insufficient_scope).
    assert client.get(f"{API}/calendars", headers=_bearer(read_raw)).status_code == 200
    assert client.get(f"{API}/events", headers=_bearer(read_raw)).status_code == 200
    denied = client.post(
        f"{API}/events",
        headers=_bearer(read_raw),
        json={
            "calendar_id": cals["k"].id,
            "event_type": "competition",
            "audience": "club",
            "title": "Blocked create",
            "when": {"all_day": True, "start_date": DAY},
        },
    )
    assert denied.status_code == 403
    assert denied.json()["detail"]["code"] == "insufficient_scope"

    # Write token creates and updates events as the bound user with full optimistic locking.
    created = client.post(
        f"{API}/events",
        headers={**_bearer(write_raw), "Idempotency-Key": "mcp-eindhoven-1"},
        json={
            "calendar_id": cals["k"].id,
            "event_type": "competition",
            "audience": "club",
            "title": "PSV Master Diving Cup",
            "venue_name": "De Tongelreep, Eindhoven",
            "when": {"all_day": True, "start_date": DAY},
        },
    )
    assert created.status_code == 201, created.text
    ev = created.json()
    assert ev["version"] == 1 and ev["title"] == "PSV Master Diving Cup"

    # Calendar tokens NEVER grant access to admin or non-calendar routes (even for is_admin users).
    assert client.get(f"{API}/admin/alerts/health", headers=_bearer(admin_raw)).status_code == 401
    assert client.post(
        f"{API}/admin/clubs",
        headers=_bearer(admin_raw),
        json={"slug": "nope", "name": "Nope"},
    ).status_code == 401
    assert client.get("/api/v1/auth/me", headers=_bearer(admin_raw)).status_code == 401
    assert client.get("/api/v1/admin/clubs", headers=_bearer(admin_raw)).status_code == 401

    # Calendar tokens still obey all calendar_access boundaries (no cross-club visibility/writes).
    outsider_raw, _ = tokens.create_token(db, user_id=u["outsider"].id, name="out", scope="calendar:write")
    alice_raw, _ = tokens.create_token(db, user_id=u["alice"].id, name="alice", scope="calendar:write")
    db.commit()
    assert client.get(f"{API}/events/{ev['id']}", headers=_bearer(outsider_raw)).status_code == 404
    assert client.patch(
        f"{API}/events/{ev['id']}",
        headers=_bearer(alice_raw),
        json={"expected_version": 1, "title": "Unauthorized"},
    ).status_code == 403


def test_token_lifecycle_revocation_expiry_and_no_cookie_fallback(cal, flags):
    db, u = cal["db"], cal["users"]
    client = cal["client"]

    raw, row = tokens.create_token(db, user_id=u["manager"].id, name="live", scope="calendar:write")
    exp_raw, exp_row = tokens.create_token(
        db,
        user_id=u["manager"].id,
        name="expiring",
        scope="calendar:read",
        expires_at=datetime.utcnow() + timedelta(hours=1),
    )
    row_id, exp_row_id = row.id, exp_row.id
    db.commit()

    # Valid token updates last_used_at.
    client.cookies.clear()
    assert client.get(f"{API}/calendars", headers=_bearer(raw)).status_code == 200
    assert db.get(CalendarApiToken, row_id).last_used_at is not None

    # Expired token fails closed.
    exp_live = db.get(CalendarApiToken, exp_row_id)
    exp_live.expires_at = datetime.utcnow() - timedelta(seconds=1)
    db.commit()
    assert client.get(f"{API}/calendars", headers=_bearer(exp_raw)).status_code == 401

    # Invalid Authorization header NEVER falls back to a valid browser session cookie.
    authed = cal["login"]("manager")
    assert authed.get(f"{API}/calendars").status_code == 200
    assert authed.get(f"{API}/calendars", headers=_bearer("dcal_not_a_real_token")).status_code == 401
    assert authed.get(f"{API}/calendars", headers={"Authorization": "Basic abc"}).status_code == 401

    # Normal browser login keeps calendar API tokens alive.
    cal["login"]("manager")
    client.cookies.clear()
    assert client.get(f"{API}/calendars", headers=_bearer(raw)).status_code == 200

    # Operator revoke_all_user_sessions revokes calendar API tokens too.
    sessions_authority.revoke_all_user_sessions(db, u["manager"].id)
    assert client.get(f"{API}/calendars", headers=_bearer(raw)).status_code == 401

    # Disabled calendar hides routes (404) even with a valid bearer token.
    fresh_raw, _ = tokens.create_token(db, user_id=u["coach"].id, name="coach", scope="calendar:read")
    db.commit()
    flags.calendar_enabled = False
    assert client.get(f"{API}/calendars", headers=_bearer(fresh_raw)).status_code == 404
    flags.calendar_enabled = True

    # Deactivating the user immediately rejects their token.
    from app.models.user_auth import AppUser

    db.get(AppUser, u["coach"].id).is_active = False
    db.commit()
    assert client.get(f"{API}/calendars", headers=_bearer(fresh_raw)).status_code == 401


def test_missing_tokens_table_fails_closed_without_caching_false(cal, monkeypatch):
    tokens._TOKENS_READY_ENGINES.clear()
    client = cal["client"]
    client.cookies.clear()
    db, u = cal["db"], cal["users"]
    raw, _ = tokens.create_token(db, user_id=u["manager"].id, name="t", scope="calendar:read")
    db.commit()

    class FakeInspector:
        def has_table(self, name):
            return name != "calendar_api_tokens"

    monkeypatch.setattr(tokens, "inspect", lambda bind: FakeInspector())
    assert client.get(f"{API}/calendars", headers=_bearer(raw)).status_code == 401
    monkeypatch.undo()
    # Because False was never cached, real inspection succeeds immediately after.
    assert client.get(f"{API}/calendars", headers=_bearer(raw)).status_code == 200


# --- Event Resources API -----------------------------------------------------------

def test_event_resources_crud_verification_idempotency_and_guards(cal):
    db, u, cals = cal["db"], cal["users"], cal["cals"]
    raw, _ = tokens.create_token(db, user_id=u["manager"].id, name="mcp", scope="calendar:write")
    db.commit()
    client = cal["client"]
    client.cookies.clear()
    headers = _bearer(raw)

    # Mutual exclusion: sending both resources and registration_url is rejected.
    both = client.post(
        f"{API}/events",
        headers=headers,
        json={
            "calendar_id": cals["k"].id,
            "event_type": "competition",
            "audience": "community",
            "title": "Bad Both",
            "when": {"all_day": True, "start_date": DAY},
            "registration_url": "https://example.org/reg",
            "resources": [{"kind": "official_info", "label": "Site", "url": "https://example.org"}],
        },
    )
    assert both.status_code == 422 and both.json()["detail"]["code"] == "conflicting_fields"

    # Bad URL scheme is rejected.
    bad_url = client.post(
        f"{API}/events",
        headers=headers,
        json={
            "calendar_id": cals["k"].id,
            "event_type": "competition",
            "audience": "club",
            "title": "Bad URL",
            "when": {"all_day": True, "start_date": DAY},
            "resources": [{"kind": "other", "label": "XSS", "url": "javascript:alert(1)"}],
        },
    )
    assert bad_url.status_code == 422

    # Club-restricted resource rejected on personal calendar.
    personal_bad = client.post(
        f"{API}/events",
        headers=headers,
        json={
            "event_type": "outing",
            "audience": "invited",
            "title": "Personal",
            "when": {"all_day": True, "start_date": DAY},
            "resources": [{"kind": "club_chat", "label": "Chat", "restricted_to_club": True}],
        },
    )
    assert personal_bad.status_code == 422

    # Create community competition on club calendar with mixed public + club-restricted + verified resources.
    resources_v1 = [
        {
            "kind": "registration",
            "label": "Entry form",
            "url": "https://forms.example.org/mdc",
            "deadline_kind": "official_entry",
            "due_at": "2027-01-15T22:59:59Z",
            "edition_label": "2027",
            "verified": True,
        },
        {
            "kind": "dive_sheets",
            "label": "DiveRecorder",
            "url": "https://www.diverecorder.co.uk",
            "verified": True,
        },
        {
            "kind": "club_chat",
            "label": "WhatsApp KCPM",
            "url": "https://chat.whatsapp.com/secret",
            "restricted_to_club": True,
            "verified": False,
        },
    ]
    res = client.post(
        f"{API}/events",
        headers=headers,
        json={
            "calendar_id": cals["k"].id,
            "event_type": "competition",
            "audience": "community",
            "title": "PSV Master Diving Cup 2027",
            "when": {"all_day": True, "start_date": DAY},
            "resources": resources_v1,
        },
    )
    assert res.status_code == 201, res.text
    ev = res.json()
    assert len(ev["resources"]) == 3
    reg_before = next(r for r in ev["resources"] if r["kind"] == "registration")
    assert reg_before["source_verified_at"] is not None
    assert reg_before["deadline_kind"] == "official_entry"
    assert reg_before["due_at"] == "2027-01-15T22:59:59Z"
    chat_res = next(r for r in ev["resources"] if r["kind"] == "club_chat")
    assert chat_res["restricted_to_club"] is True and chat_res["source_verified_at"] is None

    # Outsider sees the community event, but NEVER the club-restricted resource.
    outsider_ev = cal["login"]("outsider").get(f"{API}/events/{ev['id']}").json()
    assert {r["kind"] for r in outsider_ev["resources"]} == {"registration", "dive_sheets"}
    client.cookies.clear()

    # Exact same resources payload is a no-op (version stays 1).
    noop = client.patch(
        f"{API}/events/{ev['id']}",
        headers=headers,
        json={"expected_version": 1, "resources": resources_v1},
    )
    assert noop.status_code == 200 and noop.json()["version"] == 1

    # Adding a 4th resource bumps version, logs change, and preserves prior verified timestamp.
    resources_v2 = resources_v1 + [
        {"kind": "official_info", "label": "PSV site", "url": "https://www.psvschoonspringen.nl", "verified": True}
    ]
    updated = client.patch(
        f"{API}/events/{ev['id']}",
        headers=headers,
        json={"expected_version": 1, "resources": resources_v2},
    )
    assert updated.status_code == 200, updated.text
    ev2 = updated.json()
    assert ev2["version"] == 2 and len(ev2["resources"]) == 4
    reg_after = next(r for r in ev2["resources"] if r["kind"] == "registration")
    assert reg_after["source_verified_at"] == reg_before["source_verified_at"]

    # Legacy web UI edit sending only unchanged registration_url preserves all 4 resources!
    ui_edit = client.patch(
        f"{API}/events/{ev['id']}",
        headers=headers,
        json={
            "expected_version": 2,
            "venue_address": "Antoon Coolenlaan 1, Eindhoven",
            "registration_url": "https://forms.example.org/mdc",
        },
    )
    assert ui_edit.status_code == 200
    ev3 = ui_edit.json()
    assert ev3["version"] == 3 and len(ev3["resources"]) == 4
    assert ev3["venue_address"] == "Antoon Coolenlaan 1, Eindhoven"
    logs = db.query(CalendarChangeLog).filter_by(event_id=ev["id"]).all()
    assert any("resources" in (entry.changes or {}) for entry in logs)


# --- Bounded Event Search API ------------------------------------------------------

def test_event_search_visibility_wildcards_pagination_and_no_n_plus_1(cal, monkeypatch):
    db, u, cals = cal["db"], cal["users"], cal["cals"]
    manager = cal["login"]("manager")
    for title, venue in [
        ("Eindhoven 100% Cup", "De Tongelreep"),
        ("Lyon_Meet", "Piscine Lyon"),
        ("Paris Open", "Montreuil"),
    ]:
        r = manager.post(
            f"{API}/events",
            json={
                "calendar_id": cals["k"].id,
                "event_type": "competition",
                "audience": "club",
                "title": title,
                "venue_name": venue,
                "when": {"all_day": True, "start_date": DAY},
            },
        )
        assert r.status_code == 201, r.text

    # Wildcard characters % and _ are escaped literally.
    pct = manager.get(f"{API}/events", params={"q": "100%"}).json()
    assert [i["title"] for i in pct["items"]] == ["Eindhoven 100% Cup"]
    und = manager.get(f"{API}/events", params={"q": "Lyon_"}).json()
    assert [i["title"] for i in und["items"]] == ["Lyon_Meet"]
    venue_hit = manager.get(f"{API}/events", params={"q": "tongelreep"}).json()
    assert len(venue_hit["items"]) == 1
    assert venue_hit["items"][0]["occurrence_count"] == 1
    assert venue_hit["items"][0]["can_edit"] is True
    assert venue_hit["items"][0]["first_window_start"] is not None

    # Pagination walks deterministically with after_id.
    p1 = manager.get(f"{API}/events", params={"event_type": "competition", "limit": 2}).json()
    assert len(p1["items"]) == 2 and p1["next_after_id"] == p1["items"][-1]["id"]
    p2 = manager.get(
        f"{API}/events",
        params={"event_type": "competition", "limit": 2, "after_id": p1["next_after_id"]},
    ).json()
    assert len(p2["items"]) >= 1
    assert set(i["id"] for i in p1["items"]).isdisjoint(i["id"] for i in p2["items"])

    # Outsider cannot discover KCPM club competitions through search.
    out = cal["login"]("outsider").get(f"{API}/events", params={"q": "Eindhoven"}).json()
    assert out["items"] == []

    # No N+1 membership lookup per event.
    def fail_n_plus_1(*args, **kwargs):
        raise AssertionError("N+1 active_membership call")

    monkeypatch.setattr(access, "active_membership", fail_n_plus_1)
    assert cal["login"]("manager").get(f"{API}/events", params={"event_type": "competition"}).status_code == 200


# --- Operator Token CLI ------------------------------------------------------------

def test_manage_calendar_tokens_cli_create_list_revoke(cal, tmp_path):
    db, u = cal["db"], cal["users"]
    token_file = tmp_path / "mcp.token"
    parser = token_cli.build_parser()

    args = parser.parse_args([
        "create",
        "--email", u["manager"].email,
        "--name", "macbook-mcp",
        "--scope", "calendar:write",
        "--token-file", str(token_file),
    ])
    created = token_cli.cmd_create(db, args)
    assert "token" not in created and created["token_file"] == str(token_file)
    assert stat.S_IMODE(os.stat(token_file).st_mode) == 0o600
    raw = token_file.read_text().strip()
    assert raw.startswith("dcal_") and created["prefix"] == raw[:12]

    # Refuses to overwrite an existing file.
    with pytest.raises(SystemExit):
        token_cli.cmd_create(db, args)

    # List never includes raw token or hash and paginates explicitly via --after-id/--limit.
    listed = token_cli.cmd_list(db, parser.parse_args(["list", "--email", u["manager"].email]))
    assert len(listed["items"]) == 1 and listed["next_after_id"] is None
    assert raw not in json.dumps(listed)
    assert tokens.hash_token(raw) not in json.dumps(listed)

    extra_a = token_cli.cmd_create(
        db,
        parser.parse_args(["create", "--email", u["manager"].email, "--name", "extra-a", "--stdout"]),
    )
    extra_b = token_cli.cmd_create(
        db,
        parser.parse_args(["create", "--email", u["manager"].email, "--name", "extra-b", "--stdout"]),
    )
    page1 = token_cli.cmd_list(
        db,
        parser.parse_args(["list", "--email", u["manager"].email, "--limit", "2"]),
    )
    assert len(page1["items"]) == 2 and page1["next_after_id"] == page1["items"][-1]["id"]
    page2 = token_cli.cmd_list(
        db,
        parser.parse_args([
            "list",
            "--email", u["manager"].email,
            "--limit", "2",
            "--after-id", str(page1["next_after_id"]),
        ]),
    )
    assert len(page2["items"]) == 1 and page2["next_after_id"] is None
    assert {i["id"] for i in page1["items"] + page2["items"]} == {created["id"], extra_a["id"], extra_b["id"]}

    # Revoke by prefix.
    revoked = token_cli.cmd_revoke(db, parser.parse_args(["revoke", "--prefix", created["prefix"]]))
    assert revoked["revoked"] == 1
    assert tokens.resolve_token(db, raw) is None

    # Audit trail recorded both actions with no secret material.
    events_log = db.query(SecurityAuditEvent).filter(
        SecurityAuditEvent.event_type.in_(("calendar_token_created", "calendar_token_revoked"))
    ).all()
    assert {e.event_type for e in events_log} == {"calendar_token_created", "calendar_token_revoked"}
    for entry in events_log:
        assert raw not in (entry.metadata_json or "")


# --- Zero-dependency Local MCP Server ----------------------------------------------

def test_mcp_server_protocol_redirect_refusal_and_error_redaction(tmp_path):
    mcp = _load_mcp_module()
    secret = "dcal_super_secret_token_for_test_123456"
    token_file = tmp_path / "cal.token"
    token_file.write_text(secret + "\n", encoding="utf-8")

    received = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def do_GET(self):
            received.append((self.command, self.path, self.headers.get("Authorization")))
            if self.path == "/api/v1/calendar/calendars":
                payload = json.dumps({"items": [{"id": 1, "name": "KCPM"}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(payload)
            elif self.path.startswith("/api/v1/calendar/events/99"):
                self.send_response(302)
                self.send_header("Location", "https://evil.example/steal")
                self.end_headers()
            elif self.path.startswith("/api/v1/calendar/events/500"):
                self.send_response(500)
                self.end_headers()
                self.wfile.write(f"upstream error echoing {secret}".encode())
            else:
                self.send_response(404)
                self.end_headers()

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base_url, loaded_token = mcp.load_config({
            "DIVE_CALENDAR_URL": f"http://127.0.0.1:{port}",
            "DIVE_CALENDAR_TOKEN_FILE": str(token_file),
        })
        assert loaded_token == secret
        client = mcp.CalendarClient(base_url, loaded_token)

        stdin = io.StringIO("\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "list_calendars", "arguments": {}}}),
            json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "get_event", "arguments": {"event_id": 99}}}),
            json.dumps({"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "get_event", "arguments": {"event_id": 500}}}),
        ]) + "\n")
        stdout = io.StringIO()
        assert mcp.serve_stdio(client, stdin=stdin, stdout=stdout) == 0

        lines = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        assert [m["id"] for m in lines] == [1, 2, 3, 4, 5]
        assert lines[0]["result"]["serverInfo"]["name"] == "dive-calendar-mcp"
        tool_names = {t["name"] for t in lines[1]["result"]["tools"]}
        assert {"list_calendars", "search_events", "get_event", "create_event", "update_event"} <= tool_names
        assert lines[2]["result"]["isError"] is False
        assert "KCPM" in lines[2]["result"]["content"][0]["text"]
        # Redirect refused (bearer never forwarded to redirect target).
        assert lines[3]["result"]["isError"] is True
        assert "redirect" in lines[3]["result"]["content"][0]["text"].lower()
        # Token redacted from any error response.
        assert lines[4]["result"]["isError"] is True
        assert secret not in lines[4]["result"]["content"][0]["text"]
        assert "[REDACTED]" in lines[4]["result"]["content"][0]["text"]
        assert received[0] == ("GET", "/api/v1/calendar/calendars", f"Bearer {secret}")
    finally:
        server.shutdown()
        server.server_close()
