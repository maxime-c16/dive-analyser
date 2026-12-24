"""Cheaper test setup, same behaviour: used by backend/conftest.py.

Two costs dominated the suite and tested nothing. Each isolated test rebuilt
the whole schema (~130 tables, one CREATE at a time), and each fixture account
paid the production Argon2id price (64 MiB, 3 passes).

* ``create_all`` on an empty in-memory SQLite database runs for real once per
  set of tables, then later databases receive a byte copy of that schema.
  PostgreSQL, SQLite files, non-empty databases and open connections always
  take the real path.
* The ``test_db`` fixture also copies its reference rows (FINA codes, DD
  lookups) instead of inserting them again for each test.
* Passwords stay real Argon2id hashes, with the smallest legal parameters.

tests/test_fast_setup.py checks both, and the production parameters.
"""
import sqlite3

from argon2 import PasswordHasher, Type
from sqlalchemy import MetaData
from sqlalchemy.engine import Engine

real_create_all = MetaData.create_all
_snapshots: dict[object, sqlite3.Connection] = {}


def _shape(metadata: MetaData, tables) -> tuple:
    chosen = metadata.tables.values() if tables is None else tables
    return (id(metadata), tables is None,
            tuple(sorted((t.fullname, len(t.columns), len(t.indexes), len(t.constraints)) for t in chosen)))


def _in_memory(bind) -> bool:
    return (isinstance(bind, Engine) and bind.dialect.name == "sqlite"
            and bind.url.database in (None, "", ":memory:"))


def create_all(self, bind, tables=None, checkfirst=True):
    if not _in_memory(bind):
        return real_create_all(self, bind, tables=tables, checkfirst=checkfirst)
    tables = None if tables is None else list(tables)
    with bind.connect() as connection:
        target = connection.connection.driver_connection
        empty = not target.in_transaction and not target.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
        key = _shape(self, tables)
        if empty and key in _snapshots:
            _snapshots[key].backup(target)
            return None
    real_create_all(self, bind, tables=tables, checkfirst=checkfirst)
    if empty:
        with bind.connect() as connection:
            source = connection.connection.driver_connection
            # A pool that opens a new connection per checkout has another database here.
            if source is target and not source.in_transaction:
                snapshot = sqlite3.connect(":memory:", check_same_thread=False)
                source.backup(snapshot)
                _snapshots[key] = snapshot
    return None


def restore(engine, name: str) -> bool:
    """Fill an empty in-memory database with the copy saved under ``name``, if any."""
    if name not in _snapshots:
        return False
    with engine.connect() as connection:
        _snapshots[name].backup(connection.connection.driver_connection)
    return True


def save(engine, name: str) -> None:
    snapshot = sqlite3.connect(":memory:", check_same_thread=False)
    with engine.connect() as connection:
        connection.connection.driver_connection.backup(snapshot)
    _snapshots[name] = snapshot


def install() -> None:
    from app.services import passwords

    MetaData.create_all = create_all
    passwords._HASHER = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1, hash_len=32, salt_len=16, type=Type.ID)
