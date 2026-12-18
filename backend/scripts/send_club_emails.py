#!/usr/bin/env python
"""Send the club follow-up emails that are due (see app/services/club_followups.py).

Reactions received, the vote for the plongeon du jour and its result, the
next session, and "the same plongeon some months apart". At most one per
person per pass and per 20 hours. Off unless SESSION_EMAIL_ENABLED is on;
WEEKLY_EMAIL_ENABLED alone sends only the Monday "Ta semaine" email.
Run from cron next to send_batch_emails.py (see ops/send-batch-emails.sh);
safe to run often: each (person, kind, subject) is logged before it is sent.

Usage (inside the backend container, or any host with DATABASE_URL):
    python scripts/send_club_emails.py [--limit 20] [--dry-run] [--only-user ID]
    python scripts/send_club_emails.py --preview-to ADMIN_ID [--limit 20]

--preview-to sends each email due now to that administrator instead, even
while club emails are off. Nothing is logged and the one-tap links are rolled
back, so they open as expired: members get nothing and nobody acts for them.
"""

import argparse
import os
import sys
from datetime import datetime
from email.message import EmailMessage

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
    parser.add_argument("--preview-to", type=int, default=None, metavar="ADMIN_ID",
                        help="send the due emails to this administrator only (nothing logged)")
    args = parser.parse_args()
    settings = get_settings()
    if args.preview_to is not None:
        return preview(args, settings)
    kinds = club_followups.enabled_kinds(settings)
    if kinds is None:
        print("club emails are off (SESSION_EMAIL_ENABLED, WEEKLY_EMAIL_ENABLED); nothing to do")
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
            due = club_followups.due_for(db, user, now, app_url, kinds)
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
            ok, error = email_service.send_message(due.message, user.email,
                                                   mirror=(f"club:{due.kind}", user.id, user.display_name or ""))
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


def preview_message(due: club_followups.Due, recipient: AppUser) -> EmailMessage:
    """The member's email, marked as a preview of who would get it."""
    message = due.message
    subject = message["Subject"]
    del message["Subject"]
    message["Subject"] = f"[Aperçu → {recipient.display_name or recipient.id}] {subject}"
    for header in ("To", "Cc", "Bcc"):
        del message[header]
    return message


def preview(args, settings) -> int:
    app_url = settings.app_public_url.strip().rstrip("/")
    if not app_url or (not email_service.is_email_configured() and not args.dry_run):
        print("email or APP_PUBLIC_URL not configured; nothing to preview")
        return 1
    db = SessionLocal()
    try:
        admin = db.get(AppUser, args.preview_to)
        if admin is None or not admin.is_admin or not admin.is_active or not admin.email:
            print(f"account {args.preview_to} is not an active administrator with an email")
            return 1
        admin_email = admin.email
        now = datetime.utcnow()
        user_ids = club_followups.recipients(db, now)
        db.rollback()
        sent = 0
        for user_id in user_ids:
            if sent >= max(1, args.limit):
                break
            user = db.get(AppUser, user_id)
            due = club_followups.due_for(db, user, now, app_url) if user is not None else None
            # Never keep what building the email wrote (its one-tap token).
            db.rollback()
            if due is None:
                continue
            label = f"user={user_id} {due.kind} ref={due.ref}"
            if args.dry_run:
                print(f"PREVIEW DRY-RUN {label}: {due.message['Subject']}")
                continue
            ok, error = email_service.send_message(preview_message(due, user), admin_email)
            print(f"PREVIEW {label}: {'sent to the administrator' if ok else 'FAILED smtp: ' + str(error)}")
            sent += ok
        print(f"{sent} preview(s) sent")
        return 0
    finally:
        db.rollback()
        db.close()


if __name__ == "__main__":
    sys.exit(main())
