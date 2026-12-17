"""Migration 0033 (users.temp_password_expires_at): additive, nullable, idempotent, reversible.

Always runs on SQLite; also runs on a real PostgreSQL scratch database when TEST_PG_URL is set, e.g.
    TEST_PG_URL=postgresql+psycopg://<user>:<password>@localhost:5432/postgres
The PostgreSQL variant creates its own uniquely named scratch database and drops it afterwards.
"""

import importlib.util
import os
import uuid
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

REVISION = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "0033_temp_credential_expiry.py"


def _module():
    spec = importlib.util.spec_from_file_location("rev_0033", REVISION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _users_table(engine):
    """The 0032 shape of ``users`` (no expiry column) with one existing staff row."""
    with engine.begin() as conn:
        conn.execute(text(
            "CREATE TABLE users (id VARCHAR(36) PRIMARY KEY, email VARCHAR(255) NOT NULL, "
            "password_hash VARCHAR(255) NOT NULL, must_change_password BOOLEAN NOT NULL)"
        ))
        conn.execute(text("INSERT INTO users VALUES ('u1', 'staff@example.org', 'x', true)"))


def _run(engine, fn_name):
    mod = _module()
    with engine.begin() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            getattr(mod, fn_name)()


def _columns(engine):
    return {c["name"]: c for c in sa.inspect(engine).get_columns("users")}


@pytest.fixture(params=["sqlite", "postgres"])
def engine(request):
    if request.param == "sqlite":
        eng = create_engine("sqlite+pysqlite:///:memory:", poolclass=sa.pool.StaticPool)
        _users_table(eng)
        yield eng
        eng.dispose()
        return
    url = os.environ.get("TEST_PG_URL")
    if not url:
        pytest.skip("TEST_PG_URL not set (opt-in PostgreSQL migration test)")
    base = make_url(url)
    name = f"qmis_test_tce_{uuid.uuid4().hex[:10]}"
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
    except Exception as error:
        admin.dispose()
        pytest.skip(f"Cannot create a scratch database with TEST_PG_URL: {type(error).__name__}")
    eng = create_engine(base.set(database=name))
    try:
        _users_table(eng)
        yield eng
    finally:
        eng.dispose()
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        admin.dispose()


def test_upgrade_is_additive_nullable_idempotent_and_reversible(engine):
    assert "temp_password_expires_at" not in _columns(engine)
    _run(engine, "upgrade")
    cols = _columns(engine)
    assert "temp_password_expires_at" in cols and cols["temp_password_expires_at"]["nullable"] is True
    _run(engine, "upgrade")  # idempotent: a second run changes nothing and does not fail
    with engine.connect() as conn:
        row = conn.execute(text("SELECT email, must_change_password, temp_password_expires_at FROM users")).one()
    # Existing accounts keep working exactly as before: no expiry is stamped by the migration.
    assert row.email == "staff@example.org" and bool(row.must_change_password) is True and row.temp_password_expires_at is None
    _run(engine, "downgrade")
    assert "temp_password_expires_at" not in _columns(engine)
    _run(engine, "downgrade")  # idempotent as well
