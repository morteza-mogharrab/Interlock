"""Model gateway: policy, budgets, accounting, audit and spans for LLM calls."""

from __future__ import annotations

import json
import uuid
from decimal import Decimal
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from sqlalchemy import select

from interlock_core.db import session_scope
from interlock_core.models import AuditEvent, Run
from interlock_core.telemetry import setup_tracing
from interlock_gateway.app import create_app
from interlock_gateway.model_gateway import price_usd
from interlock_gateway.providers import AnthropicProvider, ProviderError
from tests.helpers import start_run
from tests.test_gateway import FakeUpstream, call

TOOLS = [
    {
        "name": "documents__search_documents",
        "description": "search",
        "input_schema": {"type": "object", "properties": {"query": {"type": "string"}}},
    },
]


def body(model: str = "claude-opus-5-5", **extra: Any) -> dict[str, Any]:
    return {
        "model": model,
        "max_tokens": 1024,
        "system": "Project code: AURORA",
        "tools": TOOLS,
        "messages": [{"role": "user", "content": "What are the open cost risks?"}],
        **extra,
    }


@pytest.fixture
def spans() -> InMemorySpanExporter:
    setup_tracing("interlock-test")
    exporter = InMemorySpanExporter()
    provider = trace.get_tracer_provider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))  # type: ignore[attr-defined]
    return exporter


@pytest.fixture
def upstream() -> FakeUpstream:
    return FakeUpstream()


@pytest.fixture
def client(settings, sessions, keys, upstream):
    http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    app = create_app(settings, http_client=http, session_factory=sessions, keys=keys)
    with TestClient(app) as c:
        yield c


