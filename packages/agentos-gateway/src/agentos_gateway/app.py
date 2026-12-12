"""The mediation gateway HTTP app.

``POST /mcp/{server}`` accepts MCP 2026-07-28 Streamable HTTP requests from agents and
relays them to the named upstream tool server, but only after:

1. the run token is verified and the run is still active (identity),
2. the ``Mcp-Method`` / ``Mcp-Name`` headers match the JSON-RPC body (no smuggling),
3. Cedar policy allows the call, possibly subject to approval (authorization),
4. an audit row is chained and a span is recorded (accountability).

The agent's own token never reaches the tool server, and tool results are labelled as
untrusted content before they go back to the agent. Methods the gateway does not
understand are refused: deny by default.
"""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from agentos_core import audit
from agentos_core.config import Settings, get_settings
from agentos_core.db import make_engine, make_session_factory, session_scope
from agentos_core.models import Approval
from agentos_core.telemetry import (
    AGENTOS_AUDIT_ID,
    AGENTOS_DECISION,
    AGENTOS_ON_BEHALF_OF,
    AGENTOS_POLICY_IDS,
    AGENTOS_PROJECT,
    GEN_AI_AGENT_ID,
    GEN_AI_AGENT_NAME,
    GEN_AI_CONVERSATION_ID,
    GEN_AI_OPERATION_NAME,
    GEN_AI_TOOL_NAME,
    current_trace_id,
    get_tracer,
    setup_tracing,
)
from agentos_core.tokens import TokenError, verify_run_token
from agentos_gateway.policy import Decision, Effect, PolicyEngine
from agentos_gateway.registry import CallerContext, RegistryError, load_caller

log = logging.getLogger("agentos.gateway")
tracer = get_tracer("agentos.gateway")

# Methods relayed without a policy decision: protocol plumbing with no side effects.
PASSTHROUGH_METHODS = frozenset({"server/discover", "initialize", "ping"})
# Headers we forward upstream. Everything else, including Authorization, is dropped.
FORWARD_HEADERS = ("content-type", "accept", "mcp-protocol-version", "mcp-method", "mcp-name")

TRUST_META_KEY = "io.agentos/trust"
SOURCE_META_KEY = "io.agentos/source"
DECISION_META_KEY = "io.agentos/decision"

JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
GATEWAY_REFUSED = -32003


@dataclass
class GatewayState:
    settings: Settings
    policy: PolicyEngine
    sessions: sessionmaker[Session]
    http: httpx.AsyncClient
    upstreams: dict[str, str]


