"""Merge two profiles of the same diver into one.

Old label profiles ("LOUIS") and the profile created at signup ("Louis") can
end up on the same account. ``merge`` moves every row that points at the
dropped diver onto the kept one, deletes the dropped diver and keeps its name
as an alias, so captions and imports that still say "LOUIS" land on the kept
profile.

The tables are read from the database's foreign keys, so a table added later
is moved too. A merge is refused rather than guessed when:
- the two profiles belong to different accounts, or the dropped one is the
  primary diver;
- a synchro pair or triage candidate already names both, which would become
  the same person twice;
- the same technique track name exists on both.
Exact duplicates (same account access, same suggestion, same email row) are
removed instead of moved.

Everything happens in the caller's transaction: commit to apply, roll back
for a dry run.
"""
from dataclasses import dataclass, field

from sqlalchemy import MetaData, Table, delete, func, inspect, select, update
from sqlalchemy.orm import Session

from app.models.diver import Diver, DiverAlias
from app.models.user_auth import UserDiverAccess
from app.services.diver_identity import canonicalize_name, invalidate_analysis_cache

# Rows that would duplicate one the kept diver already has, by the columns
# besides the diver that make them unique.
_DUPLICATE_KEYS = {
    "user_diver_access": ("user_id", "access_kind"),
    "personal_clip_suggestions": ("owner_user_id", "candidate_id", "provenance"),
    "batch_email_outbox": ("batch_id", "user_id"),
}
# Two diver columns on one row that must stay two different people.
_PAIRS = {
    "dive_sync_pairs": ("first_diver_id", "second_diver_id"),
    "session_clip_candidates": ("diver_id", "sync_partner_id"),
}
_UNIQUE_BY_NAME = {"technique_tracks": "name"}


class MergeRefused(Exception):
    """The merge would lose or mix up data; nothing was changed."""


@dataclass
class MergeReport:
    keep_id: int
    drop_id: int
    keep_name: str
    drop_name: str
    moved: dict[str, int] = field(default_factory=dict)
    removed_duplicates: dict[str, int] = field(default_factory=dict)
    aliases_added: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"keep diver {self.keep_id} ({self.keep_name}), drop diver {self.drop_id} ({self.drop_name})"]
        out += [f"  moved {count:5d}  {name}" for name, count in sorted(self.moved.items()) if count]
        out += [f"  removed duplicate {count}  {name}" for name, count in sorted(self.removed_duplicates.items()) if count]
        out += [f"  alias added: {alias}" for alias in self.aliases_added]
        return out


def references(db: Session) -> list[tuple[str, str]]:
    """Every (table, column) with a foreign key to divers.id."""
    inspector = inspect(db.connection())
    found = []
    for table in inspector.get_table_names():
        for fk in inspector.get_foreign_keys(table):
            if fk.get("referred_table") == "divers" and fk.get("referred_columns") == ["id"]:
                found += [(table, column) for column in fk["constrained_columns"]]
    return sorted(set(found))


def _owners(db: Session, diver_id: int) -> set[int]:
    return set(db.execute(select(UserDiverAccess.user_id).where(
        UserDiverAccess.diver_id == diver_id, UserDiverAccess.access_kind == "OWNER")).scalars())


