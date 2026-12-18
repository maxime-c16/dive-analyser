#!/usr/bin/env python
"""Send due deposit-batch emails ("Récupérer mes plongeons").

One email per (recipient, diver): every due outbox row of that pair (one per
session batch) goes out together, so a diver filmed in four sessions gets one
email listing all their clips, not four. The button signs the recipient in and
claims the clips of exactly those sessions.
Rows are never loaded: a set-based UPDATE leases the pair's due rows with one
stamp, and the email, the claim link and the final status all work from that
stamp in SQL, so a pass stays bounded however large the backlog.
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
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

# Allow direct script invocation from any CWD/container entrypoint.
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import func, or_

from app.config import get_settings
from app.database import SessionLocal
from app.models.deposit_batch import BatchEmailOutbox
from app.models.dive import Dive
from app.models.diver import Diver
from app.models.user_auth import AppUser
from app.services import claim_tokens, club_emails, club_followups, dive_reactions, email_service, session_email

CLAIM_TOKEN_TTL_SECONDS = 7 * 24 * 3600
# While one pass sends a pair's email, its rows stay leased (skipped by other
# passes) for this long (see main).
SEND_LEASE = timedelta(hours=1)
# The email lists this many clips; the count and the claim cover them all.
MAX_LISTED_CLIPS = 50


def _due(now: datetime):
    """Pending, past its own delay, and not leased by a pass still sending it."""
    return (
        BatchEmailOutbox.status == BatchEmailOutbox.STATUS_PENDING,
        BatchEmailOutbox.scheduled_for <= now,
        or_(BatchEmailOutbox.sent_at.is_(None), BatchEmailOutbox.sent_at < now - SEND_LEASE),
    )


@dataclass
class Group:
    """The due sessions of one (recipient, diver) pair, addressed in SQL only.

    ``stamp`` is the lease written on its rows (None in a dry run, where the
    group is simply the pair's due rows).
    """

    user_id: int
    diver_id: int
    now: datetime
    stamp: Optional[datetime] = None

    def rows(self, db):
        query = db.query(BatchEmailOutbox).filter(
            BatchEmailOutbox.user_id == self.user_id,
            BatchEmailOutbox.diver_id == self.diver_id,
        )
        if self.stamp is None:
            return query.filter(*_due(self.now))
        return query.filter(
            BatchEmailOutbox.sent_at == self.stamp,
            BatchEmailOutbox.status == BatchEmailOutbox.STATUS_PENDING,
        )

    def batch_ids(self, db):
        """Subquery of the group's batch ids (never materialized)."""
        return self.rows(db).with_entities(BatchEmailOutbox.batch_id)

    def sessions(self, db) -> int:
        return self.rows(db).count()


def _send_group(db, group: Group, dry_run: bool) -> str:
    """One email for every due batch of one (recipient, diver) pair."""
    settings = get_settings()
    user = db.get(AppUser, group.user_id)
    diver = db.get(Diver, group.diver_id)
    if user is None or diver is None or not user.is_active:
        return "skipped: recipient gone"
    if not email_service.email_enabled(db, user.id):
        return "skipped: opted out"
    pending = db.query(Dive).filter(
        Dive.batch_id.in_(group.batch_ids(db)),
        Dive.diver_id == group.diver_id,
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
        print(f"DRY-RUN to={user.email} diver={group.diver_id} batches={group.sessions(db)} clips={total}")
        db.rollback()
        return "dry-run"
    raw_token = claim_tokens.mint_claim_token(
        db,
        user_id=user.id,
        batch_id=claim_tokens.ALL_BATCHES,
        diver_id=group.diver_id,
        created_by_user_id=depositor_id,
        ttl_seconds=CLAIM_TOKEN_TTL_SECONDS,
        # The lease stamp on these rows: it scopes the link to this email.
        created_at=group.stamp,
    )
    dive_dicts = [
        {
            "dive_code": d.dive_code,
            "height": d.height,
            "dive_datetime": d.dive_datetime.isoformat() if d.dive_datetime else "",
        }
        for d in dives
    ]
    if settings.session_email_enabled:
        # Every session of the email, not only the listed sample of plongeons.
        session_ids = [sid for (sid,) in pending.with_entities(Dive.session_id).distinct()]
        msg = _session_email(db, user, diver, depositor, dives, session_ids, total, app_url, raw_token)
        db.commit()  # the reaction-link token, before the email carries it
        ok, error = email_service.send_message(msg, user.email, mirror=("session", user.id, user.display_name or ""))
        if not ok:
            raise RuntimeError(f"smtp: {error}")
        # The follow-ups (vote, result, ...) start from this delivery.
        try:
            for session_id in sorted(session_ids):
                club_followups.log(db, user.id, "session", session_id)
        except Exception as exc:  # the email went out: never report it as failed
            db.rollback()
            print(f"user={user.id}: follow-up log failed ({type(exc).__name__})")
        return f"sent to {user.email} ({total} clips, {group.sessions(db)} batches)"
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
    ok, error = email_service.send_message(msg, user.email, mirror=("batch", user.id, user.display_name or ""))
    if not ok:
        raise RuntimeError(f"smtp: {error}")
    return f"sent to {user.email} ({total} clips, {group.sessions(db)} batches)"


def _session_email(db, user, diver, depositor, dives, session_ids, total, app_url, raw_token):
    """Session recap for one recipient (see services/session_email.py)."""
    digest = session_email.build(db, user, session_ids)
    shown = dives[: email_service.MAX_THUMBNAILS]
    others = [o.dive for o in digest.others]
    if digest.moment and digest.moment.dive not in others:
        others.append(digest.moment.dive)
    posters = email_service.posters_for_dives(db, shown) + email_service.posters_for_dives(db, others, limit=len(others))

    def item(other):
        return {"id": other.dive.id, "dive_code": other.dive.dive_code,
                "height": other.dive.height, "diver_name": other.diver_name}

    return club_emails.render_session_email(
        recipient_name=user.display_name or user.email.split("@")[0],
        diver_name=diver.display_name,
        depositor_name=depositor.display_name if depositor else None,
        session_label=session_email.sessions_label(digest.session_dates),
        session_day=digest.session_dates[-1].day if len(digest.session_dates) == 1 else 0,
        divers=digest.divers,
        total=digest.total,
        own=[{"id": d.id, "dive_code": d.dive_code, "height": d.height, "performance": d.performance} for d in shown],
        own_total=total,
        others=[item(o) for o in digest.others],
        moment={**item(digest.moment), "headline": digest.moment_headline, "kind": digest.moment_kind}
        if digest.moment else None,
        claim_url=f"{app_url}/claim#t={raw_token}",
        react_url=f"{app_url}/react#t={dive_reactions.mint_email_token(db, user.id)}",
        settings_url=f"{app_url}/account",
        photos={int(cid.rpartition("-")[2]): data for cid, data, _subtype in posters},
    )


def _finish(db, group: Group, values: dict) -> None:
    """Settle the leased rows still pending (an ingest that re-held one wins)."""
    group.rows(db).update(values, synchronize_session=False)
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
            group = Group(user_id=user_id, diver_id=diver_id, now=now)
            try:
                if args.dry_run:
                    # A dry run never changes a row, skips included.
                    outcome = _send_group(db, group, True)
                    db.rollback()
                    if outcome != "dry-run":
                        print(f"{label}: {outcome}")
                    continue
                # Lease every still-due row of the pair in one set-based
                # UPDATE (nothing loaded): stamp sent_at, status stays pending,
                # and commit. Rows re-held or skipped since listing no longer
                # match; an overlapping pass skips leased rows while SMTP runs
                # (no transaction is held across the network: production kills
                # idle-in-transaction sessions after 30 s). The stamp becomes
                # the claim token's created_at, scoping the link to exactly
                # these sessions. A crash retries once the lease expires.
                stamp = datetime.utcnow()
                leased = group.rows(db).update(
                    {BatchEmailOutbox.sent_at: stamp}, synchronize_session=False
                )
                db.commit()
                if not leased:
                    print(f"{label}: skipped: no longer pending")
                    continue
                group.stamp = stamp
                outcome = _send_group(db, group, False)
                if outcome.startswith("skipped: APP_PUBLIC_URL"):
                    # Configuration gap: retry on a later pass once fixed.
                    db.rollback()
                    _finish(db, group, {BatchEmailOutbox.sent_at: None})
                    print(f"{label}: {outcome}")
                    continue
                # Terminal skips (opt-out, gone, nothing left to claim) are not
                # errors, and retrying would never help.
                # sent_at keeps the lease stamp: the link's scope matches on it.
                _finish(db, group, {
                    BatchEmailOutbox.status: BatchEmailOutbox.STATUS_SENT,
                    BatchEmailOutbox.error: None if outcome.startswith("sent to") else outcome,
                })
                print(f"{label} sessions={leased}: {outcome}")
            except Exception as exc:
                db.rollback()
                error = f"{type(exc).__name__}: {str(exc)[:300]}"
                if group.stamp is not None:
                    _finish(db, group, {
                        BatchEmailOutbox.status: BatchEmailOutbox.STATUS_FAILED,
                        BatchEmailOutbox.error: error,
                    })
                print(f"{label}: FAILED {error}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
