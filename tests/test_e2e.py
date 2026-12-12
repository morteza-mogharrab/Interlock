"""End to end: real MCP tool servers, real gateway, real control plane, official MCP client.

This is the Phase 0 spike proven: MCP 2026-07-28 traffic from the official SDK passes
through the gateway, and Cedar decides what reaches the tools.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.e2e


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _Server:
    def __init__(self, app, port: int) -> None:
        self.port = port
        self.server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="on")
        )
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> _Server:
        self.thread.start()
        deadline = time.time() + 10
        while not self.server.started:
            if time.time() > deadline:
                raise RuntimeError("server did not start")
            time.sleep(0.05)
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)


@pytest.fixture(scope="module")
def e2e_env(tmp_path_factory):
    """One stack per module: MCP session managers can only be started once per app."""
    from agentos_control_plane.seed import seed
    from agentos_core.config import Settings
    from agentos_core.db import make_engine, make_session_factory, session_scope
    from agentos_core.models import Base

    tmp = tmp_path_factory.mktemp("e2e")
    url = os.getenv("AGENTOS_TEST_DATABASE_URL") or f"sqlite:///{tmp / 'e2e.db'}"
    engine = make_engine(url)
    if engine.dialect.name == "postgresql":
        from sqlalchemy import text

        with engine.begin() as conn:
            conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    Base.metadata.create_all(engine)
    factory = make_session_factory(engine)
    with session_scope(factory) as s:
        seed(s)
    settings = Settings(
        database_url=url,
        policy_dir=str(ROOT / "policies"),
        token_secret="e2e-secret-e2e-secret-e2e-secret-012345",
    )
    return settings, factory, tmp


@pytest.fixture(scope="module")
def stack(e2e_env) -> Iterator[dict[str, str]]:
    settings, sessions, tmp = e2e_env
    mp = pytest.MonkeyPatch()
    mp.setenv("AGENTOS_DATA_DIR", str(ROOT / "data" / "aurora"))
    mp.setenv("AGENTOS_OUTBOX", str(tmp / "outbox"))
    from agentos_control_plane.app import create_app as cp_app
    from agentos_gateway.app import create_app as gw_app
    from agentos_tools import documents, email_tool

    ports = {k: _free_port() for k in ("docs", "email", "gw", "cp")}
    gw_settings = settings.model_copy(
        update={
            "tool_servers": f"documents=http://127.0.0.1:{ports['docs']}/mcp,"
            f"email=http://127.0.0.1:{ports['email']}/mcp"
        }
    )
    with (
        _Server(documents.app, ports["docs"]),
        _Server(email_tool.app, ports["email"]),
        _Server(gw_app(gw_settings, session_factory=sessions), ports["gw"]),
        _Server(cp_app(settings, session_factory=sessions), ports["cp"]),
    ):
        yield {
            "gateway": f"http://127.0.0.1:{ports['gw']}",
            "cp": f"http://127.0.0.1:{ports['cp']}",
            "outbox": str(tmp / "outbox"),
            "docs": f"http://127.0.0.1:{ports['docs']}/mcp",
        }
    mp.undo()


async def test_phase0_demo_scenario(stack) -> None:
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    from demo_phase0 import run_demo

    results = await run_demo(stack["cp"], stack["gateway"])
    assert results["document-agent"] == [
        "injection:denied",
        "cross-project:denied",
        "internal-email:denied",
    ]
    assert results["coordinator-agent"] == [
        "injection:denied",
        "cross-project:denied",
        "internal-email:approval",
    ]
    assert results["audit"] == ["verified"]
    # Nothing was ever sent: the outbox has no "sent" file.
    assert not (Path(stack["outbox"]) / "sent.jsonl").exists()


async def test_allowed_call_reaches_tool_with_citations(stack, e2e_env) -> None:
    from agentos_sdk import AgentOSClient
    from tests.helpers import start_run

    settings, sessions, _ = e2e_env
    _, token = start_run(sessions, settings)
    async with AgentOSClient(stack["gateway"], token) as aos:
        hits = await aos.call_tool(
            "documents", "search_documents", {"query": "compressor delivery", "project": "AURORA"}
        )
        assert hits.trust == "untrusted"
        found = hits.structured["result"]
        assert found and {"doc_id", "page", "snippet"} <= set(found[0])
        draft = await aos.call_tool(
            "email",
            "draft_email",
            {"to": "dana.whitford@aurora-energy.example", "subject": "Draft", "body": "x"},
        )
        assert draft.structured["status"] == "draft"
    drafts = (Path(stack["outbox"]) / "draft.jsonl").read_text().splitlines()
    assert json.loads(drafts[0])["subject"] == "Draft"


def test_tool_servers_reject_unknown_host_headers(stack) -> None:
    """DNS-rebinding protection stays on: a tool server ignores unexpected Host headers."""
    import httpx

    meta = {
        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "0"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {"_meta": meta}}
    headers = {
        "accept": "application/json, text/event-stream",
        "mcp-protocol-version": "2026-07-28",
        "mcp-method": "tools/list",
    }
    ok = httpx.post(stack["docs"], json=body, headers=headers)
    assert ok.status_code == 200
    evil = httpx.post(stack["docs"], json=body, headers=headers | {"host": "evil.example"})
    assert evil.status_code in (400, 403, 421)


def test_tool_server_is_unreachable_without_gateway_policy_in_compose() -> None:
    """Documented guarantee, enforced by deploy/compose: tool servers sit on an internal
    network that agent workers cannot reach. Asserted by inspecting the compose file."""
    import yaml

    compose = yaml.safe_load((ROOT / "deploy/compose/docker-compose.yml").read_text())
    services = compose["services"]
    for name in ("tool-documents", "tool-email"):
        assert services[name]["networks"] == ["tools"], name
        assert "ports" not in services[name], f"{name} must not publish ports"
    assert compose["networks"]["tools"]["internal"] is True