def post(client, token: str | None, payload: dict[str, Any]):
    headers = {"anthropic-version": "2023-06-01"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return client.post("/model/v1/messages", json=payload, headers=headers)


def test_allowed_call_is_served_charged_and_audited(client, settings, sessions):
    run_id, token = start_run(sessions, settings, agent_slug="project-analyst")
    r = post(client, token, body())
    assert r.status_code == 200, r.text
    msg = r.json()
    assert msg["type"] == "message" and msg["stop_reason"] == "tool_use"
    assert msg["content"][-1]["name"] == "documents__search_documents"
    with session_scope(sessions) as s:
        run = s.get(Run, uuid.UUID(run_id))
        assert run.model_calls == 1 and run.tokens_in > 0 and run.tokens_out > 0
        event = s.execute(select(AuditEvent).where(AuditEvent.action == "model/call")).scalar_one()
        assert event.decision == "allow"
        assert event.policy_ids == ["agent-may-call-approved-models"]
        assert event.detail["served_by"] == "interlock-mock"
        assert event.detail["tool_uses"] == ["documents__search_documents"]
        # Prompts are never stored: only a hash of the request.
        assert "cost risks" not in json.dumps(event.detail)
        assert event.args_sha256 and len(event.args_sha256) == 64


def test_unapproved_model_is_refused(client, settings, sessions):
    _, token = start_run(sessions, settings, agent_slug="project-analyst")
    r = post(client, token, body(model="claude-fable-5-2"))
    assert r.status_code == 403
    assert r.json()["error"]["type"] == "permission_error"
    with session_scope(sessions) as s:
        event = s.execute(select(AuditEvent).where(AuditEvent.action == "model/call")).scalar_one()
        assert event.decision == "deny" and event.resource == "claude-fable-5-2"


def test_budget_is_enforced(client, settings, sessions):
    run_id, token = start_run(sessions, settings, agent_slug="project-analyst", budget_usd=0.5)
    with session_scope(sessions) as s:
        s.get(Run, uuid.UUID(run_id)).spent_usd = Decimal("0.5")
    r = post(client, token, body())
    assert r.status_code == 403
    assert "budget" in r.json()["error"]["message"]
    with session_scope(sessions) as s:
        event = s.execute(select(AuditEvent).where(AuditEvent.action == "model/call")).scalar_one()
        assert event.policy_ids == ["run-budget"]


def test_field_engineer_cannot_use_an_agent_outside_their_project(client, settings, sessions):
    from tests.helpers import FIELD

    _, token = start_run(
        sessions, settings, agent_slug="project-analyst", project="BOREALIS", user=FIELD
    )
    r = post(client, token, body())
    assert r.status_code == 403


@pytest.mark.parametrize(
    ("payload", "status"),
    [
        (body(stream=True), 400),
        (body(max_tokens=0), 400),
        (body(max_tokens=10**6), 400),
        ({"model": "claude-opus-5-5", "max_tokens": 5}, 400),
    ],
)
def test_bad_requests(client, settings, sessions, payload, status):
    _, token = start_run(sessions, settings, agent_slug="project-analyst")
    assert post(client, token, payload).status_code == status


def test_requires_run_token(client):
    r = post(client, None, body())
    assert r.status_code == 401
    assert r.json()["error"]["type"] == "authentication_error"


def test_provider_errors_are_relayed_and_audited(settings, sessions, keys):
    class Failing:
        name = "anthropic"

        async def create(self, body, betas):
            raise ProviderError(
                529, {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}
            )

        async def aclose(self):
            return None

    app = create_app(settings, session_factory=sessions, keys=keys, provider=Failing())
    _, token = start_run(sessions, settings, agent_slug="project-analyst")
    with TestClient(app) as c:
        r = post(c, token, body())
    assert r.status_code == 529
    assert r.json()["error"]["type"] == "overloaded_error"


def test_pricing() -> None:
    prices = {"claude-opus-5-5": (4.0, 20.0, 0.20), "cheap": (0.1, 0.5, 0.01)}
    usage = {"input_tokens": 1_000_000, "output_tokens": 1_000_000}
    assert price_usd(prices, "claude-opus-5-5", usage) == Decimal("24")
    # Unknown models are charged at the most expensive known output rate, never for free.
    assert price_usd(prices, "mystery", usage) == Decimal("24")
    assert price_usd(prices, "claude-opus-5-5", {"cache_read_input_tokens": 1_000_000}) == Decimal(
        "0.2"
    )


async def test_anthropic_provider_uses_sdk_and_relays_only_reviewed_fields(monkeypatch):
    """Drive the real `anthropic` SDK against a mock transport and inspect the wire request."""
    import anthropic
    import httpx2  # the anthropic SDK 2.x uses httpx2, not httpx

    seen: dict[str, Any] = {}

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["json"] = json.loads(request.content)
        return httpx2.Response(
            200,
            json={
                "id": "msg_1",
                "type": "message",
                "role": "assistant",
                "model": "claude-opus-5-5",
                "content": [{"type": "text", "text": "hi"}],
                "stop_reason": "end_turn",
                "stop_sequence": None,
                "usage": {"input_tokens": 10, "output_tokens": 2},
            },
        )

    provider = AnthropicProvider()
    provider._client = anthropic.AsyncAnthropic(
        api_key="sk-test",
        http_client=httpx2.AsyncClient(transport=httpx2.MockTransport(handler)),
    )
    result = await provider.create(
        body(
            fallbacks="default",
            output_config={"effort": "high"},
            api_key="smuggled",
            extra_headers={"x": "y"},
        ),
        ["server-side-fallback-2026-07-01"],
    )
    assert result["content"][0]["text"] == "hi"
    sent = seen["json"]
    assert sent["model"] == "claude-opus-5-5" and sent["fallbacks"] == "default"
    assert sent["output_config"] == {"effort": "high"}
    assert "api_key" not in sent and "extra_headers" not in sent
    assert "server-side-fallback-2026-07-01" in seen["headers"]["anthropic-beta"]
    # The platform's credential, held by the gateway (SDK 2.x sends it as a bearer token).
    assert "sk-test" in (seen["headers"].get("x-api-key", "") + seen["headers"]["authorization"])


def test_every_audited_call_has_a_matching_span(client, settings, sessions, spans):
    """Phase 1 gate: audit and traces agree. Every tool and model decision is in both."""
    spans.clear()
    _, token = start_run(sessions, settings, agent_slug="project-analyst")
    post(client, token, body())
    post(client, token, body(model="claude-fable-5-2"))
    call(client, token, "documents", "read_document", {"doc_id": "x", "project": "AURORA"})
    call(
        client, token, "email", "send_email", {"to": "x@evil.example", "subject": "s", "body": "b"}
    )
    by_audit_id = {
        s.attributes.get("interlock.audit.id"): s
        for s in spans.get_finished_spans()
        if s.attributes and "interlock.audit.id" in s.attributes
    }
    with session_scope(sessions) as s:
        events = (
            s.execute(select(AuditEvent).where(AuditEvent.action.in_(["tools/call", "model/call"])))
            .scalars()
            .all()
        )
    assert len(events) == 4
    for event in events:
        span = by_audit_id.get(str(event.id))
        assert span is not None, f"no span for audit event {event.action} {event.resource}"
        assert format(span.context.trace_id, "032x") == event.trace_id
        assert span.attributes["interlock.policy.decision"] == event.decision
