"""What a dive's copy in Apple Photos says about it: title, caption, keywords, favorite.

The caption's first line keeps the `101B G/M 3m` format used for every other
dive video in the library. The title is a readable French name, and the second
caption line adds what the app knows (phase grades, DD, synchro partner,
notes). `sha256` changes whenever any of these change, which is how
corrections made in the app reach the Photos copy.
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Optional

from sqlalchemy import func, select, tuple_
from sqlalchemy.orm import Session

from app.models.dive import Dive
from app.models.diver import Diver
from app.models.fina_dive_code import FINADiveCode

DIRECTIONS = {1: "avant", 2: "arrière", 3: "renversé", 4: "retourné"}
POSITIONS = {"A": "droit", "B": "carpé", "C": "groupé", "D": "libre"}
GOOD = ("G", "P")
CODE_RE = re.compile(r"^([1-6])(\d{2,3})([A-D])$")
MAX_NOTES = 200


def _saltos(halves: int) -> str:
    whole, half = divmod(halves, 2)
    if whole == 0:
        return "½ salto"
    count = f"{whole}½" if half else str(whole)
    return f"{count} salto" + ("s" if whole >= 2 else "")


def _twists(halves: int) -> str:
    whole, half = divmod(halves, 2)
    if whole == 0:
        return "½ vrille"
    count = f"{whole}½" if half else str(whole)
    return f"{count} vrille" + ("s" if whole >= 2 else "")


def french_name(code: str) -> Optional[str]:
    """`5231D` -> `Arrière 1½ salto ½ vrille libre`; None when the code is not a FINA shape."""
    match = CODE_RE.fullmatch(code or "")
    if not match:
        return None
    group, digits, position = int(match.group(1)), match.group(2), POSITIONS[match.group(3)]
    if group in DIRECTIONS and len(digits) == 2:
        flying, halves = int(digits[0]), int(digits[1])
        direction = DIRECTIONS[group]
        if halves == 0:
            body = f"Saut {direction}"  # training jump, e.g. 100A
        elif halves == 1:
            body = f"Plongeon {direction}"
        else:
            body = f"{direction.capitalize()} {_saltos(halves)}"
        return f"{body}{' volant' if flying else ''} {position}"
    if group == 5 and len(digits) == 3:
        direction = DIRECTIONS.get(int(digits[0]))
        halves, twists = int(digits[1]), int(digits[2])
        if direction is None or twists == 0:
            return None
        body = f"Plongeon {direction}" if halves == 1 else f"{direction.capitalize()} {_saltos(halves)}"
        return f"{body} {_twists(twists)} {position}"
    if group == 6:
        direction = DIRECTIONS.get(int(digits[0]))
        if direction is None:
            return None
        halves = int(digits[1])
        body = f"Équilibre {direction}" + ("" if halves <= 1 else f" {_saltos(halves)}")
        if len(digits) == 3 and int(digits[2]):
            body += f" {_twists(int(digits[2]))}"
        return f"{body} {position}"
    return None


def _height(height: Optional[str]) -> str:
    value = (height or "").strip().lower().removesuffix("m").strip()
    return f"{value.replace('.', ',')} m" if value else ""


def _keyword_group(code: str) -> Optional[str]:
    match = CODE_RE.fullmatch(code or "")
    if not match:
        return None
    group = int(match.group(1))
    if group == 5:
        return "Vrille"
    if group == 6:
        return "Équilibre"
    return DIRECTIONS[group].capitalize()


def is_first_success(db: Session, dive: Dive, keeper: int) -> bool:
    """First G/P of this dive code at this height for the primary diver, across all of their dives."""
    if dive.diver_id != keeper or dive.performance not in GOOD or dive.is_lineup:
        return False
    earlier = db.execute(
        select(Dive.id).where(
            Dive.diver_id == keeper, Dive.dive_code == dive.dive_code, Dive.height == dive.height,
            Dive.performance.in_(GOOD), Dive.id != dive.id,
            (Dive.dive_datetime < dive.dive_datetime)
            | ((Dive.dive_datetime == dive.dive_datetime) & (Dive.id < dive.id)),
        ).limit(1)
    ).first()
    return earlier is None


def first_successes(db: Session, dives, keeper: int) -> set[int]:
    """Ids among `dives` for which `is_first_success` holds, in one query."""
    wanted = [d for d in dives if d.diver_id == keeper and d.performance in GOOD and not d.is_lineup]
    if not wanted:
        return set()
    pairs = {(d.dive_code, d.height) for d in wanted}
    rank = func.row_number().over(
        partition_by=(Dive.dive_code, Dive.height), order_by=(Dive.dive_datetime.asc(), Dive.id.asc()))
    ranked = select(Dive.id.label("id"), Dive.dive_code.label("code"), Dive.height.label("height"),
                    rank.label("rank")).where(
        Dive.diver_id == keeper, Dive.performance.in_(GOOD), Dive.dive_datetime.is_not(None),
        tuple_(Dive.dive_code, Dive.height).in_(pairs),
    ).subquery()
    firsts = set(db.execute(select(ranked.c.id).where(ranked.c.rank == 1)).scalars())
    # A dive without a date has nothing "earlier" than it (same as is_first_success).
    return {d.id for d in wanted if d.dive_datetime is None or d.id in firsts}


def build(db: Session, dive: Dive, *, keeper: int, sync_partner_id: Optional[int],
          first_success: Optional[bool] = None) -> dict[str, Any]:
    code = dive.dive_code or ""
    height = _height(dive.height)
    if dive.is_lineup:
        name = "Lineup"
    else:
        name = french_name(code)
        if name is None:
            fina = db.get(FINADiveCode, code)
            name = fina.official_name if fina is not None else None
    title = " · ".join(part for part in (code, name, height) if part)

    grade = (f"{dive.phase1_performance}/{dive.phase2_performance}"
             if dive.phase1_performance and dive.phase2_performance else dive.performance)
    first_line = " ".join(p for p in (code, grade, dive.height, "SYNC" if dive.is_sync else None) if p)
    details = []
    if dive.phase1_performance and dive.phase2_performance:
        details.append(f"Envol {dive.phase1_performance} · Entrée {dive.phase2_performance}")
    if dive.official_dd is not None:
        details.append(f"DD {float(dive.official_dd):.1f}".replace(".", ","))
    if dive.is_sync:
        partner_id = sync_partner_id if dive.diver_id == keeper else dive.diver_id
        partner = db.get(Diver, partner_id) if partner_id else None
        details.append(f"Synchro avec {partner.display_name}" if partner else "Synchro")
    notes = " ".join((dive.notes or "").split())
    if notes:
        details.append(notes[:MAX_NOTES])
    caption = first_line + ("\n" + " · ".join(details) if details else "")

    keywords = ["DiveAnalyser"]
    for word in (_keyword_group(code) if not dive.is_lineup else "Lineup",
                 (POSITIONS.get(code[-1:]) or "").capitalize() if not dive.is_lineup else None,
                 height, f"Note {dive.performance}" if dive.performance else None,
                 "Synchro" if dive.is_sync else None):
        if word and word not in keywords:
            keywords.append(word)

    if first_success is None:
        first_success = is_first_success(db, dive, keeper)
    favorite = dive.performance == "P" or first_success
    document = {"title": title, "caption": caption, "keywords": keywords, "favorite": favorite}
    document["sha256"] = hashlib.sha256(json.dumps(document, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return document
