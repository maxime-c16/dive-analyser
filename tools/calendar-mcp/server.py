#!/usr/bin/env python3
"""Zero-dependency MCP stdio server for the Dive Analyzer calendar API.

Environment:
    DIVE_CALENDAR_URL         Base URL of Dive Analyzer, e.g. https://dive.example.com
                              or http://127.0.0.1:6090 (local on deb-serv)
    DIVE_CALENDAR_TOKEN_FILE  Path to a 0600 file containing the dcal_... token (preferred)
    DIVE_CALENDAR_TOKEN       Raw dcal_... token (alternative to TOKEN_FILE)

Run:
    python3 tools/calendar-mcp/server.py           # MCP stdio server
    python3 tools/calendar-mcp/server.py --check   # Verify connectivity & token
"""
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

SERVER_NAME = "dive-calendar-mcp"
SERVER_VERSION = "1.0.0"
DEFAULT_PROTOCOL_VERSION = "2024-11-05"
REQUEST_TIMEOUT_SECONDS = 15
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class CalendarApiError(RuntimeError):
    """Sanitized error surfaced to MCP callers (never contains the bearer token)."""


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so Authorization headers can never cross origins."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # pragma: no cover - via http_error_*
        raise CalendarApiError(f"Refusing HTTP {code} redirect while sending bearer credentials")

    def http_error_301(self, req, fp, code, msg, headers):
        raise CalendarApiError(f"Refusing HTTP {code} redirect while sending bearer credentials")

    http_error_302 = http_error_303 = http_error_307 = http_error_308 = http_error_301


def load_config(env: Optional[Dict[str, str]] = None) -> tuple[str, str]:
    source = os.environ if env is None else env
    base_url = (source.get("DIVE_CALENDAR_URL") or "").strip().rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise CalendarApiError("DIVE_CALENDAR_URL must start with http:// or https://")
    token_file = (source.get("DIVE_CALENDAR_TOKEN_FILE") or "").strip()
    token = ""
    if token_file:
        path = Path(token_file).expanduser()
        if not path.is_file():
            raise CalendarApiError(f"DIVE_CALENDAR_TOKEN_FILE not found: {path}")
        token = path.read_text(encoding="utf-8").strip()
    else:
        token = (source.get("DIVE_CALENDAR_TOKEN") or "").strip()
    if not token:
        raise CalendarApiError("Set DIVE_CALENDAR_TOKEN_FILE or DIVE_CALENDAR_TOKEN")
    return base_url, token


