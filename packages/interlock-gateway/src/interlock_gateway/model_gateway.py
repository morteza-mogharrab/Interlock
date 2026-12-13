"""Model gateway: ``POST /model/v1/messages`` (ADR 0012).

Agents point the official Anthropic SDK at the gateway::

    client = anthropic.AsyncAnthropic(base_url=f"{gateway}/model", auth_token=run_token)

and the gateway, for every call:

1. verifies the run token and re-checks the run, agent and human (same as tool calls),
2. asks Cedar whether this agent may call this model for this human (``call_model``),
3. refuses once the run has spent its budget,
4. forwards to the provider with the platform's credentials, never the agent's,
5. charges tokens and cost to the run, writes an audit row and a GenAI ``chat`` span.

Prompts and completions are not stored or logged; only their hashes reach the audit row.
"""

from __future__ import annotations

import json
import logging
import uuid
from decimal import Decimal
from typing import Any

from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy import select, update

from interlock_core import audit
from interlock_core.db import session_scope
from interlock_core.models import Run
from interlock_core.policy import Decision, Effect, ModelFacts
from interlock_core.telemetry import (
    GEN_AI_AGENT_ID,
    GEN_AI_AGENT_NAME,
    GEN_AI_CONVERSATION_ID,
    GEN_AI_OPERATION_NAME,
    GEN_AI_PROVIDER_NAME,
    GEN_AI_REQUEST_MODEL,
    GEN_AI_RESPONSE_FINISH_REASONS,
    GEN_AI_RESPONSE_MODEL,
    GEN_AI_USAGE_INPUT_TOKENS,
    GEN_AI_USAGE_OUTPUT_TOKENS,
    INTERLOCK_AUDIT_ID,
    INTERLOCK_COST_USD,
    INTERLOCK_DECISION,
    INTERLOCK_ON_BEHALF_OF,
    INTERLOCK_POLICY_IDS,
    INTERLOCK_PROJECT,
    INTERLOCK_RUN_SPENT_USD,
    get_tracer,
)
from interlock_gateway.common import (
    AuthFailure,
    GatewayState,
    authenticate,
    base_context,
    rate_limited,
    record_audit,
)
from interlock_gateway.providers import ALLOWED_BETAS, ProviderError
from interlock_gateway.registry import fresh_for

log = logging.getLogger("interlock.gateway.model")
tracer = get_tracer("interlock.gateway")

RUN_BUDGET = "run-budget"
RATE_LIMIT = "rate-limit"
MAX_TOKENS_CAP = 32_000


def _error(status: int, kind: str, message: str) -> JSONResponse:
    """Anthropic-shaped errors, so the SDK raises the matching exception class."""
    return JSONResponse(
        {"type": "error", "error": {"type": kind, "message": message}}, status_code=status
    )


def price_usd(
    prices: dict[str, tuple[float, float, float]], model: str, usage: dict[str, Any]
) -> Decimal:
    """Cost of one call. Unknown models are charged at the most expensive known rate."""
    if model in prices:
        p_in, p_out, p_cache = prices[model]
    else:
        p_in, p_out, p_cache = max(prices.values(), key=lambda t: t[1])
    tokens_in = int(usage.get("input_tokens") or 0)
    tokens_out = int(usage.get("output_tokens") or 0)
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_write = int(usage.get("cache_creation_input_tokens") or 0)
    micro = tokens_in * p_in + tokens_out * p_out + cache_read * p_cache + cache_write * p_in * 1.25
    return (Decimal(str(micro)) / Decimal(1_000_000)).quantize(Decimal("0.000001"))


def estimate_usd(
    prices: dict[str, tuple[float, float, float]],
    model: str,
    body: dict[str, Any],
    max_tokens: int,
) -> Decimal:
    """Worst-case cost of a call: every input character a token is too pessimistic, so
    assume ~3 characters per token for input and the full max_tokens for output."""
    approx_in = len(json.dumps(body, default=str)) // 3
    return price_usd(prices, model, {"input_tokens": approx_in, "output_tokens": max_tokens})


