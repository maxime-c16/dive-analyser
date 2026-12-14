"""Plan, apply and roll back the one-time club library sharing backfill."""
import argparse
from collections import Counter
from datetime import datetime, timezone
from itertools import islice
import json
from os import link
from pathlib import Path
from tempfile import NamedTemporaryFile

from sqlalchemy import case, column, exists, func, select, table, tuple_, update
from sqlalchemy.dialects.postgresql import insert

from app.database import SessionLocal, engine
from app.models.dive import Dive
from app.models.diver import Diver
from app.models.matchmaking import ReviewExclusion
from app.models.user_auth import AppUser, UserDiverAccess
from app.services.user_access import library_sharing_clause

BATCH_SIZE = 200

# These statements only use the operator journal created by the SQL migration.
JOURNAL = table("dive_library_backfill", column("dive_id"), column("applied_at"), column("rolled_back_at"))


def active_owner_clause():
    return exists(
        select(1).select_from(UserDiverAccess)
        .join(AppUser, AppUser.id == UserDiverAccess.user_id)
        .where(
            UserDiverAccess.diver_id == Dive.diver_id,
            UserDiverAccess.access_kind == "OWNER",
            AppUser.is_active.is_(True),
        )
    )


def candidate_status(before):
    return case(
        (Dive.visibility != "private", "already marked public"),
        (Dive.created_at.is_(None) | (Dive.created_at >= before), "outside historical cutoff"),
        (Dive.batch_id.is_not(None) & Dive.accepted_at.is_(None), "pending deposit"),
        (Dive.diver_id.is_(None), "unattributed"),
        (Dive.video_uuid.is_(None), "no video"),
        (Dive.is_lineup.is_(True), "lineup"),
        (~active_owner_clause(), "no active owner"),
        (~library_sharing_clause(), "owner opted out"),
        (exists(select(1).where(
            JOURNAL.c.dive_id == Dive.id, JOURNAL.c.rolled_back_at.is_(None)
        ).correlate_except(JOURNAL)), "already processed"),
        else_="candidate",
    )


def plan(before, output):
    status = candidate_status(before)
    with SessionLocal() as db, NamedTemporaryFile(mode="w", encoding="utf-8", dir=output.parent) as manifest:
        # Keep the inventory counts and every page on the same read snapshot.
        db.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        counts = dict(db.execute(select(status, func.count()).select_from(Dive).group_by(status)).all())
        manifest.write(json.dumps({"before": before.isoformat()}) + "\n")
        page = select(Dive.id, Dive.diver_id, Dive.video_uuid, Dive.updated_at, Dive.created_at).where(
            status == "candidate"
        ).order_by(Dive.created_at.desc(), Dive.id.desc()).limit(BATCH_SIZE)
        rows = db.execute(page).all()
        while rows:
            for dive_id, diver_id, video_uuid, revision, _ in rows:
                manifest.write(json.dumps({
                    "id": dive_id, "diver_id": diver_id, "video_uuid": video_uuid,
                    "updated_at": revision.isoformat() if revision else None,
                }) + "\n")
            last = rows[-1]
            rows = db.execute(page.where(
                tuple_(Dive.created_at, Dive.id) < (last.created_at, last.id)
            )).all()
        manifest.flush()
        # Publish only a complete manifest, and refuse to replace a reviewed file.
        link(manifest.name, output)
    return counts


def exclusion_upsert_stmt(dive_ids):
    """Backfilled dives stay out of automatic reviews by default.

    Owners can opt in separately afterwards through
    ``PUT /dives/{dive_id}/automatic-review``. A conflicting row can only
    exist with ``excluded=False`` (an explicit opt-in set while the dive was
    still private, hence never reviewed); the upsert flips it back to True so
    a backfilled dive cannot enter automatic reviews on publication.
    """
    return (
        insert(ReviewExclusion)
        .values([{"dive_id": dive_id, "excluded": True} for dive_id in sorted(dive_ids)])
        .on_conflict_do_update(index_elements=["dive_id"], set_={"excluded": True})
    )


