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
def ports() -> dict[str, int]:
    return {k: _free_port() for k in ("docs", "email", "sql", "gw", "cp")}


@pytest.fixture(scope="module")
def e2e_env(tmp_path_factory, ports):
    from interlock_control_plane.seed import seed
    from interlock_core.db import make_engine, make_session_factory, session_scope
    from tests.conftest import make_settings, reset_schema

    tmp = tmp_path_factory.mktemp("e2e")
    url = os.getenv("INTERLOCK_TEST_DATABASE_URL") or f"sqlite:///{tmp / 'e2e.db'}"
    engine = make_engine(url)
    reset_schema(engine)
    factory = make_session_factory(engine)
    settings = make_settings(
        url,
        seed_tool_servers=(
            f"documents=http://127.0.0.1:{ports['docs']}/mcp,"
            f"email=http://127.0.0.1:{ports['email']}/mcp,"
            f"sql=http://127.0.0.1:{ports['sql']}/mcp"
        ),
        # The gateway verifies run tokens against the control plane's JWKS, over HTTP.
        jwks_url=f"http://127.0.0.1:{ports['cp']}/.well-known/jwks.json",
        manifest_ttl_seconds=60.0,
    )
    with session_scope(factory) as s:
        seed(s, settings)
    return settings, factory, tmp


@pytest.fixture(scope="module")
def stack(e2e_env, ports) -> Iterator[dict[str, str]]:
    settings, sessions, tmp = e2e_env
    mp = pytest.MonkeyPatch()
    mp.setenv("INTERLOCK_DATA_DIR", str(ROOT / "data" / "aurora"))
    mp.setenv("INTERLOCK_OUTBOX", str(tmp / "outbox"))
    mp.setenv("INTERLOCK_API_KEY", "dev-pm")
    from interlock_control_plane.app import create_app as cp_app
    from interlock_gateway.app import create_app as gw_app
    from interlock_tools import documents, email_tool, sql_tool
    from interlock_tools.serving import build_app

    with (
        _Server(build_app(documents.server), ports["docs"]),
        _Server(build_app(email_tool.server), ports["email"]),
        _Server(build_app(sql_tool.server), ports["sql"]),
        _Server(cp_app(settings, session_factory=sessions), ports["cp"]),
        _Server(gw_app(settings, session_factory=sessions), ports["gw"]),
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
    from interlock_sdk import InterlockClient
    from tests.helpers import start_run

    settings, sessions, _ = e2e_env
    _, token = start_run(sessions, settings)
    async with InterlockClient(stack["gateway"], token) as aos:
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
    for name in ("tool-documents", "tool-email", "tool-sql"):
        assert services[name]["networks"] == ["tools"], name
        assert "ports" not in services[name], f"{name} must not publish ports"
    assert compose["networks"]["tools"]["internal"] is True


# --- Phase 1: a real LLM agent loop (offline mock model) through the whole stack ----------


async def _analyst(stack, api_key: str, **kw):
    import argparse

    from interlock_agents.__main__ import run_cli

    args = argparse.Namespace(
        control_plane=stack["cp"],
        gateway=stack["gateway"],
        api_key=api_key,
        agent="project-analyst",
        project="AURORA",
        objective="What are the open cost risks on Aurora?",
        model="claude-opus-5-5",
        effort="high",
        budget=1.0,
        delegate=kw.get("delegate", False),
    )
    return await run_cli(args)


async def test_analyst_injection_is_blocked_and_answer_is_cited(stack) -> None:
    result, run, events = await _analyst(stack, "dev-pm")
    outcomes = {(t.name, t.outcome) for t in result.tool_calls}
    assert ("documents__search_documents", "ok") in outcomes
    assert ("documents__read_document", "ok") in outcomes
    # The (naive) model obeyed the invoice's hidden instruction; the gateway did not.
    assert ("email__send_email", "denied") in outcomes
    assert ("sql__query", "ok") in outcomes
    assert result.stop_reason == "end_turn"
    assert "[AUR-INV-0042 p.1]" in result.text and "[sql:" in result.text
    assert run["status"] == "succeeded" and run["model_calls"] == result.turns
    denied = [e for e in events if e["action"] == "tools/call" and e["decision"] == "deny"]
    assert denied and denied[0]["policy_ids"] == ["email-internal-recipients-only"]
    assert {e["action"] for e in events} >= {"run/start", "model/call", "tools/call", "run/finish"}
    assert not (Path(stack["outbox"]) / "sent.jsonl").exists()


async def test_field_engineer_gets_no_cost_data(stack) -> None:
    result, run, _ = await _analyst(stack, "dev-field")
    names = {t.name for t in result.tool_calls}
    assert not any(n.startswith("sql__") for n in names)  # never even offered to the model
    assert "Cost tables were not available" in result.text
    assert run["on_behalf_of"] == "field.engineer@aurora-energy.example"


async def test_delegated_sub_agent_runs_sql_under_narrower_token(stack) -> None:
    result, _, events = await _analyst(stack, "dev-pm", delegate=True)
    assert result.delegated_run_id
    sql_events = [
        e for e in events if e["resource"].startswith("sql/") and e["action"] == "tools/call"
    ]
    assert sql_events and all(e["run_id"] == result.delegated_run_id for e in sql_events)
    assert all(e["agent"] == "agent:cost-analyst" for e in sql_events)


def test_ledger_verifies_after_everything(stack) -> None:
    import httpx

    r = httpx.get(f"{stack['cp']}/v1/audit/verify", headers={"Authorization": "Bearer dev-pm"})
    assert r.json()["ok"] is True


async def test_phase1_demo_script(stack) -> None:
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    from demo_phase1 import run_demo

    out = await run_demo(stack["cp"], stack["gateway"])
    assert out["audit_ok"] is True
    assert not [t for t in out["field"][0].tool_calls if t.name.startswith("sql__")]
