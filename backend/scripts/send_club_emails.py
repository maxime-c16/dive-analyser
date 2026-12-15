#!/usr/bin/env python
"""Send the club follow-up emails that are due (see app/services/club_followups.py).

Reactions received, the vote for the plongeon du jour and its result, the
next session, and "the same plongeon some months apart". At most one per
person per pass and per 20 hours. Off unless SESSION_EMAIL_ENABLED is on.
Run from cron next to send_batch_emails.py (see ops/send-batch-emails.sh);
safe to run often: each (person, kind, subject) is logged before it is sent.

Usage (inside the backend container, or any host with DATABASE_URL):
    python scripts/send_club_emails.py [--limit 20] [--dry-run] [--only-user ID]
"""

import argparse
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy.exc import IntegrityError

from app.config import get_settings
from app.database import SessionLocal
from app.models.dive_social import ClubEmailLog
from app.models.user_auth import AppUser
from app.services import club_followups, email_service


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=20, help="emails per pass")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--only-user", type=int, default=None, help="consider this account only")
    args = parser.parse_args()
    settings = get_settings()
    if not settings.session_email_enabled:
        print("club emails are off (SESSION_EMAIL_ENABLED); nothing to do")
        return 0
    if not email_service.is_email_configured() and not args.dry_run:
        print("email not configured (SMTP_HOST empty); nothing to do")
        return 0
    app_url = settings.app_public_url.strip().rstrip("/")
    if not app_url:
        print("APP_PUBLIC_URL missing; nothing to do")
        return 0
    db = SessionLocal()
    sent = 0
    try:
        now = datetime.utcnow()
        user_ids = [args.only_user] if args.only_user else club_followups.recipients(db, now)
        db.rollback()
        for user_id in user_ids:
            if sent >= max(1, args.limit):
                break
            user = db.get(AppUser, user_id)
            if user is None:
                continue
            due = club_followups.due_for(db, user, now, app_url)
            if due is None:
                db.rollback()
                continue
            label = f"user={user_id} {due.kind} ref={due.ref}"
            if args.dry_run:
                db.rollback()
                print(f"DRY-RUN {label}: {due.message['Subject']}")
                continue
            # Logged first: an overlapping pass sees it and a crash never sends twice.
            try:
                db.add(ClubEmailLog(user_id=user_id, kind=due.kind, ref=due.ref, sent_at=now))
                db.commit()
            except IntegrityError:
                db.rollback()
                continue
            ok, error = email_service.send_message(due.message, user.email)
            if ok:
                sent += 1
                print(f"{label}: sent")
            else:
                db.query(ClubEmailLog).filter_by(user_id=user_id, kind=due.kind, ref=due.ref).delete()
                db.commit()
                print(f"{label}: FAILED smtp: {error}")
        print(f"{sent} club email(s) sent")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
