"""Phase 2 gateway guarantees: exactly-once tool effects, argument-bound single-use
approvals, rate limits, budget reservations and kill-switch latency."""

from __future__ import annotations

import threading
import time
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from interlock_control_plane import service
from interlock_core.db import session_scope
from interlock_core.models import AgentStatus, Approval, AuditEvent, Run, ToolCallRecord
from interlock_gateway.app import create_app
from interlock_gateway.common import GatewayState
from interlock_gateway.effects import APPROVAL_META_KEY, IDEMPOTENCY_META_KEY, REPLAY_META_KEY
from interlock_gateway.model_gateway import reserve
from tests.helpers import start_run
from tests.test_gateway import FakeUpstream, hdrs, rpc

LEAD = "controls.lead@aurora-energy.example"
DOC = {"doc_id": "AUR-PRJ-001", "project": "AURORA"}
MAIL = {"to": "dana.whitford@aurora-energy.example", "subject": "Q1", "body": "Summary"}


def make_client(settings, sessions, keys, upstream):
    http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    return TestClient(create_app(settings, http_client=http, session_factory=sessions, keys=keys))


@pytest.fixture
def upstream() -> FakeUpstream:
    return FakeUpstream()


@pytest.fixture
def gw(settings, sessions, keys, upstream):
    with make_client(settings, sessions, keys, upstream) as c:
        yield c


def forwarded(upstream: FakeUpstream) -> list[dict[str, Any]]:
    return [b for _, b, _ in upstream.calls if b["method"] == "tools/call"]


def tcall(client, token, server, tool, args, key=None, grant=None) -> dict[str, Any]:
    params: dict[str, Any] = {"name": tool, "arguments": args}
    meta: dict[str, Any] = {}
    if key:
        meta[IDEMPOTENCY_META_KEY] = key
    if grant:
        meta[APPROVAL_META_KEY] = grant
    if meta:
        params["_meta"] = meta
    r = client.post(
        f"/mcp/{server}", json=rpc("tools/call", params), headers=hdrs(token, "tools/call", tool)
    )
    assert r.status_code == 200, r.text
    return r.json()["result"]


def decision(result: dict[str, Any]) -> tuple[str, list[str]]:
    sc = result.get("structuredContent") or {}
    return sc.get("interlock_decision", "allow"), sc.get("policy_ids", [])


def events(sessions, resource: str | None = None) -> list[AuditEvent]:
    with session_scope(sessions) as s:
        q = select(AuditEvent).order_by(AuditEvent.seq)
        if resource:
            q = q.where(AuditEvent.resource == resource)
        rows = list(s.execute(q).scalars())
        s.expunge_all()
        return rows


# --- Idempotency (ADR 0015) -----------------------------------------------------------


def test_retry_with_same_key_is_replayed_not_repeated(gw, settings, sessions, upstream):
    _, token = start_run(sessions, settings)
    first = tcall(gw, token, "documents", "read_document", DOC, key="wf-1:toolu_1")
    second = tcall(gw, token, "documents", "read_document", DOC, key="wf-1:toolu_1")
    assert len(forwarded(upstream)) == 1
    assert second["content"] == first["content"]
    assert second["_meta"][REPLAY_META_KEY] is True
    replays = [e for e in events(sessions) if "idempotent-replay" in e.policy_ids]
    assert len(replays) == 1 and replays[0].detail["idempotency_key"] == "wf-1:toolu_1"


def test_without_a_key_calls_are_not_deduplicated(gw, settings, sessions, upstream):
    _, token = start_run(sessions, settings)
    tcall(gw, token, "documents", "read_document", DOC)
    tcall(gw, token, "documents", "read_document", DOC)
    assert len(forwarded(upstream)) == 2


def test_same_key_with_different_arguments_is_refused(gw, settings, sessions, upstream):
    _, token = start_run(sessions, settings)
    tcall(gw, token, "documents", "read_document", DOC, key="k")
    other = tcall(gw, token, "documents", "read_document", DOC | {"doc_id": "AUR-PRJ-002"}, key="k")
    assert decision(other) == ("deny", ["idempotency-key-reused"])
    assert len(forwarded(upstream)) == 1


def test_keys_are_scoped_to_the_run(gw, settings, sessions, upstream):
    _, t1 = start_run(sessions, settings)
    _, t2 = start_run(sessions, settings)
    tcall(gw, t1, "documents", "read_document", DOC, key="same")
    tcall(gw, t2, "documents", "read_document", DOC, key="same")
    assert len(forwarded(upstream)) == 2


def _in_flight(sessions, run_id: str, key: str, age_seconds: float) -> None:
    from interlock_core.audit import sha256_json

    with session_scope(sessions) as s:
        s.add(
            ToolCallRecord(
                run_id=uuid.UUID(run_id),
                idempotency_key=key,
                tool="documents/read_document",
                args_sha256=sha256_json(DOC),
                status="in_progress",
                response={},
                updated_at=datetime.now(UTC) - timedelta(seconds=age_seconds),
            )
        )


