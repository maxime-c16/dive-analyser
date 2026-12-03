#!/usr/bin/env python
"""Server-local operator CLI for scoped calendar API tokens (MCP / CLI / bots).

Run inside the backend container (or any host with DATABASE_URL):

    python scripts/manage_calendar_tokens.py create --email user@example.com --name "t3-mcp" --scope calendar:write --token-file /tmp/calendar.token
    python scripts/manage_calendar_tokens.py list [--email user@example.com] [--include-revoked] [--after-id ID] [--limit N]
    python scripts/manage_calendar_tokens.py revoke --id 1
    python scripts/manage_calendar_tokens.py revoke --prefix dcal_abcdef1
    python scripts/manage_calendar_tokens.py revoke --email user@example.com --all

Security contract:
- Stores ONLY the SHA-256 hex of the raw token; plaintext is written once to
  ``--token-file`` (mode 0600, refuses to overwrite) or printed when ``--stdout``
  is explicitly passed.
- Tokens are accepted ONLY on ``/api/v1/calendar/*`` routes (never admin or
  non-calendar endpoints) and inherit the user's live ``calendar_access`` rights.
- Every create/revoke writes a ``security_audit_log`` entry with no secrets.
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta
from typing import Optional

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app.models  # noqa: E402,F401
from app.models.calendar import CALENDAR_TOKEN_SCOPES, CalendarApiToken  # noqa: E402
from app.models.security_audit_log import SecurityAuditEvent  # noqa: E402
from app.models.user_auth import AppUser  # noqa: E402
from app.services import calendar_tokens  # noqa: E402


def _audit(db, action: str, target_user_id: Optional[int], metadata: dict) -> None:
    db.add(
        SecurityAuditEvent(
            event_type=action,
            actor_context="operator-cli",
            target_user_id=target_user_id,
            metadata_json=json.dumps(metadata),
        )
    )


def _find_user(db, email: str) -> AppUser:
    user = db.query(AppUser).filter(AppUser.email == email.strip().lower()).one_or_none()
    if user is None:
        raise SystemExit(f"user not found: {email}")
    return user


def _iso(value: Optional[datetime]) -> Optional[str]:
    return value.isoformat() + "Z" if value else None


def cmd_create(db, args) -> dict:
    if not calendar_tokens.tokens_schema_ready(db):
        raise SystemExit("calendar_api_tokens table is not installed (apply backend/migrations/add_calendar_api_tokens.sql)")
    if not args.token_file and not args.stdout:
        raise SystemExit("specify --token-file PATH (recommended) or --stdout")
    if args.token_file and os.path.exists(args.token_file):
        raise SystemExit(f"refusing to overwrite {args.token_file}")
    user = _find_user(db, args.email)
    expires_at = None
    if args.expires_days is not None:
        if args.expires_days <= 0:
            raise SystemExit("--expires-days must be positive")
        expires_at = datetime.utcnow() + timedelta(days=args.expires_days)
    try:
        raw, row = calendar_tokens.create_token(
            db,
            user_id=user.id,
            name=args.name,
            scope=args.scope,
            expires_at=expires_at,
        )
    except ValueError as exc:
        raise SystemExit(str(exc))
    _audit(
        db,
        "calendar_token_created",
        user.id,
        {"token_id": row.id, "prefix": row.token_prefix, "name": row.name, "scope": row.scope},
    )
    if args.token_file:
        fd = os.open(args.token_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w") as handle:
                handle.write(raw + "\n")
        except Exception:
            db.rollback()
            raise
    db.commit()
    out = {
        "id": row.id,
        "user_id": user.id,
        "email": user.email,
        "name": row.name,
        "prefix": row.token_prefix,
        "scope": row.scope,
        "expires_at": _iso(row.expires_at),
    }
    if args.token_file:
        out["token_file"] = args.token_file
    if args.stdout:
        out["token"] = raw
    return out


def cmd_list(db, args) -> dict:
    if not calendar_tokens.tokens_schema_ready(db):
        raise SystemExit("calendar_api_tokens table is not installed")
    if args.limit < 1 or args.limit > 200 or args.after_id < 0:
        raise SystemExit("--limit must be 1..200 and --after-id must be >= 0")
    query = db.query(CalendarApiToken, AppUser).join(AppUser, AppUser.id == CalendarApiToken.user_id)
    if args.email:
        user = _find_user(db, args.email)
        query = query.filter(CalendarApiToken.user_id == user.id)
    if not args.include_revoked:
        query = query.filter(CalendarApiToken.revoked_at.is_(None))
    if args.after_id:
        query = query.filter(CalendarApiToken.id > args.after_id)
    rows = query.order_by(CalendarApiToken.id).limit(args.limit + 1).all()
    more = len(rows) > args.limit
    page = rows[: args.limit]
    return {
        "items": [
            {
                "id": t.id,
                "user_id": u.id,
                "email": u.email,
                "name": t.name,
                "prefix": t.token_prefix,
                "scope": t.scope,
                "created_at": _iso(t.created_at),
                "expires_at": _iso(t.expires_at),
                "last_used_at": _iso(t.last_used_at),
                "revoked_at": _iso(t.revoked_at),
            }
            for t, u in page
        ],
        "next_after_id": page[-1][0].id if more else None,
    }


def cmd_revoke(db, args) -> dict:
    if not calendar_tokens.tokens_schema_ready(db):
        raise SystemExit("calendar_api_tokens table is not installed")
    if args.id is not None:
        row = calendar_tokens.revoke_token(db, args.id)
        if row is None:
            raise SystemExit(f"token id {args.id} not found")
        _audit(db, "calendar_token_revoked", row.user_id, {"token_id": row.id, "prefix": row.token_prefix})
        db.commit()
        return {"revoked": 1, "ids": [row.id]}
    if args.prefix:
        matches = (
            db.query(CalendarApiToken)
            .filter(CalendarApiToken.token_prefix == args.prefix, CalendarApiToken.revoked_at.is_(None))
            .order_by(CalendarApiToken.id)
            .limit(2)
            .all()
        )
        if len(matches) != 1:
            raise SystemExit(f"expected 1 active token with prefix {args.prefix!r}, found {len(matches)}")
        row = calendar_tokens.revoke_token(db, matches[0].id)
        _audit(db, "calendar_token_revoked", row.user_id, {"token_id": row.id, "prefix": row.token_prefix})
        db.commit()
        return {"revoked": 1, "ids": [row.id]}
    if args.email and args.all:
        user = _find_user(db, args.email)
        count = calendar_tokens.revoke_user_tokens(db, user.id)
        _audit(db, "calendar_token_revoked", user.id, {"revoked_all": True, "count": count})
        db.commit()
        return {"revoked": count, "user_id": user.id}
    raise SystemExit("specify --id ID, --prefix PREFIX, or --email EMAIL --all")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("create")
    c.add_argument("--email", required=True)
    c.add_argument("--name", required=True)
    c.add_argument("--scope", choices=CALENDAR_TOKEN_SCOPES, default="calendar:write")
    c.add_argument("--expires-days", type=int, default=None)
    c.add_argument("--token-file", default=None)
    c.add_argument("--stdout", action="store_true")
    ls = sub.add_parser("list")
    ls.add_argument("--email", default=None)
    ls.add_argument("--include-revoked", action="store_true")
    ls.add_argument("--after-id", type=int, default=0)
    ls.add_argument("--limit", type=int, default=200)
    rv = sub.add_parser("revoke")
    rv.add_argument("--id", type=int, default=None)
    rv.add_argument("--prefix", default=None)
    rv.add_argument("--email", default=None)
    rv.add_argument("--all", action="store_true")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    from app.database import SessionLocal

    db = SessionLocal()
    try:
        if args.command == "create":
            result = cmd_create(db, args)
        elif args.command == "list":
            result = cmd_list(db, args)
        else:
            result = cmd_revoke(db, args)
    finally:
        db.close()
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
