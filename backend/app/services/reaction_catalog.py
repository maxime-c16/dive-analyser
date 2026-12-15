"""The club's own reactions (app/assets/reactions.json, mirrored in the frontend).

Kinds are stored as-is in dive_reactions; the catalog can grow without a
migration (the database does not constrain the kind). Removing a kind leaves
old rows unseen, never broken. "Bravo" is not here: it is the like.
"""
import json
from pathlib import Path

_PATH = Path(__file__).resolve().parent.parent / "assets" / "reactions.json"
GROUPS = json.loads(_PATH.read_text(encoding="utf-8"))["groups"]
BY_KIND = {reaction["kind"]: reaction for group in GROUPS for reaction in group["reactions"]}
KINDS = tuple(BY_KIND)


def label(kind: str) -> str:
    """"✨ Propre"."""
    reaction = BY_KIND[kind]
    return f"{reaction['emoji']} {reaction['label']}"