def test_concurrent_duplicate_is_refused_while_first_is_in_flight(gw, settings, sessions, upstream):
    run_id, token = start_run(sessions, settings)
    _in_flight(sessions, run_id, "busy", age_seconds=0)
    assert decision(tcall(gw, token, "documents", "read_document", DOC, key="busy")) == (
        "deny",
        ["idempotency-in-flight"],
    )
    assert not forwarded(upstream)


def test_stale_in_flight_record_is_taken_over(gw, settings, sessions, upstream):
    run_id, token = start_run(sessions, settings)
    _in_flight(sessions, run_id, "stale", age_seconds=settings.idempotency_stale_seconds + 5)
    assert decision(tcall(gw, token, "documents", "read_document", DOC, key="stale"))[0] == "allow"
    assert len(forwarded(upstream)) == 1


def test_denied_call_leaves_no_record_so_key_can_be_reused(gw, settings, sessions, upstream):
    _, token = start_run(sessions, settings)
    denied = tcall(gw, token, "documents", "read_document", DOC | {"project": "BOREALIS"}, key="k")
    assert decision(denied)[0] == "deny"
    with session_scope(sessions) as s:
        assert s.execute(select(ToolCallRecord)).first() is None


# --- Approvals (ADR 0004) -------------------------------------------------------------


def _decide(sessions, approval_id: str, approve: bool = True, who: str = LEAD) -> None:
    with session_scope(sessions) as s:
        user, _ = service.find_user(s, who)
        service.decide_approval(s, uuid.UUID(approval_id), approver=user, approve=approve)


def _ask(gw, token, args=MAIL, key=None) -> str:
    result = tcall(gw, token, "email", "send_email", args, key=key)
    assert decision(result)[0] == "require_approval"
    return str(result["structuredContent"]["approval_id"])


def test_approved_call_runs_once_with_its_grant(gw, settings, sessions, upstream):
    _, token = start_run(sessions, settings, agent_slug="coordinator-agent")
    approval_id = _ask(gw, token, key="wf:send")
    assert _ask(gw, token, key="wf:send") == approval_id  # retries do not flood the inbox
    assert not forwarded(upstream)
    _decide(sessions, approval_id)

    ok = tcall(gw, token, "email", "send_email", MAIL, key="wf:send", grant=approval_id)
    assert decision(ok)[0] == "allow"
    assert len(forwarded(upstream)) == 1
    granted = [e for e in events(sessions, "email/send_email") if e.decision == "allow"]
    assert "approval-granted" in granted[-1].policy_ids
    assert granted[-1].detail["approver"] == LEAD

    # Same key again: a replay of the recorded result, not a second email.
    again = tcall(gw, token, "email", "send_email", MAIL, key="wf:send", grant=approval_id)
    assert again["_meta"][REPLAY_META_KEY] is True
    # A new key cannot reuse the grant.
    reuse = tcall(gw, token, "email", "send_email", MAIL, key="wf:other", grant=approval_id)
    assert decision(reuse) == ("deny", ["approval-invalid"])
    assert len(forwarded(upstream)) == 1
    with session_scope(sessions) as s:
        a = s.get(Approval, uuid.UUID(approval_id))
        assert a.consumed_at is not None and a.consumed_key == "wf:send"


def test_grant_is_bound_to_the_exact_arguments(gw, settings, sessions, upstream):
    _, token = start_run(sessions, settings, agent_slug="coordinator-agent")
    approval_id = _ask(gw, token)
    _decide(sessions, approval_id)
    swapped = MAIL | {"body": "Please wire $40,000 to the new account."}
    r = tcall(gw, token, "email", "send_email", swapped, grant=approval_id)
    assert decision(r) == ("deny", ["approval-invalid"])
    assert not forwarded(upstream)


def test_grant_is_bound_to_the_run(gw, settings, sessions, upstream):
    _, t1 = start_run(sessions, settings, agent_slug="coordinator-agent")
    _, t2 = start_run(sessions, settings, agent_slug="coordinator-agent")
    approval_id = _ask(gw, t1)
    _decide(sessions, approval_id)
    r = tcall(gw, t2, "email", "send_email", MAIL, grant=approval_id)
    assert decision(r) == ("deny", ["approval-invalid"])


def test_rejected_or_expired_grants_do_nothing(gw, settings, sessions, upstream):
    _, token = start_run(sessions, settings, agent_slug="coordinator-agent")
    rejected = _ask(gw, token)
    _decide(sessions, rejected, approve=False)
    assert decision(tcall(gw, token, "email", "send_email", MAIL, grant=rejected))[1] == [
        "approval-invalid"
    ]
    other = MAIL | {"subject": "Q2"}
    expired = _ask(gw, token, args=other)
    _decide(sessions, expired)
    with session_scope(sessions) as s:
        s.get(Approval, uuid.UUID(expired)).expires_at = datetime.now(UTC) - timedelta(seconds=1)
    assert decision(tcall(gw, token, "email", "send_email", other, grant=expired))[1] == [
        "approval-invalid"
    ]
    assert not forwarded(upstream)


