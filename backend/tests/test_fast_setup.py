"""The shortcuts of tests/fast_setup.py must not change what tests see."""
import importlib.util
from pathlib import Path

from argon2 import Type
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from app.database import Base
from tests import fast_setup


def _engine():
    return create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)


def _schema(engine):
    with engine.connect() as connection:
        return sorted(tuple(row) for row in connection.execute(text("SELECT type, name, tbl_name, sql FROM sqlite_master")))


def test_copied_schema_is_the_real_schema_and_databases_stay_separate():
    real, first, second = _engine(), _engine(), _engine()
    fast_setup.real_create_all(Base.metadata, real)
    Base.metadata.create_all(first)
    Base.metadata.create_all(second)
    assert _schema(real) == _schema(first) == _schema(second)
    assert len(_schema(real)) > 100
    with first.begin() as connection:
        connection.execute(text("CREATE TABLE only_in_first (id INTEGER)"))
    third = _engine()
    Base.metadata.create_all(third)
    assert _schema(real) == _schema(second) == _schema(third) != _schema(first)


def test_a_subset_and_a_non_empty_database_get_exactly_their_tables():
    users = Base.metadata.tables["app_users"]
    for _ in range(2):
        engine = _engine()
        Base.metadata.create_all(engine, tables=[users])
        assert {row[2] for row in _schema(engine)} == {"app_users"}
        Base.metadata.create_all(engine)
        assert len(_schema(engine)) > 100


def test_production_password_hashing_keeps_its_strength():
    path = Path(__file__).resolve().parents[1] / "app/services/passwords.py"
    spec = importlib.util.spec_from_file_location("production_passwords", path)
    production = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(production)
    hasher = production._HASHER
    assert (hasher.time_cost, hasher.memory_cost, hasher.parallelism, hasher.hash_len, hasher.salt_len, hasher.type) \
        == (3, 65536, 2, 32, 16, Type.ID)
    stored = production.hash_password("correct horse")
    assert stored.startswith("$argon2id$v=19$m=65536,t=3,p=2$")
    assert production.verify_password(stored, "correct horse")
    assert not production.verify_password(stored, "wrong horse")
