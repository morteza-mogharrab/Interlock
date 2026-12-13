"""The mediation gateway HTTP app.

``POST /mcp/{server}`` accepts MCP 2026-07-28 Streamable HTTP requests from agents and
relays them to the named upstream tool server, but only after:

1. the run token (RS256, verified against the control plane's JWKS) is valid and the run,
   agent and human are still in good standing (identity),
2. the ``Mcp-Method`` / ``Mcp-Name`` headers match the JSON-RPC body (no smuggling),
3. the tool is registered and its live manifest matches the approved hash (supply chain),
4. Cedar policy allows the call, possibly subject to approval (authorization),
5. an audit row is chained and a span is recorded (accountability).

``POST /model/v1/messages`` is the model gateway (see :mod:`interlock_gateway.model_gateway`).

The agent's own token never reaches a tool server, and tool results are labelled as
untrusted content before they go back to the agent. Methods the gateway does not
understand are refused: deny by default.
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy import select, text

from interlock_core import __version__, audit, content
from interlock_core.config import Settings, get_settings
from interlock_core.db import make_engine, make_session_factory, session_scope
from interlock_core.keys import JwksVerifierKeys
from interlock_core.manifest import MCP_PROTOCOL_VERSION, protocol_meta, tool_manifest_sha256
from interlock_core.models import Tool, ToolServer
from interlock_core.policy import Decision, Effect, PolicyEngine, ToolFacts
from interlock_core.telemetry import (
    GEN_AI_AGENT_ID,
    GEN_AI_AGENT_NAME,
    GEN_AI_CONVERSATION_ID,
    GEN_AI_OPERATION_NAME,
    GEN_AI_TOOL_NAME,
    INTERLOCK_AUDIT_ID,
    INTERLOCK_DECISION,
    INTERLOCK_ON_BEHALF_OF,
    INTERLOCK_POLICY_IDS,
    INTERLOCK_PROJECT,
    get_tracer,
    setup_tracing,
)
from interlock_core.tokens import KeyResolver
from interlock_gateway import context_broker, effects, model_gateway
from interlock_gateway.common import (
    AuthFailure,
    GatewayState,
    ManifestEntry,
    authenticate,
    base_context,
    bearer_token,
    http_error,
    rate_limited,
    record_audit,
)
from interlock_gateway.limits import DbLimiter, SlidingWindowLimiter
from interlock_gateway.providers import ModelProvider, make_provider
from interlock_gateway.registry import (
    CallerContext,
    CatalogCache,
    PolicyStore,
    ToolRecord,
    fresh_for,
)

log = logging.getLogger("interlock.gateway")
tracer = get_tracer("interlock.gateway")

# Methods relayed without a policy decision: protocol plumbing with no side effects.
PASSTHROUGH_METHODS = frozenset({"server/discover", "initialize", "ping"})
# Headers we forward upstream. Everything else, including Authorization, is dropped.
FORWARD_HEADERS = ("content-type", "accept", "mcp-protocol-version", "mcp-method", "mcp-name")

TRUST_META_KEY = "io.interlock/trust"
FLAGS_META_KEY = "io.interlock/flags"
SOURCE_META_KEY = "io.interlock/source"
DECISION_META_KEY = "io.interlock/decision"

JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
GATEWAY_REFUSED = -32003

# Policy ids for decisions the gateway makes before Cedar (registry and supply chain).
TOOL_NOT_REGISTERED = "tool-not-registered"
TOOL_NOT_OFFERED = "tool-not-offered-by-server"
TOOL_MANIFEST_UNAPPROVED = "tool-manifest-unapproved"
TOOL_MANIFEST_PINNED = "tool-manifest-pinned"
RATE_LIMIT = "rate-limit"


def create_app(
    settings: Settings | None = None,
    *,
    http_client: httpx.AsyncClient | None = None,
    session_factory: Any = None,
    keys: KeyResolver | None = None,
    provider: ModelProvider | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    setup_tracing(f"{settings.otel_service_name}-gateway")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        own_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=httpx.Timeout(30.0))
        factory = session_factory or make_session_factory(make_engine(settings.database_url))
        model_provider = provider or make_provider(
            settings.model_provider, settings.model_timeout_seconds
        )
        app.state.gw = GatewayState(
            settings=settings,
            sessions=factory,
            http=client,
            keys=keys
            or JwksVerifierKeys(settings.jwks_url, cache_seconds=settings.jwks_cache_seconds),
            catalog=CatalogCache(factory, settings.registry_refresh_seconds),
            policies=PolicyStore(factory, settings.policy_dir, settings.policy_reload_seconds),
            provider=model_provider,
            limiter=DbLimiter(factory)
            if settings.rate_limit_backend == "db"
            else SlidingWindowLimiter(),
        )
        log.info(
            "gateway ready; tool servers: %s; model provider: %s",
            sorted(app.state.gw.catalog.get().servers),
            model_provider.name,
        )
        try:
            yield
        finally:
            await model_provider.aclose()
            if own_client:
                await client.aclose()

    app = FastAPI(title="Interlock gateway", version=__version__, lifespan=lifespan)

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
        return JSONResponse(
            {
                "status": "ready",
                "tool_servers": sorted(gw.catalog.get().servers),
                "model_provider": gw.provider.name,
            }
        )

    @app.post("/mcp/{server}")
    async def mcp_endpoint(server: str, request: Request) -> JSONResponse:
        gw: GatewayState = request.app.state.gw
        return await handle_mcp(gw, server, request)

    @app.post("/model/v1/messages")
    async def model_messages(request: Request) -> JSONResponse:
        gw: GatewayState = request.app.state.gw
        return await model_gateway.handle_messages(gw, request)

    return app


# --------------------------------------------------------------------------------------


def _rpc_error(req_id: Any, code: int, message: str, data: Any = None) -> dict[str, Any]:
    err: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": req_id, "error": err}


async def handle_mcp(gw: GatewayState, server: str, request: Request) -> JSONResponse:
    # 1. Identity -----------------------------------------------------------------
    try:
        caller = authenticate(gw, bearer_token(request))
    except AuthFailure as exc:
        return http_error(exc.status, exc.message)

    # Decide with a registry at least as new as the run token, so a tool server, policy
    # or agent registered just before the run started is never missing here.
    fresh = fresh_for(caller.claims.issued_at)
    gw.policies.engine_for(caller.claims.tenant, fresh)
    upstream = gw.catalog.get(fresh).servers.get(server)
    if upstream is None:
        return http_error(404, f"unknown tool server {server!r}")

    # 2. Request shape ------------------------------------------------------------
    raw = await request.body()
    if len(raw) > gw.settings.mcp_max_request_bytes:
        return http_error(413, "request too large")
    try:
        body = json.loads(raw)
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

    record_audit(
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


# --- Tool manifests (ADR 0013) ---------------------------------------------------------


def _hash_tools(tools: list[Any]) -> dict[str, str]:
    return {
        str(t["name"]): tool_manifest_sha256(t)
        for t in tools
        if isinstance(t, dict) and isinstance(t.get("name"), str)
    }


def _observe(gw: GatewayState, server: str, hashes: dict[str, str]) -> list[tuple[str, str]]:
    """Record what a server is advertising. Returns (event, tool) pairs worth auditing."""
    events: list[tuple[str, str]] = []
    with session_scope(gw.sessions) as s:
        rows = s.execute(
            select(Tool)
            .join(ToolServer, ToolServer.id == Tool.server_id)
            .where(ToolServer.name == server)
        ).scalars()
        for row in rows:
            observed = hashes.get(row.name)
            if observed is None or row.observed_sha256 == observed:
                continue
            row.observed_sha256 = observed
            if row.approved_sha256 is None and gw.settings.tool_manifest_tofu:
                row.approved_sha256 = observed
                events.append(("tool/manifest-trusted", f"{server}/{row.name}"))
            elif row.approved_sha256 not in (None, observed):
                events.append(("tool/manifest-drift", f"{server}/{row.name}"))
    if events:
        gw.catalog.invalidate()
    return events


async def _manifest(
    gw: GatewayState,
    server: str,
    upstream: str,
    caller: CallerContext,
    fresh_tools: list[Any] | None = None,
) -> dict[str, str]:
    """Live manifest hashes for a server: from a tools/list we just relayed, or fetched."""
    entry = gw.manifests.get(server)
    now = time.monotonic()
    if fresh_tools is None:
        if entry and now - entry.fetched_at < gw.settings.manifest_ttl_seconds:
            return entry.hashes
        body = {
            "jsonrpc": "2.0",
            "id": f"interlock-{uuid.uuid4().hex[:8]}",
            "method": "tools/list",
            "params": {"_meta": protocol_meta("interlock-gateway")},
        }
        headers = {
            "content-type": "application/json",
            "accept": "application/json, text/event-stream",
            "mcp-protocol-version": MCP_PROTOCOL_VERSION,
            "mcp-method": "tools/list",
        }
        response = await _post_upstream(gw, upstream, body, headers)
        result = response.get("result")
        fresh_tools = result.get("tools") if isinstance(result, dict) else None
        if not isinstance(fresh_tools, list):
            return entry.hashes if entry else {}
    hashes = _hash_tools(fresh_tools)
    gw.manifests[server] = ManifestEntry(fetched_at=now, hashes=hashes)
    for action, tool in _observe(gw, server, hashes):
        drift = action.endswith("drift")
        record_audit(
            gw,
            caller,
            action=action,
            resource=tool,
            decision=Decision(
                Effect.deny if drift else Effect.allow, (TOOL_MANIFEST_PINNED,) if drift else ()
            ),
            detail={"observed_sha256": hashes[tool.split("/", 1)[1]]},
        )
    return hashes


def _supply_chain_denial(
    gw: GatewayState, record: ToolRecord | None, observed: str | None
) -> str | None:
    if record is None or not record.enabled:
        return TOOL_NOT_REGISTERED
    if observed is None:
        return TOOL_NOT_OFFERED
    approved = record.approved_sha256
    if approved is None:
        return None if gw.settings.tool_manifest_tofu else TOOL_MANIFEST_UNAPPROVED
    return None if approved == observed else TOOL_MANIFEST_PINNED


# --- tools/list and tools/call --------------------------------------------------------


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
    hashes = await _manifest(gw, server, upstream, caller, fresh_tools=result["tools"])
    catalog = gw.catalog.get()
    engine = gw.policies.engine_for(caller.claims.tenant)
    visible: list[dict[str, Any]] = []
    hidden: dict[str, str] = {}
    ctx = base_context(caller)
    for tool in result["tools"]:
        name = f"{server}/{tool.get('name')}"
        record = catalog.tools.get(name)
        refused = _supply_chain_denial(gw, record, hashes.get(str(tool.get("name"))))
        if refused or record is None:
            hidden[name] = refused or TOOL_NOT_REGISTERED
            continue
        decision = engine.decide_tool(caller.agent, caller.user, "list_tool", record.facts, ctx)
        if decision.allowed:
            visible.append(tool)
        else:
            hidden[name] = ",".join(decision.policy_ids) or "default-deny"
    result["tools"] = visible
    # A filtered list is per-caller: never let a cache share it across agents.
    if "cacheScope" in result:
        result["cacheScope"] = "private"
    record_audit(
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
    record = gw.catalog.get().tools.get(full_name)
    facts = record.facts if record else ToolFacts(name=full_name)
    context = base_context(caller) | PolicyEngine.derive_context(facts, arguments)
    args_hash = audit.sha256_json(arguments)
    raw_meta = params.get("_meta")
    meta: dict[str, Any] = raw_meta if isinstance(raw_meta, dict) else {}
    idem_key = meta.get(effects.IDEMPOTENCY_META_KEY)
    idem_key = str(idem_key)[:200] if isinstance(idem_key, str | int) and idem_key != "" else None
    grant = meta.get(effects.APPROVAL_META_KEY)

    with tracer.start_as_current_span(f"execute_tool {full_name}") as span:
        span.set_attribute(GEN_AI_OPERATION_NAME, "execute_tool")
        span.set_attribute(GEN_AI_TOOL_NAME, full_name)
        span.set_attribute(GEN_AI_AGENT_ID, caller.claims.agent_id)
        span.set_attribute(GEN_AI_AGENT_NAME, caller.agent.slug)
        span.set_attribute(GEN_AI_CONVERSATION_ID, caller.claims.run_id)
        span.set_attribute(INTERLOCK_ON_BEHALF_OF, caller.claims.on_behalf_of)
        span.set_attribute(INTERLOCK_PROJECT, caller.claims.project)

        # A retry of a call that already happened gets the recorded result, nothing else.
        idem = effects.idem_begin(gw, caller, idem_key, full_name, args_hash) if idem_key else None
        if idem is not None and idem.kind == "replay" and idem.response is not None:
            replay = dict(idem.response)
            result = replay.get("result")
            if isinstance(result, dict) and isinstance(result.get("_meta"), dict):
                result["_meta"][effects.REPLAY_META_KEY] = True
            replay["id"] = req_id
            event_id = record_audit(
                gw,
                caller,
                action="tools/call",
                resource=full_name,
                decision=Decision(Effect.allow, ("idempotent-replay",)),
                args_sha256=args_hash,
                detail={"replayed": True, "idempotency_key": idem_key},
            )
            span.set_attribute(INTERLOCK_DECISION, "allow")
            span.set_attribute(INTERLOCK_POLICY_IDS, ["idempotent-replay"])
            span.set_attribute(INTERLOCK_AUDIT_ID, event_id)
            return replay

        approval_detail: dict[str, Any] = {}
        observed = None
        if record is not None and record.enabled:
            observed = (await _manifest(gw, server, upstream, caller)).get(tool_name)
            record = gw.catalog.get().tools.get(full_name)  # TOFU may have just approved it
        refused = _supply_chain_denial(gw, record, observed)
        if refused:
            decision = Decision(Effect.deny, (refused,))
        elif rate_limited(gw, caller):
            decision = Decision(Effect.deny, (RATE_LIMIT,))
        elif idem is not None and idem.kind in ("conflict", "in_flight"):
            decision = Decision(
                Effect.deny,
                ("idempotency-key-reused" if idem.kind == "conflict" else "idempotency-in-flight",),
            )
        else:
            engine = gw.policies.engine_for(caller.claims.tenant)
            decision = engine.decide_tool(caller.agent, caller.user, "invoke_tool", facts, context)
            if decision.effect is Effect.require_approval and grant:
                ok, why, approver = effects.consume_grant(
                    gw, caller, str(grant), full_name, args_hash, idem_key
                )
                approval_detail = {"approval_id": str(grant), "grant": why, "approver": approver}
                decision = (
                    Decision(Effect.allow, (*decision.policy_ids, "approval-granted"))
                    if ok
                    else Decision(Effect.deny, ("approval-invalid",))
                )
        span.set_attribute(INTERLOCK_DECISION, decision.effect.value)
        span.set_attribute(INTERLOCK_POLICY_IDS, list(decision.policy_ids))

        if decision.effect is Effect.deny:
            event_id = record_audit(
                gw,
                caller,
                action="tools/call",
                resource=full_name,
                decision=decision,
                args_sha256=args_hash,
                detail={"context": context, "errors": list(decision.errors), **approval_detail},
            )
            span.set_attribute(INTERLOCK_AUDIT_ID, event_id)
            if idem is not None and idem.kind == "new" and idem.record_id is not None:
                effects.idem_abandon(gw, idem.record_id)
            return _refusal(
                req_id,
                full_name,
                decision,
                event_id,
                "Denied by policy. Do not retry this call with the same intent.",
            )

        if decision.effect is Effect.require_approval:
            if idem is not None and idem.kind == "new" and idem.record_id is not None:
                effects.idem_abandon(gw, idem.record_id)
            routing = gw.policies.engine_for(caller.claims.tenant).approval_routing(
                decision.policy_ids
            )
            approval_id = effects.find_or_create_approval(
                gw, caller, full_name, arguments, args_hash, ", ".join(decision.policy_ids), routing
            )
            event_id = record_audit(
                gw,
                caller,
                action="tools/call",
                resource=full_name,
                decision=decision,
                args_sha256=args_hash,
                detail={"context": context, "approval_id": approval_id, **routing},
            )
            span.set_attribute(INTERLOCK_AUDIT_ID, event_id)
            return _refusal(
                req_id,
                full_name,
                decision,
                event_id,
                "This action needs human approval. A request was filed; "
                "the action was not performed.",
                approval_id=approval_id,
            )

        response = await _forward(gw, upstream, request, body, caller)
        result = response.get("result")
        size = len(json.dumps(response, default=str))
        result_flags: list[str] = []
        if size > gw.settings.tool_max_result_bytes:
            # The call ran, but a result this large is not handed to a model (ASI08).
            result_flags = ["result-too-large"]
            response = {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": f"[Interlock] The tool result ({size} bytes) is larger "
                            f"than the {gw.settings.tool_max_result_bytes}-byte limit and was "
                            "withheld. Ask for less data.",
                        }
                    ],
                    "isError": True,
                    "resultType": "complete",
                    "_meta": {},
                },
            }
            result = response["result"]
        elif isinstance(result, dict):
            result_flags = content.injection_flags(content.result_text(result))
        if isinstance(result, dict):
            result_meta = result.setdefault("_meta", {})
            if isinstance(result_meta, dict):
                result_meta[TRUST_META_KEY] = "untrusted"
                result_meta[SOURCE_META_KEY] = full_name
                result_meta[DECISION_META_KEY] = "allow"
                if result_flags:
                    result_meta[FLAGS_META_KEY] = result_flags
        if idem is not None and idem.record_id is not None:
            if response.get("error") is None:
                effects.idem_finish(gw, idem.record_id, response)
            else:
                effects.idem_abandon(gw, idem.record_id)  # a failed call may be retried
        event_id = record_audit(
            gw,
            caller,
            action="tools/call",
            resource=full_name,
            decision=decision,
            args_sha256=args_hash,
            result_sha256=audit.sha256_json(
                result if result is not None else response.get("error")
            ),
            detail={
                "context": context,
                "upstream_error": response.get("error") is not None,
                **({"result_flags": result_flags} if result_flags else {}),
                **({"idempotency_key": idem_key} if idem_key else {}),
                **approval_detail,
            },
        )
        span.set_attribute(INTERLOCK_AUDIT_ID, event_id)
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
        "interlock_decision": decision.effect.value,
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
            "content": [{"type": "text", "text": f"[Interlock] {message} ({tool})"}],
            "structuredContent": structured,
            "isError": True,
            # MCP 2026-07-28: results declare whether they are final (MRTR, SEP-2322).
            "resultType": "complete",
            "_meta": {DECISION_META_KEY: decision.effect.value},
        },
    }


async def _forward(
    gw: GatewayState,
    upstream: str,
    request: Request,
    body: dict[str, Any],
    caller: CallerContext | None = None,
) -> dict[str, Any]:
    headers = {k: v for k in FORWARD_HEADERS if (v := request.headers.get(k)) is not None}
    headers.setdefault("content-type", "application/json")
    headers["accept"] = "application/json, text/event-stream"
    return await _post_upstream(gw, upstream, body, headers, caller)


async def _post_upstream(
    gw: GatewayState,
    upstream: str,
    body: dict[str, Any],
    headers: dict[str, str],
    caller: CallerContext | None = None,
) -> dict[str, Any]:
    if upstream.startswith("internal://"):
        # Built-in servers (the context broker) run in-process, after the same checks.
        if upstream == context_broker.URL:
            return await context_broker.dispatch(gw, body, caller)
        return _rpc_error(body.get("id"), -32000, "unknown internal server")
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
