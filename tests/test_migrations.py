"""Migrations apply and roll back; on PostgreSQL the audit table is append-only."""

from __future__ import annotations

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.conftest import ROOT


@pytest.fixture
def migrated(db_url, monkeypatch):
    from interlock_core.config import get_settings
    from interlock_core.db import make_engine

    engine = make_engine(db_url)
    if engine.dialect.name == "postgresql":
        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    monkeypatch.setenv("INTERLOCK_DATABASE_URL", db_url)
    get_settings.cache_clear()
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    command.upgrade(cfg, "head")
    yield engine, cfg
    get_settings.cache_clear()
    engine.dispose()


def test_upgrade_downgrade_round_trip(migrated) -> None:
    engine, cfg = migrated
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0004"
    command.downgrade(cfg, "0001")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")


def test_models_match_migrations(migrated) -> None:
    """The ORM and the migrations never drift: autogenerate finds nothing to do."""
    from alembic.autogenerate import compare_metadata
    from alembic.runtime.migration import MigrationContext

    from interlock_core.models import Base

    engine, _ = migrated
    with engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == []


def test_audit_table_is_append_only_on_postgres(migrated) -> None:
    engine, _ = migrated
    if engine.dialect.name != "postgresql":
        pytest.skip("trigger is PostgreSQL-only")
    from interlock_core import audit
    from interlock_core.db import make_session_factory, session_scope

    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        audit.append(
            s,
            audit.AuditRecord(
                tenant="t", agent="agent:a", action="x", resource="r", decision="allow"
            ),
        )
    for stmt in ("UPDATE audit_event SET decision='deny'", "DELETE FROM audit_event"):
        with pytest.raises(DBAPIError, match="append-only"), engine.begin() as conn:
            conn.execute(text(stmt))