def reserve(gw: GatewayState, caller: Any, amount: Decimal) -> bool:
    """Atomically hold ``amount`` against the run's budget. False if it does not fit."""
    with session_scope(gw.sessions) as s:
        result = s.execute(
            update(Run)
            .where(
                Run.id == uuid.UUID(caller.claims.run_id),
                Run.spent_usd + Run.reserved_usd + amount <= Run.budget_usd,
            )
            .values(reserved_usd=Run.reserved_usd + amount)
        )
        return bool(getattr(result, "rowcount", 0))


def settle(
    gw: GatewayState,
    caller: Any,
    reserved: Decimal,
    cost: Decimal,
    counts: tuple[int, int] | None,
) -> Decimal:
    """Release the reservation and charge the real cost. Returns the run's new spend."""
    run_id = uuid.UUID(caller.claims.run_id)
    values: dict[str, Any] = {
        "reserved_usd": Run.reserved_usd - reserved,
        "spent_usd": Run.spent_usd + cost,
    }
    if counts is not None:
        values |= {
            "tokens_in": Run.tokens_in + counts[0],
            "tokens_out": Run.tokens_out + counts[1],
            "model_calls": Run.model_calls + 1,
        }
    with session_scope(gw.sessions) as s:
        s.execute(update(Run).where(Run.id == run_id).values(**values))
        spent = s.execute(select(Run.spent_usd).where(Run.id == run_id)).scalar_one()
    return Decimal(str(spent))