def apply_batch(db, before, batch):
    ids = sorted(batch)
    # Lock order is divers, then dives, then users — the same order the
    # ownership writers take (unbind_diver locks the diver row first, then
    # deletes the binding and updates dives through the privatize helper).
    # Taking them in a different order here would let the two transactions
    # wait on each other's locks until PostgreSQL aborts one of them. Diver
    # ids come from the reviewed manifest; the eligibility recheck below
    # still gates everything on database truth held under all three locks.
    manifest_diver_ids = sorted(
        {item["diver_id"] for item in batch.values() if item["diver_id"] is not None}
    )
    if manifest_diver_ids:
        db.execute(select(Diver.id).where(Diver.id.in_(manifest_diver_ids))
                   .order_by(Diver.id).with_for_update()).all()
    rows = db.execute(
        select(Dive.id, Dive.diver_id, Dive.video_uuid, Dive.updated_at)
        .where(Dive.id.in_(ids)).order_by(Dive.id).with_for_update()
    ).all()
    # Serialize with preference writes. The visibility rule also checks the
    # owner's current preference whenever another member reads a dive.
    owner_ids = select(UserDiverAccess.user_id).where(
        UserDiverAccess.diver_id.in_({row.diver_id for row in rows}),
        UserDiverAccess.access_kind == "OWNER",
    )
    db.execute(select(AppUser.id).where(AppUser.id.in_(owner_ids))
               .order_by(AppUser.id).with_for_update()).all()
    # The recheck runs only once the Diver-row lock shared with ownership
    # writers is held: otherwise revoking the last owner after the check and
    # before publication would publish an ownerless dive that the deny-based
    # club clause still shows to members.
    status = dict(db.execute(select(Dive.id, candidate_status(before)).where(Dive.id.in_(ids))).all())

    changes = []
    counts = Counter({"missing": len(ids) - len(rows)})
    for row in rows:
        item = batch[row.id]
        revision = row.updated_at.isoformat() if row.updated_at else None
        if status[row.id] != "candidate":
            counts[status[row.id]] += 1
        elif (row.diver_id, row.video_uuid, revision) != (
            item["diver_id"], item["video_uuid"], item["updated_at"],
        ):
            counts["changed since plan"] += 1
        else:
            changes.append(row.id)

    if changes:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        db.execute(update(Dive).where(Dive.id.in_(changes)).values(
            visibility="public", club_members_only=True, updated_at=now,
        ))
        db.execute(exclusion_upsert_stmt(changes))
        journal_entry = insert(JOURNAL).on_conflict_do_update(
            index_elements=[JOURNAL.c.dive_id],
            set_={"applied_at": now, "rolled_back_at": None},
            where=JOURNAL.c.rolled_back_at.is_not(None),
        )
        db.execute(journal_entry, [{"dive_id": dive_id, "applied_at": now} for dive_id in changes])
        counts["shared"] += len(changes)
    return counts


def apply(manifest):
    total = Counter()
    with manifest.open(encoding="utf-8") as stream:
        before = datetime.fromisoformat(json.loads(next(stream))["before"])
        while lines := list(islice(stream, BATCH_SIZE)):
            items = [json.loads(line) for line in lines]
            with SessionLocal.begin() as db:
                total.update(apply_batch(db, before, {item["id"]: item for item in items}))
    return total


def rollback():
    counts = Counter()
    last_id = 0
    while True:
        with SessionLocal.begin() as db:
            rows = db.execute(
                select(JOURNAL.c.dive_id, JOURNAL.c.applied_at)
                .where(JOURNAL.c.dive_id > last_id, JOURNAL.c.rolled_back_at.is_(None))
                .order_by(JOURNAL.c.dive_id).limit(BATCH_SIZE)
            ).all()
            if not rows:
                return counts
            stamps = dict(rows)
            current = db.execute(
                select(Dive.id, Dive.updated_at, Dive.visibility)
                .where(Dive.id.in_(stamps)).order_by(Dive.id).with_for_update()
            ).all()
            restore = [
                row.id for row in current
                if row.updated_at == stamps[row.id] and row.visibility == "public"
            ]
            if restore:
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                db.execute(update(Dive).where(Dive.id.in_(restore)).values(visibility="private", updated_at=now))
                db.execute(update(JOURNAL).where(JOURNAL.c.dive_id.in_(restore)).values(rolled_back_at=now))
            counts["restored"] += len(restore)
            counts["skipped after later changes"] += len(rows) - len(restore)
            last_id = rows[-1].dive_id


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    plan_cmd = commands.add_parser("plan")
    plan_cmd.add_argument("--before", required=True, help="UTC cutoff for existing uploads, including timezone")
    plan_cmd.add_argument("--output", required=True, type=Path)
    apply_cmd = commands.add_parser("apply")
    apply_cmd.add_argument("approved_manifest", type=Path)
    commands.add_parser("rollback")
    args = parser.parse_args()
    if engine.dialect.name != "postgresql":
        parser.error("this operator command requires PostgreSQL")
    if args.command == "plan":
        before = datetime.fromisoformat(args.before)
        if before.tzinfo is None:
            parser.error("--before must include a timezone")
        result = plan(before.astimezone(timezone.utc).replace(tzinfo=None), args.output)
    elif args.command == "apply":
        result = apply(args.approved_manifest)
    else:
        result = rollback()
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
