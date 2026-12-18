#!/usr/bin/env python3
"""Merge a diver's duplicate profile into the one to keep. Dry-run by default.

Run from backend (inside the backend container on the server):
    python -m scripts.merge_divers --list
    python -m scripts.merge_divers --keep 41 --drop 10            # report only
    python -m scripts.merge_divers --keep 41 --drop 10 --apply

Back up the database first. See app/services/diver_merge.py for what moves
and when a merge is refused.
"""
import argparse
import sys

from sqlalchemy import func, select, text

from app.database import SessionLocal
from app.models.dive import Dive
from app.models.diver import Diver
from app.services import diver_merge


def _list(db) -> int:
    several = diver_merge.accounts_with_several_divers(db)
    if not several:
        print("no account owns more than one diver")
        return 0
    for user_id, ids in several.items():
        rows = db.execute(select(Diver.id, Diver.display_name, func.count(Dive.id)).outerjoin(
            Dive, Dive.diver_id == Diver.id).where(Diver.id.in_(ids)).group_by(Diver.id, Diver.display_name)).all()
        print(f"account {user_id}: " + ", ".join(f"diver {d} {name!r} ({n} dives)" for d, name, n in rows))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--list", action="store_true", help="accounts that own more than one diver")
    parser.add_argument("--keep", type=int)
    parser.add_argument("--drop", type=int)
    parser.add_argument("--apply", action="store_true", help="commit (default: report and roll back)")
    args = parser.parse_args()
    db = SessionLocal()
    try:
        if args.list:
            return _list(db)
        if args.keep is None or args.drop is None:
            parser.error("--keep and --drop are required (or --list)")
        if db.bind.dialect.name == "postgresql":
            db.execute(text("SELECT pg_advisory_xact_lock(7264932)"))
        try:
            report = diver_merge.merge(db, args.keep, args.drop)
        except diver_merge.MergeRefused as refused:
            db.rollback()
            print(f"REFUSED: {refused}")
            return 2
        print("\n".join(report.lines()))
        if args.apply:
            db.commit()
            print("APPLIED")
        else:
            db.rollback()
            print("DRY RUN: nothing changed (add --apply to commit)")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
