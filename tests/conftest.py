from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

from agentos_core.config import Settings
from agentos_core.db import make_engine, make_session_factory, session_scope
from agentos_core.models import Base

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def db_url(tmp_path: Path) -> str:
    """SQLite by default; set AGENTOS_TEST_DATABASE_URL to run against PostgreSQL."""
    return os.getenv("AGENTOS_TEST_DATABASE_URL") or f"sqlite:///{tmp_path / 'agentos.db'}"


@pytest.fixture
def engine(db_url: str) -> Iterator[Engine]:
    eng = make_engine(db_url)
    if eng.dialect.name == "postgresql":
        with eng.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    Base.metadata.create_all(eng)
    yield eng
    eng.dispose()


@pytest.fixture
def sessions(engine: Engine) -> sessionmaker[Session]:
    from agentos_control_plane.seed import seed

    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        seed(s)
    return factory


@pytest.fixture
def settings(db_url: str) -> Settings:
    return Settings(
        database_url=db_url,
        policy_dir=str(ROOT / "policies"),
        token_secret="test-secret-test-secret-test-secret-0123",
        tool_servers="documents=http://documents.test/mcp,email=http://email.test/mcp",
    )
