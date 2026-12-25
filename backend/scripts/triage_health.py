#!/usr/bin/env python
"""Print what is wrong with clip triage, one `key<TAB>sentence` per line.

    python scripts/triage_health.py     (inside the backend container)

Read-only. Nothing printed and exit 0 means healthy; a crash exits non-zero.
ops/triage-health.sh turns the output into Telegram messages. Counts only: no
names, titles or links.
"""
import importlib
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.database import SessionLocal

importlib.import_module("app.models")  # register every mapped table
from app.services import triage_health


def main() -> int:
    with SessionLocal() as db:
        for key, text in triage_health.problems(db).items():
            print(f"{key}\t{text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
