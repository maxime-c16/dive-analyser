#!/usr/bin/env python
"""Send due deposit-batch emails ("Récupérer mes plongeons").

One email per (recipient, diver): every due outbox row of that pair (one per
session batch) goes out together, so a diver filmed in four sessions gets one
email listing all their clips, not four (up to MAX_SESSIONS_PER_EMAIL sessions
per email). The button signs the recipient in and claims the clips of exactly
those sessions.
Run from cron on the app host (see ops/send-batch-emails.sh); safe to run
often — rows flip pending->sent/failed exactly once per process pass.

Skips (rows stay pending for the next pass): email not configured
(SMTP_HOST empty) or APP_PUBLIC_URL missing. Terminal skips (marked sent):
recipient opted out or gone, or no pending clip left (nothing to claim).

Usage (inside the backend container, or any host with DATABASE_URL):
    python scripts/send_batch_emails.py [--limit 20] [--dry-run]
"""

import argparse
import os
import sys
from datetime import datetime, timedelta

# Allow direct script invocation from any CWD/container entrypoint.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import func, or_

from app.config import get_settings
from app.database import SessionLocal
from app.models.deposit_batch import BatchEmailOutbox
from app.models.dive import Dive
from app.models.diver import Diver
from app.models.user_auth import AppUser
from app.services import claim_tokens, email_service

CLAIM_TOKEN_TTL_SECONDS = 7 * 24 * 3600
# While one pass sends a pair's email, its rows stay leased (skipped by other
# passes) for this long (see main).
SEND_LEASE = timedelta(hours=1)
# The email lists this many clips; the count and the claim cover them all.
MAX_LISTED_CLIPS = 50
# One email covers at most this many sessions (outbox rows) of a pair, so a
# pass never loads an unbounded backlog. Any rest is still due and goes out in
# the next email, with its own link scoped to its own sessions.
MAX_SESSIONS_PER_EMAIL = 100


def _send_group(db, rows: list[BatchEmailOutbox], dry_run: bool) -> str:
    """One email for every due batch of one (recipient, diver) pair."""
    settings = get_settings()
    first = rows[0]
    user = db.get(AppUser, first.user_id)
    diver = db.get(Diver, first.diver_id)
    if user is None or diver is None or not user.is_active:
        return "skipped: recipient gone"
    if not email_service.email_enabled(db, user.id):
        return "skipped: opted out"
    pending = db.query(Dive).filter(
        Dive.batch_id.in_(sorted({row.batch_id for row in rows})),
        Dive.diver_id == first.diver_id,
        Dive.accepted_at.is_(None),
    )
    total = pending.with_entities(func.count(Dive.id)).scalar() or 0
    if not total:
        return "skipped: nothing pending"
    dives = (
        pending.order_by(Dive.dive_datetime.desc(), Dive.id.desc())
        .limit(MAX_LISTED_CLIPS)
        .all()
    )
    depositor_id = dives[0].deposited_by_user_id
    depositor = db.get(AppUser, depositor_id) if depositor_id else None
    from app.models.deposit_batch import EvaluatorNote

    first_note = (
        db.query(EvaluatorNote)
        .filter(EvaluatorNote.dive_id.in_([d.id for d in dives]))
        .order_by(EvaluatorNote.id.asc())
        .first()
    )
    note = first_note.comment if first_note else None
    app_url = settings.app_public_url.strip().rstrip("/")
    if not app_url:
        return "skipped: APP_PUBLIC_URL missing"
    if dry_run:
        print(f"DRY-RUN to={user.email} diver={first.diver_id} batches={len(rows)} clips={total}")
        db.rollback()
        return "dry-run"
    raw_token = claim_tokens.mint_claim_token(
        db,
        user_id=user.id,
        batch_id=claim_tokens.ALL_BATCHES,
        diver_id=first.diver_id,
        created_by_user_id=depositor_id,
        ttl_seconds=CLAIM_TOKEN_TTL_SECONDS,
        # The lease stamp on these rows: it scopes the link to this email.
        created_at=first.sent_at,
    )
    dive_dicts = [
        {
            "dive_code": d.dive_code,
            "height": d.height,
            "dive_datetime": d.dive_datetime.isoformat() if d.dive_datetime else "",
        }
        for d in dives
    ]
    msg = email_service.render_batch_email(
        recipient_name=user.display_name or user.email.split("@")[0],
        diver_name=diver.display_name,
        depositor_name=depositor.display_name if depositor else None,
        dives=dive_dicts,
        total=total,
        evaluator_note=note,
        claim_url=f"{app_url}/claim#t={raw_token}",
        library_url=f"{app_url}/dives",
        settings_url=f"{app_url}/account",
        posters=email_service.posters_for_dives(db, dives),
    )
    ok, error = email_service.send_message(msg, user.email)
    if not ok:
        raise RuntimeError(f"smtp: {error}")
    return f"sent to {user.email} ({total} clips, {len(rows)} batches)"