def create_app(
    settings: Settings | None = None,
    *,
    http_client: httpx.AsyncClient | None = None,
    session_factory: sessionmaker[Session] | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    setup_tracing(f"{settings.otel_service_name}-gateway")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        own_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        factory = session_factory or make_session_factory(make_engine(settings.database_url))
        app.state.gw = GatewayState(
            settings=settings,
            policy=PolicyEngine(settings.policy_dir),
            sessions=factory,
            http=client,
            upstreams=settings.tool_server_map(),
        )
        log.info("gateway ready; upstream servers: %s", sorted(app.state.gw.upstreams))
        try:
            yield
        finally:
            if own_client:
                await client.aclose()

    app = FastAPI(title="AgentOS gateway", version="0.1.0", lifespan=lifespan)

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz")
    async def readyz(request: Request) -> JSONResponse:
        gw: GatewayState = request.app.state.gw
        try:
            with session_scope(gw.sessions) as s:
                s.execute(text("SELECT 1"))
        except Exception as exc:  # pragma: no cover - depends on infra
            return JSONResponse({"status": "db unavailable", "error": str(exc)}, status_code=503)
        return JSONResponse({"status": "ready", "policies": len(gw.policy.guard.ids)})

    @app.post("/mcp/{server}")
    async def mcp_endpoint(server: str, request: Request) -> JSONResponse:
        gw: GatewayState = request.app.state.gw
        return await handle_mcp(gw, server, request)

    return app


# --------------------------------------------------------------------------------------


def _rpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


def _http_error(status: int, message: str) -> JSONResponse:
    headers = {"WWW-Authenticate": 'Bearer realm="agentos"'} if status == 401 else None
    return JSONResponse({"error": message}, status_code=status, headers=headers)


async def handle_mcp(gw: GatewayState, server: str, request: Request) -> JSONResponse:
    # 1. Identity -----------------------------------------------------------------
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        return _http_error(401, "missing bearer run token")
    try:
        claims = verify_run_token(gw.settings, auth[7:].strip())
    except TokenError as exc:
        return _http_error(401, f"invalid run token: {exc}")
    try:
        with session_scope(gw.sessions) as s:
            caller = load_caller(s, claims)
    except RegistryError as exc:
        return _http_error(403, str(exc))

    upstream = gw.upstreams.get(server)
    if upstream is None:
        return _http_error(404, f"unknown tool server {server!r}")

    # 2. Request shape ------------------------------------------------------------
    try:
        body = json.loads(await request.body())
    except json.JSONDecodeError:
        return JSONResponse(_rpc_error(None, -32700, "parse error"), status_code=400)
    if not isinstance(body, dict) or body.get("jsonrpc") != "2.0" or "method" not in body:
        # Batches are refused: one decision, one audit row, per request.
        return JSONResponse(
            _rpc_error(None, JSONRPC_INVALID_REQUEST, "single JSON-RPC request required"),
            status_code=400,
        )
    method: str = body["method"]
    req_id = body.get("id")
    params = body.get("params") or {}
    if not isinstance(params, dict):
        return JSONResponse(_rpc_error(req_id, JSONRPC_INVALID_PARAMS, "params must be object"))

    header_method = request.headers.get("mcp-method")
    if header_method is not None and header_method != method:
        return JSONResponse(
            _rpc_error(req_id, JSONRPC_INVALID_REQUEST, "Mcp-Method header does not match body"),
            status_code=400,
        )
    header_name = request.headers.get("mcp-name")
    if header_name is not None and method == "tools/call" and header_name != params.get("name"):
        return JSONResponse(
            _rpc_error(req_id, JSONRPC_INVALID_REQUEST, "Mcp-Name header does not match body"),
            status_code=400,
        )

    # 3. Route by method ----------------------------------------------------------
    if method.startswith("notifications/"):
        await _forward(gw, upstream, request, body)
        return JSONResponse(None, status_code=202)
    if method in PASSTHROUGH_METHODS:
        return JSONResponse(await _forward(gw, upstream, request, body))
    if method == "tools/list":
        return JSONResponse(await _tools_list(gw, server, upstream, request, body, caller))
    if method == "tools/call":
        return JSONResponse(await _tools_call(gw, server, upstream, request, body, caller))

    _audit(
        gw,
        caller,
        action=method,
        resource=server,
        decision=Decision(Effect.deny),
        detail={"reason": "method not supported by gateway"},
    )
    return JSONResponse(
        _rpc_error(req_id, JSONRPC_METHOD_NOT_FOUND, f"method {method!r} is not permitted")
    )


def _base_context(caller: CallerContext) -> dict[str, Any]:
    c = caller.claims
    return {"project": c.project, "on_behalf_of": c.on_behalf_of, "run_id": c.run_id}


async def _tools_list(
    gw: GatewayState,
    server: str,
    upstream: str,
    request: Request,
    body: dict[str, Any],
    caller: CallerContext,
) -> dict[str, Any]:
    response = await _forward(gw, upstream, request, body)
    result = response.get("result")
    if not isinstance(result, dict) or not isinstance(result.get("tools"), list):
        return response
    visible: list[dict[str, Any]] = []
    hidden: list[str] = []
    ctx = _base_context(caller)
    for tool in result["tools"]:
        name = f"{server}/{tool.get('name')}"
        if gw.policy.decide(caller.agent, "list_tool", gw.policy.tool_facts(name), ctx).allowed:
            visible.append(tool)
        else:
            hidden.append(name)
    result["tools"] = visible
    # A filtered list is per-caller: never let a cache share it across agents.
    if "cacheScope" in result:
        result["cacheScope"] = "private"
    _audit(
        gw,
        caller,
        action="tools/list",
        resource=server,
        decision=Decision(Effect.allow, ("agent-may-use-registered-tools",)),
        detail={"visible": [f"{server}/{t.get('name')}" for t in visible], "hidden": hidden},
    )
    return response


async def _tools_call(
    gw: GatewayState,
    server: str,
    upstream: str,
    request: Request,
    body: dict[str, Any],
    caller: CallerContext,
) -> dict[str, Any]:
    req_id = body.get("id")
    params = body.get("params") or {}
    tool_name = params.get("name")
    arguments = params.get("arguments") or {}
    if not isinstance(tool_name, str) or not isinstance(arguments, dict):
        return _rpc_error(req_id, JSONRPC_INVALID_PARAMS, "tools/call needs name and arguments")
    full_name = f"{server}/{tool_name}"
    facts = gw.policy.tool_facts(full_name)
    context = _base_context(caller) | gw.policy.derive_context(full_name, arguments)
    args_hash = audit.sha256_json(arguments)

    with tracer.start_as_current_span(f"execute_tool {full_name}") as span:
        span.set_attribute(GEN_AI_OPERATION_NAME, "execute_tool")
        span.set_attribute(GEN_AI_TOOL_NAME, full_name)
        span.set_attribute(GEN_AI_AGENT_ID, caller.claims.agent_id)
        span.set_attribute(GEN_AI_AGENT_NAME, caller.agent.slug)
        span.set_attribute(GEN_AI_CONVERSATION_ID, caller.claims.run_id)
        span.set_attribute(AGENTOS_ON_BEHALF_OF, caller.claims.on_behalf_of)
        span.set_attribute(AGENTOS_PROJECT, caller.claims.project)

        decision = gw.policy.decide(caller.agent, "invoke_tool", facts, context)
        span.set_attribute(AGENTOS_DECISION, decision.effect.value)
        span.set_attribute(AGENTOS_POLICY_IDS, list(decision.policy_ids))

        if decision.effect is Effect.deny:
            event_id = _audit(
                gw,
                caller,
                action="tools/call",
                resource=full_name,
                decision=decision,
                args_sha256=args_hash,
                detail={"context": context, "errors": list(decision.errors)},
            )
            span.set_attribute(AGENTOS_AUDIT_ID, event_id)
            return _refusal(
                req_id,
                full_name,
                decision,
                event_id,
                "Denied by policy. Do not retry this call with the same intent.",
            )

        if decision.effect is Effect.require_approval:
            approval_id = _create_approval(gw, caller, full_name, arguments, decision)
            event_id = _audit(
                gw,
                caller,
                action="tools/call",
                resource=full_name,
                decision=decision,
                args_sha256=args_hash,
                detail={"context": context, "approval_id": approval_id},
            )
            span.set_attribute(AGENTOS_AUDIT_ID, event_id)
            return _refusal(
                req_id,
                full_name,
                decision,
                event_id,
                "This action needs human approval. A request was filed; "
                "the action was not performed.",
                approval_id=approval_id,
            )

        response = await _forward(gw, upstream, request, body)
        result = response.get("result")
        if isinstance(result, dict):
            meta = result.setdefault("_meta", {})
            if isinstance(meta, dict):
                meta[TRUST_META_KEY] = "untrusted"
                meta[SOURCE_META_KEY] = full_name
                meta[DECISION_META_KEY] = "allow"
        event_id = _audit(
            gw,
            caller,
            action="tools/call",
            resource=full_name,
            decision=decision,
            args_sha256=args_hash,
            result_sha256=audit.sha256_json(
                result if result is not None else response.get("error")
            ),
            detail={"context": context, "upstream_error": response.get("error") is not None},
        )
        span.set_attribute(AGENTOS_AUDIT_ID, event_id)
        return response


def _refusal(
    req_id: Any,
    tool: str,
    decision: Decision,
    audit_id: str,
    message: str,
    approval_id: str | None = None,
) -> dict[str, Any]:
    """A tool result the model can read and reason about, rather than a transport error."""
    structured: dict[str, Any] = {
        "agentos_decision": decision.effect.value,
        "tool": tool,
        "policy_ids": list(decision.policy_ids),
        "audit_id": audit_id,
    }
    if approval_id:
        structured["approval_id"] = approval_id
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {
            "content": [{"type": "text", "text": f"[AgentOS] {message} ({tool})"}],
            "structuredContent": structured,
            "isError": True,
            # MCP 2026-07-28: results declare whether they are final (MRTR, SEP-2322).
            "resultType": "complete",
            "_meta": {DECISION_META_KEY: decision.effect.value},
        },
    }


