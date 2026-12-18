#!/usr/bin/env python
"""Send the administrators their copy of the member emails (services/email_mirror.py).

Run from cron after the member senders (ops/send-batch-emails.sh). One digest
an hour at most; a failed member email goes out on the next pass. Off with
ADMIN_EMAIL_MIRROR=off.

Usage (inside the backend container, or any host with DATABASE_URL):
    python scripts/send_admin_email_digest.py [--dry-run]
"""
import argparse
import os
import sys
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.config import get_settings
from app.database import SessionLocal
from app.services import email_mirror, email_service


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if not email_mirror.enabled():
        print("admin email copy is off (ADMIN_EMAIL_MIRROR)")
        return 0
    if not email_service.is_email_configured() and not args.dry_run:
        print("email not configured (SMTP_HOST empty); nothing to do")
        return 0
    app_url = get_settings().app_public_url.strip().rstrip("/")
    db = SessionLocal()
    try:
        now = datetime.utcnow()
        if args.dry_run:
            rows = email_mirror.due(db, now)
            print(f"DRY-RUN {len(rows)} email(s) would be in the admin digest")
            return 0
        carried = email_mirror.send_digest(db, now, app_url, email_service.send_message)
        print(f"admin digest: {carried} email(s)" if carried else "admin digest: nothing due")
        return 0
    except Exception as exc:  # a missing table before the migration: say so, never crash cron
        db.rollback()
        print(f"admin digest skipped ({type(exc).__name__})")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