def _due(now: datetime):
    """Pending, past its own delay, and not leased by a pass still sending it."""
    return (
        BatchEmailOutbox.status == BatchEmailOutbox.STATUS_PENDING,
        BatchEmailOutbox.scheduled_for <= now,
        or_(BatchEmailOutbox.sent_at.is_(None), BatchEmailOutbox.sent_at < now - SEND_LEASE),
    )


def _claim_group(db, user_id: int, diver_id: int, now: datetime) -> list[BatchEmailOutbox]:
    """Lock every still-due row of the pair; rows re-held or skipped meanwhile drop out.

    Only rows whose own ``scheduled_for`` has passed are taken, so a session
    still inside its delay waits for a later email. At most
    MAX_SESSIONS_PER_EMAIL rows, oldest first; the rest stay due.
    """
    return (
        db.query(BatchEmailOutbox)
        .filter(
            BatchEmailOutbox.user_id == user_id,
            BatchEmailOutbox.diver_id == diver_id,
            *_due(now),
        )
        .order_by(BatchEmailOutbox.id.asc())
        .limit(MAX_SESSIONS_PER_EMAIL)
        .with_for_update()
        .all()
    )


def _finish(db, ids: list[int], values: dict) -> None:
    """Settle leased rows that are still pending (an ingest that re-held one wins)."""
    db.query(BatchEmailOutbox).filter(
        BatchEmailOutbox.id.in_(ids),
        BatchEmailOutbox.status == BatchEmailOutbox.STATUS_PENDING,
    ).update(values, synchronize_session=False)
    db.commit()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=20, help="emails (recipient + diver pairs) per pass")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not email_service.is_email_configured() and not args.dry_run:
        print("email not configured (SMTP_HOST empty); nothing to do")
        return 0
    db = SessionLocal()
    try:
        now = datetime.utcnow()
        pairs = (
            db.query(BatchEmailOutbox.user_id, BatchEmailOutbox.diver_id)
            .filter(*_due(now))
            .group_by(BatchEmailOutbox.user_id, BatchEmailOutbox.diver_id)
            .order_by(func.min(BatchEmailOutbox.scheduled_for).asc())
            .limit(max(1, args.limit))
            .all()
        )
        db.rollback()
        print(f"{len(pairs)} due batch email(s)")
        for user_id, diver_id in pairs:
            label = f"user={user_id} diver={diver_id}"
            ids: list[int] = []
            try:
                # Claim under a short row lock and re-check each row is still
                # pending: an ingest that re-held it (or an admin who skipped
                # it) after we listed it wins.
                rows = _claim_group(db, user_id, diver_id, now)
                if not rows:
                    db.rollback()
                    print(f"{label}: skipped: no longer pending")
                    continue
                ids = [row.id for row in rows]
                label = f"{label} batches={','.join(row.batch_id for row in rows)}"
                if args.dry_run:
                    # A dry run never changes a row, skips included.
                    outcome = _send_group(db, rows, True)
                    db.rollback()
                    if outcome != "dry-run":
                        print(f"{label}: {outcome}")
                    continue
                # Lease: stamp the rows' sent_at (status stays pending) and
                # commit, so an overlapping run skips them while SMTP runs (no
                # transaction is held across the network: production kills
                # idle-in-transaction sessions after 30 s). The same stamp
                # becomes the claim token's created_at, scoping the link to
                # exactly these sessions. A crash retries once the lease expires.
                stamp = datetime.utcnow()
                for row in rows:
                    row.sent_at = stamp
                db.commit()
                outcome = _send_group(db, rows, False)
                if outcome.startswith("skipped: APP_PUBLIC_URL"):
                    # Configuration gap: retry on a later pass once fixed.
                    db.rollback()
                    _finish(db, ids, {BatchEmailOutbox.sent_at: None})
                    print(f"{label}: {outcome}")
                    continue
                # Terminal skips (opt-out, gone, nothing left to claim) are not
                # errors, and retrying would never help.
                # sent_at keeps the lease stamp: the link's scope matches on it.
                _finish(db, ids, {
                    BatchEmailOutbox.status: BatchEmailOutbox.STATUS_SENT,
                    BatchEmailOutbox.error: None if outcome.startswith("sent to") else outcome,
                })
                print(f"{label}: {outcome}")
            except Exception as exc:
                db.rollback()
                error = f"{type(exc).__name__}: {str(exc)[:300]}"
                if ids:
                    _finish(db, ids, {
                        BatchEmailOutbox.status: BatchEmailOutbox.STATUS_FAILED,
                        BatchEmailOutbox.error: error,
                    })
                print(f"{label}: FAILED {error}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