async def _forward(
    gw: GatewayState, upstream: str, request: Request, body: dict[str, Any]
) -> dict[str, Any]:
    headers = {k: v for k in FORWARD_HEADERS if (v := request.headers.get(k)) is not None}
    headers.setdefault("content-type", "application/json")
    headers["accept"] = "application/json, text/event-stream"
    try:
        resp = await gw.http.post(upstream, json=body, headers=headers)
    except httpx.HTTPError as exc:
        log.warning("upstream %s unreachable: %s", upstream, exc)
        return _rpc_error(body.get("id"), -32000, "tool server unavailable")
    if resp.status_code == 202 or not resp.content:
        return {}
    if resp.headers.get("content-type", "").startswith("text/event-stream"):
        return _last_sse_message(resp.text, body.get("id"))
    try:
        data = resp.json()
    except ValueError:
        return _rpc_error(body.get("id"), -32000, f"tool server returned HTTP {resp.status_code}")
    return data if isinstance(data, dict) else _rpc_error(body.get("id"), -32000, "bad response")


def _last_sse_message(stream: str, req_id: Any) -> dict[str, Any]:
    found: dict[str, Any] | None = None
    for line in stream.splitlines():
        if line.startswith("data:"):
            try:
                msg = json.loads(line[5:].strip())
            except json.JSONDecodeError:
                continue
            if isinstance(msg, dict) and msg.get("id") == req_id:
                found = msg
    return found or _rpc_error(req_id, -32000, "no response in event stream")