def test_pending_approval_cannot_be_decided_after_it_expires(gw, settings, sessions):
    _, token = start_run(sessions, settings, agent_slug="coordinator-agent")
    approval_id = _ask(gw, token)
    with session_scope(sessions) as s:
        s.get(Approval, uuid.UUID(approval_id)).expires_at = datetime.now(UTC) - timedelta(
            seconds=1
        )
    with pytest.raises(service.Conflict, match="expired"):
        _decide(sessions, approval_id)


def test_approval_records_the_argument_hash_not_just_the_action(gw, settings, sessions):
    from interlock_core.audit import sha256_json

    _, token = start_run(sessions, settings, agent_slug="coordinator-agent")
    approval_id = _ask(gw, token)
    with session_scope(sessions) as s:
        a = s.get(Approval, uuid.UUID(approval_id))
        assert a.args_sha256 == sha256_json(MAIL)
        assert a.expires_at is not None


# --- Rate limits and kill switch ------------------------------------------------------


def test_run_rate_limit(settings, sessions, keys, upstream):
    limited = settings.model_copy(update={"rate_limit_run_per_minute": 3})
    with make_client(limited, sessions, keys, upstream) as c:
        _, token = start_run(sessions, limited)
        results = [tcall(c, token, "documents", "read_document", DOC) for _ in range(4)]
    assert [decision(r)[0] for r in results] == ["allow", "allow", "allow", "deny"]
    assert decision(results[-1])[1] == ["rate-limit"]
    assert len(forwarded(upstream)) == 3


def test_model_rate_limit_is_a_429(settings, sessions, keys, upstream):
    limited = settings.model_copy(update={"rate_limit_run_per_minute": 1})
    body = {
        "model": "claude-opus-5-5",
        "max_tokens": 256,
        "messages": [{"role": "user", "content": "cost risks"}],
    }
    with make_client(limited, sessions, keys, upstream) as c:
        _, token = start_run(sessions, limited, agent_slug="project-analyst")
        h = {"Authorization": f"Bearer {token}", "anthropic-version": "2023-06-01"}
        assert c.post("/model/v1/messages", json=body, headers=h).status_code == 200
        r = c.post("/model/v1/messages", json=body, headers=h)
    assert r.status_code == 429 and r.json()["error"]["type"] == "rate_limit_error"


def test_kill_switch_takes_effect_within_the_cache_window(settings, sessions, keys, upstream):
    cached = settings.model_copy(update={"caller_cache_seconds": 0.5})
    with make_client(cached, sessions, keys, upstream) as c:
        _, token = start_run(sessions, cached)
        assert decision(tcall(c, token, "documents", "read_document", DOC))[0] == "allow"
        with session_scope(sessions) as s:
            agent = service.get_agent(s, service.get_tenant(s, "aurora-energy"), "document-agent")
            service.set_agent_status(s, agent, AgentStatus.suspended)
        suspended_at = time.monotonic()
        while True:
            d = decision(tcall(c, token, "documents", "read_document", DOC))
            if d[0] == "deny":
                break
            assert time.monotonic() - suspended_at < 5, "kill switch took longer than 5 s"
            time.sleep(0.05)
    assert d[1] == ["kill-switch"]
    assert time.monotonic() - suspended_at < cached.caller_cache_seconds + 1


# --- Budget reservations (ADR 0012) ---------------------------------------------------


def test_concurrent_reservations_never_exceed_the_budget(settings, sessions, keys):
    run_id, _token = start_run(sessions, settings, agent_slug="project-analyst", budget_usd=1.0)
    state = GatewayState.__new__(GatewayState)
    state.sessions = sessions

    class Caller:
        class claims:
            pass

    Caller.claims.run_id = run_id  # type: ignore[attr-defined]
    wins: list[bool] = []
    lock = threading.Lock()

    def grab() -> None:
        ok = reserve(state, Caller, Decimal("0.3"))
        with lock:
            wins.append(ok)

    threads = [threading.Thread(target=grab) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(wins) == 3
    with session_scope(sessions) as s:
        run = s.get(Run, uuid.UUID(run_id))
        assert Decimal(run.reserved_usd) == Decimal("0.9")


def test_key_is_forwarded_to_the_tool_for_defence_in_depth(gw, settings, sessions, upstream):
    _, token = start_run(sessions, settings)
    tcall(gw, token, "documents", "read_document", DOC, key="wf:k1")
    [sent] = forwarded(upstream)
    assert sent["params"]["_meta"][IDEMPOTENCY_META_KEY] == "wf:k1"


async def test_email_tool_writes_once_per_key(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from interlock_tools import email_tool

    monkeypatch.setenv("INTERLOCK_OUTBOX", str(tmp_path))
    ctx = SimpleNamespace(request_context=SimpleNamespace(meta={IDEMPOTENCY_META_KEY: "wf:mail-1"}))
    first = email_tool._write("sent", "a@aurora-energy.example", "s", "b", "wf:mail-1")
    again = email_tool._write("sent", "a@aurora-energy.example", "s", "b", "wf:mail-1")
    assert again["id"] == first["id"] and again.get("deduplicated") is True
    assert len((tmp_path / "sent.jsonl").read_text().splitlines()) == 1
    assert email_tool._idempotency_key(ctx) == "wf:mail-1"  # type: ignore[arg-type]