def _agent_token(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    # The SDK sends x-api-key when configured with api_key=...; accept the run token there.
    return request.headers.get("x-api-key")


async def handle_messages(gw: GatewayState, request: Request) -> JSONResponse:
    try:
        caller = authenticate(gw, _agent_token(request))
    except AuthFailure as exc:
        return _error(
            exc.status,
            "authentication_error" if exc.status == 401 else "permission_error",
            exc.message,
        )
    raw = await request.body()
    if len(raw) > gw.settings.model_max_request_bytes:
        return _error(413, "request_too_large", "request too large")
    try:
        body = json.loads(raw)
    except json.JSONDecodeError:
        return _error(400, "invalid_request_error", "body must be JSON")
    if not isinstance(body, dict):
        return _error(400, "invalid_request_error", "body must be an object")
    if body.get("stream"):
        return _error(400, "invalid_request_error", "streaming is not relayed in this release")
    model = body.get("model")
    max_tokens = body.get("max_tokens")
    if not isinstance(model, str) or not isinstance(body.get("messages"), list):
        return _error(400, "invalid_request_error", "model and messages are required")
    if not isinstance(max_tokens, int) or not 0 < max_tokens <= MAX_TOKENS_CAP:
        return _error(400, "invalid_request_error", f"max_tokens must be 1..{MAX_TOKENS_CAP}")

    betas = [
        b.strip()
        for b in request.headers.get("anthropic-beta", "").split(",")
        if b.strip() in ALLOWED_BETAS
    ]
    engine = gw.policies.engine_for(caller.claims.tenant, fresh_for(caller.claims.issued_at))
    request_hash = audit.sha256_json(body)

    with tracer.start_as_current_span(f"chat {model}") as span:
        span.set_attribute(GEN_AI_OPERATION_NAME, "chat")
        span.set_attribute(GEN_AI_PROVIDER_NAME, gw.provider.name)
        span.set_attribute(GEN_AI_REQUEST_MODEL, model)
        span.set_attribute(GEN_AI_AGENT_ID, caller.claims.agent_id)
        span.set_attribute(GEN_AI_AGENT_NAME, caller.agent.slug)
        span.set_attribute(GEN_AI_CONVERSATION_ID, caller.claims.run_id)
        span.set_attribute(INTERLOCK_ON_BEHALF_OF, caller.claims.on_behalf_of)
        span.set_attribute(INTERLOCK_PROJECT, caller.claims.project)

        decision = engine.decide_model(
            caller.agent, caller.user, ModelFacts(model, gw.provider.name), base_context(caller)
        )
        if decision.effect is Effect.require_approval:
            # Model calls cannot wait for a human; an approval rule on a model is a denial.
            decision = Decision(Effect.deny, decision.policy_ids, decision.errors)
        reserved = Decimal(0)
        if decision.allowed and rate_limited(gw, caller):
            span.set_attribute(INTERLOCK_DECISION, "deny")
            event_id = record_audit(
                gw,
                caller,
                action="model/call",
                resource=model,
                decision=Decision(Effect.deny, (RATE_LIMIT,)),
                args_sha256=request_hash,
            )
            span.set_attribute(INTERLOCK_AUDIT_ID, event_id)
            return _error(429, "rate_limit_error", f"[Interlock] rate limit (audit {event_id})")
        if decision.allowed:
            # Reserve the worst case before calling, so concurrent calls cannot overspend.
            reserved = estimate_usd(gw.settings.model_prices(), model, body, max_tokens)
            if not reserve(gw, caller, reserved):
                decision = Decision(Effect.deny, (RUN_BUDGET,))
        span.set_attribute(INTERLOCK_DECISION, decision.effect.value)
        span.set_attribute(INTERLOCK_POLICY_IDS, list(decision.policy_ids))

        if not decision.allowed:
            event_id = record_audit(
                gw,
                caller,
                action="model/call",
                resource=model,
                decision=decision,
                args_sha256=request_hash,
                detail={
                    "spent_usd": str(caller.spent_usd),
                    "budget_usd": str(caller.budget_usd),
                    "errors": list(decision.errors),
                },
            )
            span.set_attribute(INTERLOCK_AUDIT_ID, event_id)
            reason = (
                "run budget exhausted"
                if decision.policy_ids == (RUN_BUDGET,)
                else f"model {model!r} denied by {', '.join(decision.policy_ids) or 'default deny'}"
            )
            return _error(403, "permission_error", f"[Interlock] {reason} (audit {event_id})")

        try:
            response = await gw.provider.create(body, betas)
        except ProviderError as exc:
            settle(gw, caller, reserved, Decimal(0), counts=None)
            event_id = record_audit(
                gw,
                caller,
                action="model/call",
                resource=model,
                decision=decision,
                args_sha256=request_hash,
                detail={"provider_status": exc.status},
            )
            span.set_attribute(INTERLOCK_AUDIT_ID, event_id)
            return JSONResponse(exc.body, status_code=exc.status)

        usage = response.get("usage") or {}
        served_by = str(response.get("model") or model)
        cost = price_usd(gw.settings.model_prices(), served_by, usage)
        tokens_in = int(usage.get("input_tokens") or 0) + int(
            usage.get("cache_read_input_tokens") or 0
        )
        tokens_out = int(usage.get("output_tokens") or 0)
        spent = settle(gw, caller, reserved, cost, counts=(tokens_in, tokens_out))
        stop_reason = response.get("stop_reason")
        event_id = record_audit(
            gw,
            caller,
            action="model/call",
            resource=model,
            decision=decision,
            args_sha256=request_hash,
            result_sha256=audit.sha256_json(response.get("content")),
            detail={
                "served_by": served_by,
                "provider": gw.provider.name,
                "stop_reason": stop_reason,
                "input_tokens": tokens_in,
                "output_tokens": tokens_out,
                "cost_usd": str(cost),
                "run_spent_usd": str(spent),
                "tool_uses": [
                    b.get("name")
                    for b in response.get("content") or []
                    if isinstance(b, dict) and b.get("type") == "tool_use"
                ],
            },
        )
        span.set_attribute(GEN_AI_RESPONSE_MODEL, served_by)
        span.set_attribute(GEN_AI_USAGE_INPUT_TOKENS, tokens_in)
        span.set_attribute(GEN_AI_USAGE_OUTPUT_TOKENS, tokens_out)
        span.set_attribute(GEN_AI_RESPONSE_FINISH_REASONS, [str(stop_reason)])
        span.set_attribute(INTERLOCK_COST_USD, float(cost))
        span.set_attribute(INTERLOCK_RUN_SPENT_USD, float(spent))
        span.set_attribute(INTERLOCK_AUDIT_ID, event_id)
        return JSONResponse(response)