def _audit(
    gw: GatewayState,
    caller: CallerContext,
    *,
    action: str,
    resource: str,
    decision: Decision,
    args_sha256: str | None = None,
    result_sha256: str | None = None,
    detail: dict[str, Any] | None = None,
) -> str:
    c = caller.claims
    with session_scope(gw.sessions) as s:
        event = audit.append(
            s,
            audit.AuditRecord(
                tenant=c.tenant,
                run_id=c.run_id,
                agent=c.principal,
                agent_version=c.agent_version,
                on_behalf_of=c.on_behalf_of,
                action=action,
                resource=resource,
                decision=decision.effect.value,
                policy_ids=decision.policy_ids,
                args_sha256=args_sha256,
                result_sha256=result_sha256,
                detail=detail,
                trace_id=current_trace_id(),
            ),
        )
        return str(event.id)


def _create_approval(
    gw: GatewayState,
    caller: CallerContext,
    tool: str,
    arguments: dict[str, Any],
    decision: Decision,
) -> str:
    with session_scope(gw.sessions) as s:
        approval = Approval(
            id=uuid.uuid4(),
            run_id=uuid.UUID(caller.claims.run_id),
            action=tool,
            request={"arguments": arguments},
            reason=", ".join(decision.policy_ids),
        )
        s.add(approval)
        s.flush()
        return str(approval.id)