class CalendarClient:
    def __init__(self, base_url: str, token: str, timeout: int = REQUEST_TIMEOUT_SECONDS):
        self.base_url = base_url.rstrip("/")
        self._token = token
        self.timeout = timeout
        self._opener = urllib.request.build_opener(_NoRedirectHandler())

    def _sanitize(self, text: str) -> str:
        return text.replace(self._token, "[REDACTED]") if self._token else text

    def request(
        self,
        method: str,
        path: str,
        *,
        params: Optional[Dict[str, Any]] = None,
        body: Optional[Dict[str, Any]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> Any:
        url = f"{self.base_url}/api/v1/calendar{path}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url = f"{url}?{urllib.parse.urlencode(clean)}"
        data = None
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "User-Agent": f"{SERVER_NAME}/{SERVER_VERSION}",
        }
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if extra_headers:
            headers.update(extra_headers)
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                raw = resp.read(MAX_RESPONSE_BYTES + 1)
                if len(raw) > MAX_RESPONSE_BYTES:
                    raise CalendarApiError("API response exceeded maximum allowed size")
                if not raw:
                    return {}
                return json.loads(raw.decode("utf-8"))
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read(8192).decode("utf-8", errors="replace")
            except Exception:
                pass
            detail = self._sanitize(err_body.strip() or exc.reason or "HTTP error")
            raise CalendarApiError(f"HTTP {exc.code}: {detail}") from None
        except urllib.error.URLError as exc:
            raise CalendarApiError(f"Connection error: {self._sanitize(str(exc.reason))}") from None


WHEN_SCHEMA = {
    "type": "object",
    "description": "Event timing. For all-day events set all_day=true with start_date and exclusive end_date (YYYY-MM-DD). For timed events set all_day=false with naive local ISO datetimes start_local and end_local (YYYY-MM-DDTHH:MM).",
    "properties": {
        "all_day": {"type": "boolean"},
        "start_date": {"type": "string"},
        "end_date": {"type": "string"},
        "start_local": {"type": "string"},
        "end_local": {"type": "string"},
    },
}

RESOURCE_SCHEMA = {
    "type": "object",
    "required": ["kind", "label"],
    "properties": {
        "kind": {
            "type": "string",
            "enum": ["official_info", "registration", "dive_sheets", "results", "club_chat", "rules", "other"],
        },
        "label": {"type": "string"},
        "url": {"type": ["string", "null"]},
        "restricted_to_club": {"type": "boolean"},
        "deadline_kind": {"type": ["string", "null"], "enum": ["club_cutoff", "official_entry", "dive_sheet", None]},
        "due_at": {"type": ["string", "null"], "description": "Optional ISO-8601 deadline timestamp"},
        "edition_label": {"type": ["string", "null"]},
        "verified": {"type": "boolean", "description": "Set true when confirmed from an official source (e.g. invitation PDF)"},
    },
}

ITINERARY_SCHEMA = {
    "type": "object",
    "required": ["local_date"],
    "properties": {
        "local_date": {"type": "string", "description": "YYYY-MM-DD"},
        "start_time": {"type": ["string", "null"], "description": "HH:MM"},
        "end_time": {"type": ["string", "null"], "description": "HH:MM"},
        "venue_name": {"type": ["string", "null"]},
        "label": {"type": ["string", "null"]},
    },
}

TOOLS: List[Dict[str, Any]] = [
    {
        "name": "list_calendars",
        "description": "List calendars visible to your account, including club/group IDs, can_publish flags, and allowed audiences.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "search_events",
        "description": "Search visible calendar events by title or venue name, event type, calendar ID, or status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "q": {"type": "string", "description": "Case-insensitive substring matching title or venue_name"},
                "event_type": {"type": "string", "enum": ["training", "camp", "outing", "competition", "other"]},
                "calendar_id": {"type": "integer", "minimum": 1},
                "status": {"type": "string", "enum": ["draft", "published", "cancelled"]},
                "after_id": {"type": "integer", "minimum": 0},
                "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_occurrences",
        "description": "List calendar occurrences overlapping [from_iso, to_iso) (window at most 100 days).",
        "inputSchema": {
            "type": "object",
            "required": ["from_iso", "to_iso"],
            "properties": {
                "from_iso": {"type": "string", "description": "ISO-8601 UTC start, e.g. 2027-03-01T00:00:00Z"},
                "to_iso": {"type": "string", "description": "ISO-8601 UTC end, e.g. 2027-04-01T00:00:00Z"},
                "calendar_id": {"type": "integer", "minimum": 1},
                "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                "cursor": {"type": "string"},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "get_event",
        "description": "Fetch full details of one calendar event by ID (including version, description, venue, occurrences, itinerary, and resources). Call before update_event to read expected_version.",
        "inputSchema": {
            "type": "object",
            "required": ["event_id"],
            "properties": {"event_id": {"type": "integer", "minimum": 1}},
            "additionalProperties": False,
        },
    },
    {
        "name": "create_event",
        "description": "Create a new calendar event. Supports full resources list and itinerary blocks.",
        "inputSchema": {
            "type": "object",
            "required": ["title", "when"],
            "properties": {
                "calendar_id": {"type": ["integer", "null"], "minimum": 1},
                "event_type": {"type": "string", "enum": ["training", "camp", "outing", "competition", "other"]},
                "audience": {"type": "string", "enum": ["group", "club", "community", "invited"]},
                "status": {"type": "string", "enum": ["draft", "published"]},
                "title": {"type": "string"},
                "description": {"type": "string"},
                "venue_name": {"type": ["string", "null"]},
                "venue_address": {"type": ["string", "null"]},
                "map_url": {"type": ["string", "null"]},
                "timezone": {"type": "string"},
                "when": WHEN_SCHEMA,
                "itinerary": {"type": "array", "items": ITINERARY_SCHEMA, "maxItems": 20},
                "resources": {"type": "array", "items": RESOURCE_SCHEMA, "maxItems": 20},
                "idempotency_key": {"type": "string", "maxLength": 80},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "update_event",
        "description": "Update an existing calendar event with optimistic concurrency (expected_version from get_event). Omit fields you do not want to change. Passing resources replaces the event's full resource list declaratively.",
        "inputSchema": {
            "type": "object",
            "required": ["event_id", "expected_version"],
            "properties": {
                "event_id": {"type": "integer", "minimum": 1},
                "expected_version": {"type": "integer", "minimum": 1},
                "title": {"type": "string"},
                "description": {"type": "string"},
                "venue_name": {"type": ["string", "null"]},
                "venue_address": {"type": ["string", "null"]},
                "map_url": {"type": ["string", "null"]},
                "audience": {"type": "string", "enum": ["group", "club", "community", "invited"]},
                "event_type": {"type": "string", "enum": ["training", "camp", "outing", "competition", "other"]},
                "status": {"type": "string", "enum": ["published"]},
                "when": WHEN_SCHEMA,
                "itinerary": {"type": "array", "items": ITINERARY_SCHEMA, "maxItems": 20},
                "resources": {"type": "array", "items": RESOURCE_SCHEMA, "maxItems": 20},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "update_occurrence",
        "description": "Update a single occurrence's timing or venue_name with optimistic concurrency (expected_version).",
        "inputSchema": {
            "type": "object",
            "required": ["occurrence_id", "expected_version"],
            "properties": {
                "occurrence_id": {"type": "integer", "minimum": 1},
                "expected_version": {"type": "integer", "minimum": 1},
                "when": WHEN_SCHEMA,
                "venue_name": {"type": ["string", "null"]},
            },
            "additionalProperties": False,
        },
    },
]


def _require_int(args: Dict[str, Any], key: str) -> int:
    value = args.get(key)
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise CalendarApiError(f"'{key}' must be a positive integer")
    return value


def dispatch_tool(client: CalendarClient, name: str, args: Optional[Dict[str, Any]]) -> Any:
    args = args or {}
    if name == "list_calendars":
        return client.request("GET", "/calendars")
    if name == "search_events":
        params = {k: args[k] for k in ("q", "event_type", "calendar_id", "status", "after_id", "limit") if k in args}
        return client.request("GET", "/events", params=params)
    if name == "list_occurrences":
        if not args.get("from_iso") or not args.get("to_iso"):
            raise CalendarApiError("'from_iso' and 'to_iso' are required")
        params = {"from": args["from_iso"], "to": args["to_iso"]}
        for k in ("calendar_id", "limit", "cursor"):
            if k in args:
                params[k] = args[k]
        return client.request("GET", "/occurrences", params=params)
    if name == "get_event":
        event_id = _require_int(args, "event_id")
        return client.request("GET", f"/events/{event_id}")
    if name == "create_event":
        payload = {k: v for k, v in args.items() if k != "idempotency_key"}
        extra = {"Idempotency-Key": str(args["idempotency_key"])} if args.get("idempotency_key") else None
        return client.request("POST", "/events", body=payload, extra_headers=extra)
    if name == "update_event":
        event_id = _require_int(args, "event_id")
        payload = {k: v for k, v in args.items() if k != "event_id"}
        return client.request("PATCH", f"/events/{event_id}", body=payload)
    if name == "update_occurrence":
        occ_id = _require_int(args, "occurrence_id")
        payload = {k: v for k, v in args.items() if k != "occurrence_id"}
        return client.request("PATCH", f"/occurrences/{occ_id}", body=payload)
    raise CalendarApiError(f"Unknown tool: {name}")


def handle_rpc(message: Dict[str, Any], client: CalendarClient) -> Optional[Dict[str, Any]]:
    msg_id = message.get("id")
    method = message.get("method")
    params = message.get("params") or {}

    if method == "notifications/initialized" or msg_id is None:
        return None
    if method == "initialize":
        proto = params.get("protocolVersion") or DEFAULT_PROTOCOL_VERSION
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": proto,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        tool_name = params.get("name")
        tool_args = params.get("arguments")
        try:
            result = dispatch_tool(client, str(tool_name or ""), tool_args)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result, indent=2, ensure_ascii=False)}],
                    "isError": False,
                },
            }
        except CalendarApiError as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            }
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def serve_stdio(client: CalendarClient, stdin=None, stdout=None) -> int:
    in_stream = sys.stdin if stdin is None else stdin
    out_stream = sys.stdout if stdout is None else stdout
    for line in in_stream:
        raw = line.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
            out_stream.write(json.dumps(resp) + "\n")
            out_stream.flush()
            continue
        resp = handle_rpc(msg, client)
        if resp is not None:
            out_stream.write(json.dumps(resp, ensure_ascii=False) + "\n")
            out_stream.flush()
    return 0


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="MCP stdio server for Dive Analyzer calendar API")
    parser.add_argument("--check", action="store_true", help="Verify server URL and token, then exit")
    args = parser.parse_args(argv)
    try:
        base_url, token = load_config()
        client = CalendarClient(base_url, token)
        if args.check:
            data = client.request("GET", "/calendars")
            print(json.dumps({"ok": True, "url": base_url, "calendars": len(data.get("items", []))}, indent=2))
            return 0
    except CalendarApiError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return serve_stdio(client)


if __name__ == "__main__":
    raise SystemExit(main())
