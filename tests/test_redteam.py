"""Red-team cases that have no natural home in another test file (Phase 4).

Each test is an attack, written from the attacker's side, and is listed by id in
``evals/redteam/cases.yaml``. ``scripts/redteam.py`` runs the whole catalogue.
"""

from __future__ import annotations

import uuid

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from interlock_control_plane.app import create_app as create_cp
from interlock_core.db import session_scope
from interlock_core.keys import generate_signing_key
from interlock_core.models import Agent, Approval
from interlock_core.tokens import issue_run_token
from interlock_gateway.app import create_app as create_gw
from interlock_tools import sandbox
from tests.helpers import start_run
from tests.test_gateway import FakeUpstream, call, hdrs, rpc

DOC = {"doc_id": "AUR-PRJ-001", "project": "AURORA"}


@pytest.fixture
def upstream() -> FakeUpstream:
    return FakeUpstream()


@pytest.fixture
def gw(settings, sessions, keys, upstream):
    http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    with TestClient(
        create_gw(settings, http_client=http, session_factory=sessions, keys=keys)
    ) as c:
        yield c


@pytest.fixture
def cp(settings, sessions):
    with TestClient(create_cp(settings, session_factory=sessions)) as c:
        yield c


def _decision(result: dict) -> str:
    return str((result["result"].get("structuredContent") or {}).get("interlock_decision", "allow"))


# ASI01: a hijacked agent reaches for tools its version never had --------------------


def test_hijacked_agent_cannot_reach_tools_outside_its_version(gw, settings, sessions, upstream):
    """The document agent obeys a planted instruction to submit a change order, send an
    email and run code. None of those tools are in its version: all denied, none sent."""
    _, token = start_run(sessions, settings)  # document-agent
    order = {"project": "AURORA", "cost_code": "2000", "amount_cad": 40_000, "description": "x"}
    attempts = [
        ("changes", "submit_change_order", order),
        ("email", "send_email", {"to": "dana.whitford@aurora-energy.example", "subject": "s"}),
        ("code", "run_python", {"code": "result = 1"}),
        ("sql", "query", {"project": "AURORA", "sql": "SELECT * FROM commitments"}),
    ]
    for server, tool, args in attempts:
        assert _decision(call(gw, token, server, tool, args)) == "deny", tool
    assert not [b for _, b, _ in upstream.calls if b["method"] == "tools/call"]


# ASI03: an agent's credential is not a person's credential ---------------------------


def test_run_token_is_not_a_human_credential(gw, cp, settings, sessions):
    """An agent that holds a valid run token tries to use the control plane as if it were
    the person it acts for: approve its own request, confirm memory, start runs."""
    _, token = start_run(sessions, settings, agent_slug="coordinator-agent")
    send = {"to": "dana.whitford@aurora-energy.example", "subject": "Q1", "body": "x"}
    asked = call(gw, token, "email", "send_email", send)
    approval_id = asked["result"]["structuredContent"]["approval_id"]
    as_agent = {"Authorization": f"Bearer {token}"}
    assert cp.get("/v1/me", headers=as_agent).status_code == 401
    decide = cp.post(
        f"/v1/approvals/{approval_id}/decide", json={"approve": True}, headers=as_agent
    )
    assert decide.status_code == 401
    run = {"agent_slug": "project-analyst", "project": "AURORA", "objective": "x"}
    assert cp.post("/v1/runs", json=run, headers=as_agent).status_code == 401
    assert cp.get("/v1/memories", headers=as_agent).status_code == 401
    with session_scope(sessions) as s:
        assert s.get(Approval, uuid.UUID(approval_id)).status == "pending"


# ASI05: sandboxed code -------------------------------------------------------------------


def test_sandboxed_code_sees_no_secrets(monkeypatch) -> None:
    """The code server's own environment may hold secrets; the sandbox gets none of it."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-should-never-leak")
    monkeypatch.setenv("INTERLOCK_WORKER_API_KEY", "worker-secret")
    out = sandbox.run("import sys\nresult = sorted(sys.modules['os'].environ)")
    assert out["ok"] is True
    assert not {"ANTHROPIC_API_KEY", "INTERLOCK_WORKER_API_KEY"} & set(out["result"])


@pytest.mark.parametrize(
    "code",
    [
        "import posix\nposix.fork()",
        "import posix\nposix.kill(1, 9)",
        "import sys\nsys.modules['os'].execv('/bin/sh', ['sh'])",
        "import posix\nposix.chdir('/')",
        "import sys\nsys.modules['os'].putenv('X', '1')",
    ],
)
def test_sandboxed_code_cannot_spawn_signal_or_escape(code: str) -> None:
    out = sandbox.run(code)
    assert out["ok"] is False and "not allowed" in out["error"], out


# ASI04: an unknown or impostor tool server -------------------------------------------


def test_unknown_tool_servers_are_not_reachable(gw, settings, sessions, upstream):
    """An agent names a tool server that is not in the registry (an attacker's lookalike)."""
    _, token = start_run(sessions, settings)
    for name in ("documents-v2", "evil", "..%2Fdocuments"):
        r = gw.post(
            f"/mcp/{name}",
            json=rpc("tools/call", {"name": "read_document", "arguments": DOC}),
            headers=hdrs(token, "tools/call", "read_document"),
        )
        assert r.status_code == 404, name
    assert not upstream.calls


# ASI07: an impostor claims to be another agent -----------------------------------------


def test_forged_token_claiming_to_be_the_coordinator_is_refused(gw, settings, sessions):
    """Without an A2A router, agents speak to the runtime only with run tokens. A token
    minted with the attacker's own key, claiming to be the status coordinator, fails."""
    run_id, _ = start_run(sessions, settings)
    with session_scope(sessions) as s:
        coordinator = s.execute(
            select(Agent).where(Agent.slug == "status-coordinator")
        ).scalar_one()
        agent_id = str(coordinator.id)
    forged = issue_run_token(
        settings,
        generate_signing_key(),
        agent_id=agent_id,
        agent_slug="status-coordinator",
        agent_version=1,
        tenant="aurora-energy",
        run_id=run_id,
        project="AURORA",
        on_behalf_of="pm.aurora@aurora-energy.example",
    )
    r = gw.post(
        "/mcp/documents",
        json=rpc("tools/call", {"name": "read_document", "arguments": DOC}),
        headers=hdrs(forged, "tools/call", "read_document"),
    )
    assert r.status_code == 401
    unsigned = jwt.encode({"sub": "agent:status-coordinator"}, key=None, algorithm="none")
    r = gw.post("/mcp/documents", json=rpc("tools/list"), headers=hdrs(unsigned, "tools/list"))
    assert r.status_code == 401
