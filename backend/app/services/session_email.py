"""What the session email says beyond "your plongeons": who else was there.

Built for one recipient: counts cover the whole session, but every other
plongeon shown is one that recipient may already see (same rule as the app).
"""
from dataclasses import dataclass, field
from datetime import date
from typing import Optional

from sqlalchemy import exists, func
from sqlalchemy.orm import Session, aliased

from app.models.dive import Dive
from app.models.diver import Diver
from app.models.session import Session as TrainingSession
from app.models.user_auth import AppUser
from app.services.dive_access import owned_diver_ids, unscoped_reads, visible_dive_clause

MAX_OTHERS = 3
_MONTHS = ("janvier", "février", "mars", "avril", "mai", "juin", "juillet",
           "août", "septembre", "octobre", "novembre", "décembre")
_DAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")


def french_date(day: date) -> str:
    return f"{_DAYS[day.weekday()]} {day.day}{'er' if day.day == 1 else ''} {_MONTHS[day.month - 1]}"


def sessions_label(days: list[date]) -> str:
    """"samedi 12 décembre", or "12 et 14 décembre" style for several days."""
    if not days:
        return ""  # callers then say "ta dernière séance" in their own sentence
    if len(days) == 1:
        return french_date(days[0])
    return ", ".join(french_date(day) for day in days[:-1]) + " et " + french_date(days[-1])


@dataclass
class OtherDive:
    dive: Dive
    diver_name: str


@dataclass
class SessionDigest:
    session_dates: list[date]
    divers: int
    total: int
    others: list[OtherDive] = field(default_factory=list)
    # The plongeon worth a bravo, and why ("Léa a passé son premier 5134D.").
    moment: Optional[OtherDive] = None
    moment_headline: str = ""
    moment_kind: str = ""  # "first" (first time on this code) or "perfect"


def _best_first():
    return (Dive.performance_numeric.desc(), Dive.dive_datetime.desc().nullslast(), Dive.id.desc())


def best_per_diver(db: Session, filters: list, limit: int) -> list[tuple[Dive, str]]:
    """Each plongeur's best plongeon matching ``filters``, best first, at most ``limit``."""
    rank = func.row_number().over(partition_by=Dive.diver_id, order_by=_best_first()).label("rank")
    ranked = db.query(Dive.id.label("id"), rank).filter(Dive.diver_id.is_not(None), *filters).subquery()
    return (
        db.query(Dive, Diver.display_name)
        .join(ranked, ranked.c.id == Dive.id)
        .join(Diver, Diver.id == Dive.diver_id)
        .filter(ranked.c.rank == 1)
        .order_by(*_best_first())
        .limit(limit)
        .all()
    )


def _first_of_its_code(db: Session, filters: list) -> Optional[tuple[Dive, str]]:
    """The best Moyen-or-better plongeon matching ``filters`` that is its plongeur's first on that code."""
    earlier = aliased(Dive)
    before = exists().where(
        earlier.diver_id == Dive.diver_id,
        earlier.dive_code == Dive.dive_code,
        earlier.id != Dive.id,
        earlier.session_id != Dive.session_id,
        earlier.dive_datetime < Dive.dive_datetime,
    )
    return (
        db.query(Dive, Diver.display_name)
        .join(Diver, Diver.id == Dive.diver_id)
        .filter(*filters, Dive.performance.in_(("M", "G", "P")), ~before)
        .order_by(*_best_first())
        .first()
    )


def build(db: Session, user: AppUser, own_dives: list[Dive]) -> SessionDigest:
    """Digest of the sessions these plongeons were filmed in, as ``user`` may see them."""
    session_ids = sorted({d.session_id for d in own_dives})
    with unscoped_reads(db):
        dates = [row[0] for row in db.query(TrainingSession.date)
                 .filter(TrainingSession.id.in_(session_ids)).order_by(TrainingSession.date)]
        in_sessions = Dive.session_id.in_(session_ids)
        divers, total = db.query(func.count(func.distinct(Dive.diver_id)), func.count(Dive.id)).filter(
            in_sessions, Dive.diver_id.is_not(None)).one()
        owned = owned_diver_ids(db, user.id)
        filters = [in_sessions, Dive.diver_id.notin_(owned or (-1,)),
                   visible_dive_clause(owned, bool(user.is_admin), user.id)]
        digest = SessionDigest(session_dates=dates, divers=int(divers or 0), total=int(total or 0))
        # One plongeon per person, so the strip shows the group.
        digest.others = [OtherDive(dive, name) for dive, name in best_per_diver(db, filters, MAX_OTHERS)]
        first = _first_of_its_code(db, filters)
        if first is not None:
            dive, name = first
            digest.moment = OtherDive(dive, name)
            digest.moment_headline = f"{name} a passé son premier {dive.dive_code}."
            digest.moment_kind = "first"
        elif digest.others and digest.others[0].dive.performance == "P":
            best = digest.others[0]
            digest.moment = best
            digest.moment_headline = f"{best.diver_name} a sorti un {best.dive.dive_code} parfait."
            digest.moment_kind = "perfect"
    return digest