def merge(db: Session, keep_id: int, drop_id: int) -> MergeReport:
    if keep_id == drop_id:
        raise MergeRefused("keep and drop are the same diver")
    divers = {diver.id: diver for diver in db.execute(
        select(Diver).where(Diver.id.in_((keep_id, drop_id))).order_by(Diver.id).with_for_update()).scalars()}
    keep, drop = divers.get(keep_id), divers.get(drop_id)
    if keep is None or drop is None:
        raise MergeRefused(f"diver {keep_id if keep is None else drop_id} does not exist")
    if not keep.active:
        raise MergeRefused(f"diver {keep_id} is retired; reactivate it first")
    if drop.is_primary_user:
        raise MergeRefused(f"diver {drop_id} is the primary diver and cannot be dropped")
    keep_owners, drop_owners = _owners(db, keep_id), _owners(db, drop_id)
    if drop_owners and drop_owners != keep_owners:
        raise MergeRefused(
            f"the two profiles belong to different accounts ({sorted(keep_owners)} vs {sorted(drop_owners)})")

    meta = MetaData()
    conn = db.connection()
    tables: dict[str, Table] = {}

    def table(name: str) -> Table:
        if name not in tables:
            tables[name] = Table(name, meta, autoload_with=conn)
        return tables[name]

    refs = references(db)
    problems = []
    for name, (a, b) in _PAIRS.items():
        if (name, a) in refs and (name, b) in refs:
            t = table(name)
            clash = db.execute(select(func.count()).select_from(t).where(
                ((t.c[a] == keep_id) & (t.c[b] == drop_id)) | ((t.c[a] == drop_id) & (t.c[b] == keep_id)))).scalar()
            if clash:
                problems.append(f"{clash} row(s) in {name} name both profiles together")
    for name, column in _UNIQUE_BY_NAME.items():
        if (name, "diver_id") in refs:
            t = table(name)
            kept = select(t.c[column]).where(t.c.diver_id == keep_id)
            clash = db.execute(select(func.count()).select_from(t).where(
                t.c.diver_id == drop_id, t.c[column].in_(kept))).scalar()
            if clash:
                problems.append(f"{clash} {name} row(s) have the same {column} on both profiles")
    # The dropped name must end up resolving to the kept profile: refuse when
    # it is already another diver's alias, which would win once it is gone.
    names = {alias for alias in (drop.canonical_name, canonicalize_name(drop.display_name))
             if alias and not alias.startswith("member-") and alias != keep.canonical_name}
    taken = db.execute(select(DiverAlias.canonical_alias, DiverAlias.diver_id).where(
        DiverAlias.canonical_alias.in_(names), DiverAlias.diver_id.not_in((keep_id, drop_id)))).all() if names else []
    for alias, owner in taken:
        problems.append(f"the name {alias!r} is already an alias of diver {owner}")
    if problems:
        raise MergeRefused("; ".join(problems))

    report = MergeReport(keep_id, drop_id, keep.display_name, drop.display_name)
    for name, column in refs:
        if name == "divers":
            continue
        t = table(name)
        others = _DUPLICATE_KEYS.get(name)
        if others and column == "diver_id" and all(other in t.c for other in others):
            kept = t.alias("kept")
            duplicate = select(kept.c.diver_id).where(
                kept.c.diver_id == keep_id, *[kept.c[other] == t.c[other] for other in others]).exists()
            removed = db.execute(delete(t).where(t.c[column] == drop_id, duplicate)).rowcount
            report.removed_duplicates[name] = report.removed_duplicates.get(name, 0) + (removed or 0)
        moved = db.execute(update(t).where(t.c[column] == drop_id).values({column: keep_id})).rowcount
        report.moved[f"{name}.{column}"] = moved or 0

    drop_canonical = drop.canonical_name
    db.execute(delete(Diver.__table__).where(Diver.__table__.c.id == drop_id))
    db.expunge(drop)
    # The dropped name keeps resolving: imports and captions saying "LOUIS"
    # now land on the kept profile. Signup names ("member-…") are internal.
    for alias in {drop_canonical, canonicalize_name(report.drop_name)}:
        if not alias or alias.startswith("member-") or alias == keep.canonical_name:
            continue
        exists = db.execute(select(DiverAlias.id).where(DiverAlias.canonical_alias == alias)).first()
        if exists is None:
            db.add(DiverAlias(diver_id=keep_id, alias=report.drop_name if alias == canonicalize_name(report.drop_name)
                              else alias, canonical_alias=alias, source="merge"))
            report.aliases_added.append(alias)
    db.flush()
    invalidate_analysis_cache(db)
    return report


def accounts_with_several_divers(db: Session) -> dict[int, list[int]]:
    """``{user_id: [diver_id, ...]}`` for accounts owning more than one diver."""
    rows = db.execute(select(UserDiverAccess.user_id, UserDiverAccess.diver_id).where(
        UserDiverAccess.access_kind == "OWNER").order_by(UserDiverAccess.user_id, UserDiverAccess.diver_id)).all()
    owned: dict[int, list[int]] = {}
    for user_id, diver_id in rows:
        owned.setdefault(user_id, []).append(diver_id)
    return {user_id: ids for user_id, ids in owned.items() if len(ids) > 1}

