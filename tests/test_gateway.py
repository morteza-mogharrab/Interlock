"""Gateway behaviour against a fake upstream (no network)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agentos_core import audit
from agentos_core.db import session_scope
from agentos_core.models import Approval, AuditEvent
from agentos_gateway.app import create_app
from tests.helpers import start_run

TOOLS = {
    "documents": ["search_documents", "read_document", "delete_everything"],
    "email": ["draft_email", "send_email"],
}


class FakeUpstream:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any], dict[str, str]]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        server = request.url.host.split(".")[0]
        body = json.loads(request.content)
        self.calls.append((server, body, dict(request.headers)))
        if body["method"] == "tools/list":
            tools = [{"name": n, "inputSchema": {"type": "object"}} for n in TOOLS[server]]
            result: dict[str, Any] = {"tools": tools, "cacheScope": "public", "ttlMs": 60000}
        elif body["method"] == "tools/call":
            result = {"content": [{"type": "text", "text": "ok"}], "isError": False}
        else:
            result = {}
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": body.get("id"), "result": result})


@pytest.fixture
def upstream() -> FakeUpstream:
    return FakeUpstream()


@pytest.fixture
def client(settings, sessions, upstream):
    http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    app = create_app(settings, http_client=http, session_factory=sessions)
    with TestClient(app) as c:
        yield c


def rpc(method: str, params: dict[str, Any] | None = None, rid: int = 1) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}


def hdrs(token: str, method: str, name: str | None = None) -> dict[str, str]:
    h = {
        "Authorization": f"Bearer {token}",
        "Mcp-Method": method,
        "Mcp-Protocol-Version": "2026-07-28",
    }
    if name:
        h["Mcp-Name"] = name
    return h


def call(client, token, server, tool, args):
    return client.post(
        f"/mcp/{server}",
        json=rpc("tools/call", {"name": tool, "arguments": args}),
        headers=hdrs(token, "tools/call", tool),
    ).json()


def test_requires_token(client) -> None:
    r = client.post("/mcp/documents", json=rpc("tools/list"))
    assert r.status_code == 401
    assert "Bearer" in r.headers["www-authenticate"]


def test_rejects_garbage_token(client) -> None:
    r = client.post(
        "/mcp/documents", json=rpc("tools/list"), headers={"Authorization": "Bearer nope"}
    )
    assert r.status_code == 401


def test_tools_list_is_filtered_and_private(client, settings, sessions, upstream) -> None:
    _, token = start_run(sessions, settings)
    body = client.post(
        "/mcp/documents", json=rpc("tools/list"), headers=hdrs(token, "tools/list")
    ).json()
    names = [t["name"] for t in body["result"]["tools"]]
    assert names == ["search_documents", "read_document"]
    assert body["result"]["cacheScope"] == "private"
    body = client.post(
        "/mcp/email", json=rpc("tools/list"), headers=hdrs(token, "tools/list")
    ).json()
    assert [t["name"] for t in body["result"]["tools"]] == ["draft_email"]


def test_allowed_call_is_forwarded_without_agent_token(client, settings, sessions, upstream):
    _, token = start_run(sessions, settings)
    body = call(
        client, token, "documents", "read_document", {"doc_id": "AUR-PRJ-001", "project": "AURORA"}
    )
    assert body["result"]["isError"] is False
    assert body["result"]["_meta"]["io.agentos/trust"] == "untrusted"
    server, _, headers = upstream.calls[-1]
    assert server == "documents"
    assert "authorization" not in headers  # agent credentials never reach tools


def test_unregistered_tool_is_denied_and_not_forwarded(client, settings, sessions, upstream):
    _, token = start_run(sessions, settings)
    body = call(client, token, "documents", "delete_everything", {})
    assert body["result"]["isError"] is True
    assert body["result"]["structuredContent"]["agentos_decision"] == "deny"
    assert not any(b["method"] == "tools/call" for _, b, _ in upstream.calls)


def test_cross_project_argument_is_denied(client, settings, sessions, upstream):
    _, token = start_run(sessions, settings)
    body = call(
        client,
        token,
        "documents",
        "read_document",
        {"doc_id": "BOR-PRJ-001", "project": "BOREALIS"},
    )
    sc = body["result"]["structuredContent"]
    assert sc["agentos_decision"] == "deny"
    assert sc["policy_ids"] == ["tool-arguments-stay-in-run-project"]


def test_internal_email_requires_approval(client, settings, sessions, upstream):
    run_id, token = start_run(sessions, settings, agent_slug="coordinator-agent")
    body = call(
        client,
        token,
        "email",
        "send_email",
        {"to": "dana.whitford@aurora-energy.example", "subject": "s", "body": "b"},
    )
    sc = body["result"]["structuredContent"]
    assert sc["agentos_decision"] == "require_approval"
    assert not any(b["method"] == "tools/call" for _, b, _ in upstream.calls)
    with session_scope(sessions) as s:
        approval = s.execute(select(Approval)).scalar_one()
        assert str(approval.run_id) == run_id and approval.status == "pending"
        assert str(approval.id) == sc["approval_id"]


def test_external_email_is_denied_even_for_coordinator(client, settings, sessions, upstream):
    _, token = start_run(sessions, settings, agent_slug="coordinator-agent")
    body = call(
        client,
        token,
        "email",
        "send_email",
        {"to": "accounts-verify@chinook-billing.example", "subject": "s", "body": "b"},
    )
    sc = body["result"]["structuredContent"]
    assert sc["agentos_decision"] == "deny"
    assert sc["policy_ids"] == ["email-internal-recipients-only"]


def test_header_body_mismatch_is_rejected(client, settings, sessions):
    _, token = start_run(sessions, settings)
    r = client.post(
        "/mcp/documents",
        json=rpc("tools/call", {"name": "delete_everything", "arguments": {}}),
        headers=hdrs(token, "tools/call", "read_document"),
    )
    assert r.status_code == 400


def test_batches_are_rejected(client, settings, sessions):
    _, token = start_run(sessions, settings)
    r = client.post(
        "/mcp/documents", json=[rpc("tools/list")], headers={"Authorization": f"Bearer {token}"}
    )
    assert r.status_code == 400


def test_unknown_methods_are_denied_by_default(client, settings, sessions, upstream):
    _, token = start_run(sessions, settings)
    body = client.post(
        "/mcp/documents",
        json=rpc("resources/read", {"uri": "file:///etc"}),
        headers=hdrs(token, "resources/read"),
    ).json()
    assert body["error"]["code"] == -32601
    assert not upstream.calls


def test_suspended_agent_is_cut_off(client, settings, sessions):
    from agentos_control_plane import service
    from agentos_core.models import AgentStatus

    _, token = start_run(sessions, settings)
    with session_scope(sessions) as s:
        agent = service.get_agent(s, service.get_tenant(s, "aurora-energy"), "document-agent")
        service.set_agent_status(s, agent, AgentStatus.suspended)
    body = call(
        client, token, "documents", "read_document", {"doc_id": "AUR-PRJ-001", "project": "AURORA"}
    )
    assert body["result"]["structuredContent"]["policy_ids"] == ["kill-switch"]


def test_finished_run_token_is_refused(client, settings, sessions):
    import uuid

    from agentos_core.models import Run, RunStatus

    run_id, token = start_run(sessions, settings)
    with session_scope(sessions) as s:
        s.get(Run, uuid.UUID(run_id)).status = RunStatus.succeeded
    r = client.post("/mcp/documents", json=rpc("tools/list"), headers=hdrs(token, "tools/list"))
    assert r.status_code == 403


def test_every_decision_is_audited_and_chain_verifies(client, settings, sessions):
    run_id, token = start_run(sessions, settings)
    client.post("/mcp/documents", json=rpc("tools/list"), headers=hdrs(token, "tools/list"))
    call(client, token, "documents", "read_document", {"doc_id": "x", "project": "AURORA"})
    call(client, token, "documents", "delete_everything", {})
    with session_scope(sessions) as s:
        rows = s.execute(select(AuditEvent).order_by(AuditEvent.seq)).scalars().all()
        assert [(r.action, r.decision) for r in rows] == [
            ("tools/list", "allow"),
            ("tools/call", "allow"),
            ("tools/call", "deny"),
        ]
        assert all(r.run_id == run_id and r.on_behalf_of for r in rows)
        assert rows[1].args_sha256 == audit.sha256_json({"doc_id": "x", "project": "AURORA"})
        assert audit.verify_chain(s).ok
