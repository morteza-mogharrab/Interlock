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
from sqlalchemy import update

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
    record_audit,
)
from interlock_gateway.providers import ALLOWED_BETAS, ProviderError

log = logging.getLogger("interlock.gateway.model")
tracer = get_tracer("interlock.gateway")

RUN_BUDGET = "run-budget"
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
    try:
        body = json.loads(await request.body())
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
    engine = gw.policies.engine_for(caller.claims.tenant)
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
        if decision.allowed and caller.spent_usd >= caller.budget_usd:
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
        with session_scope(gw.sessions) as s:
            s.execute(
                update(Run)
                .where(Run.id == uuid.UUID(caller.claims.run_id))
                .values(
                    spent_usd=Run.spent_usd + cost,
                    tokens_in=Run.tokens_in + tokens_in,
                    tokens_out=Run.tokens_out + tokens_out,
                    model_calls=Run.model_calls + 1,
                )
            )
        spent = caller.spent_usd + cost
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
