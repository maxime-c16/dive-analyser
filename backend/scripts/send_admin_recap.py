#!/usr/bin/env python
"""Send administrators the monthly recap (services/admin_recap.py).

Run from cron with the other senders (ops/send-batch-emails.sh). It sends on
the 1st after 08:00 Paris time, once: later passes find it recorded.

Usage (inside the backend container, or any host with DATABASE_URL):
    python scripts/send_admin_recap.py [--dry-run] [--month 2026-11 --to ADMIN_ID]

--month with --to sends that month's recap to one administrator now (a
preview); it is not recorded and does not stop the 1st's recap.
"""
import argparse
import os
import sys
from datetime import date, datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import get_settings
from app.database import SessionLocal
from app.models.user_auth import AppUser
from app.services import admin_recap, email_service


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--month", help="YYYY-MM, with --to")
    parser.add_argument("--to", type=int, metavar="ADMIN_ID")
    args = parser.parse_args()
    if not email_service.is_email_configured() and not args.dry_run:
        print("email not configured (SMTP_HOST empty); nothing to do")
        return 0
    app_url = get_settings().app_public_url.strip().rstrip("/")
    db = SessionLocal()
    try:
        now = datetime.utcnow()
        if args.month or args.to:
            if not (args.month and args.to):
                print("--month and --to go together")
                return 1
            admin = db.get(AppUser, args.to)
            if admin is None or not admin.is_admin or not admin.email:
                print(f"account {args.to} is not an administrator with an email")
                return 1
            message = admin_recap.render(admin_recap.recap(db, date.fromisoformat(args.month + "-01")), app_url)
            if args.dry_run:
                print(f"DRY-RUN preview: {message['Subject']}")
                return 0
            ok, error = email_service.send_message(message, admin.email)
            print("preview sent" if ok else f"preview FAILED: {error}")
            return 0
        month = admin_recap.due_month(db, now)
        if month is None:
            print("monthly recap: nothing due")
            return 0
        if args.dry_run:
            print(f"DRY-RUN monthly recap for {month:%Y-%m} would go to the administrators")
            return 0
        sent = admin_recap.send(db, now, app_url, email_service.send_message, month)
        print(f"monthly recap for {month:%Y-%m}: sent to {sent} administrator(s)")
        return 0
    except Exception as exc:  # never crash cron
        db.rollback()
        print(f"monthly recap skipped ({type(exc).__name__}: {exc})")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
