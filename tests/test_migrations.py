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
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0005"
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


def test_replicas_starting_together_migrate_and_seed_once(db_url) -> None:
    """Two control-plane replicas run `alembic upgrade head && seed` at the same moment
    (ECS and Helm both start two). The schema lock makes them take turns. Real processes:
    Alembic keeps its migration context in a process-wide global."""
    import os
    import subprocess
    import sys

    from interlock_core.db import make_engine

    engine = make_engine(db_url)
    if engine.dialect.name != "postgresql":
        pytest.skip("advisory locks are PostgreSQL-only")
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    env = os.environ | {
        "INTERLOCK_DATABASE_URL": db_url,
        "INTERLOCK_POLICY_DIR": str(ROOT / "policies"),
        "PATH": f"{os.path.dirname(sys.executable)}{os.pathsep}{os.environ['PATH']}",
    }
    step = "alembic upgrade head && python -m interlock_control_plane.seed"
    replicas = [
        subprocess.Popen(
            ["sh", "-c", step], cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
        )
        for _ in range(2)
    ]
    outputs = [p.communicate(timeout=180)[0].decode() for p in replicas]
    for p, out in zip(replicas, outputs, strict=True):
        assert p.returncode == 0, out
    with engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0005"
        emails = conn.execute(text("SELECT email FROM app_user")).scalars().all()
    assert len(emails) == len(set(emails)) > 0
    engine.dispose()
