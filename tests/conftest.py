from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from interlock_core.config import Settings
from interlock_core.db import make_engine, make_session_factory, session_scope
from interlock_core.keys import JwksVerifierKeys, jwks
from interlock_core.models import Base

ROOT = Path(__file__).resolve().parent.parent

# INTERLOCK_TEST_SLOW_COMMITS=1 (make test-slow) delays every commit by up to 60 ms, as on
# a busy CI runner. Ordering and timeout bugs that only show up there fail here every time.
if os.getenv("INTERLOCK_TEST_SLOW_COMMITS"):
    import random
    import time

    _commit = Session.commit

    def _slow_commit(self: Session) -> None:
        time.sleep(random.uniform(0, 0.06))
        _commit(self)

    Session.commit = _slow_commit  # type: ignore[method-assign]
DOMAIN = "aurora-energy.example"
DEV_KEYS = {
    "dev-admin": f"admin@{DOMAIN}",
    "dev-pm": f"pm.aurora@{DOMAIN}",
    "dev-lead": f"controls.lead@{DOMAIN}",
    "dev-field": f"field.engineer@{DOMAIN}",
    "dev-borealis": f"pm.borealis@{DOMAIN}",
    "dev-director": f"director@{DOMAIN}",
    # People the example workloads add (workloads/*/workload.yaml).
    "dev-procurement": f"procurement.lead@{DOMAIN}",
    "dev-reviewer": f"code.reviewer@{DOMAIN}",
}


def make_settings(db_url: str, **overrides: object) -> Settings:
    base: dict[str, object] = {
        "database_url": db_url,
        "policy_dir": str(ROOT / "policies"),
        "seed_tool_servers": (
            "documents=http://documents.test/mcp,email=http://email.test/mcp,"
            "sql=http://sql.test/mcp,changes=http://changes.test/mcp,code=http://code.test/mcp"
        ),
        "dev_api_keys": ",".join(f"{k}:{v}" for k, v in DEV_KEYS.items()),
        "policy_reload_seconds": 0.0,
        "registry_refresh_seconds": 0.0,
        "manifest_ttl_seconds": 0.0,
        "model_provider": "mock",
        # Deterministic tests: no caller caching unless a test asks for it.
        "caller_cache_seconds": 0.0,
        "worker_api_key": "test-worker-key",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[arg-type]


def reset_schema(eng: Engine) -> None:
    if eng.dialect.name == "postgresql":
        with eng.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    Base.metadata.create_all(eng)


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    """SQLite by default; set INTERLOCK_TEST_DATABASE_URL to run against PostgreSQL."""
    return os.getenv("INTERLOCK_TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'interlock.db'}"


@pytest.fixture
def engine(db_url: str) -> Iterator[Engine]:
    eng = make_engine(db_url)
    reset_schema(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def settings(db_url: str) -> Settings:
    return make_settings(db_url)


@pytest.fixture
def sessions(engine: Engine, settings: Settings) -> sessionmaker[Session]:
    from interlock_control_plane.seed import seed

    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        seed(s, settings)
    return factory


def db_keys(sessions: sessionmaker[Session]) -> JwksVerifierKeys:
    """What the gateway would fetch from /.well-known/jwks.json, read straight from the DB."""

    def load() -> dict[str, object]:
        with session_scope(sessions) as s:
            return jwks(s)

    return JwksVerifierKeys(loader=load, cache_seconds=0)


@pytest.fixture
def keys(sessions: sessionmaker[Session]) -> JwksVerifierKeys:
    return db_keys(sessions)
