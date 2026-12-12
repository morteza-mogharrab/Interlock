"""State and helpers shared by the MCP and model routes of the gateway."""

from __future__ import annotations

import hashlib
import threading
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, sessionmaker

from interlock_core import anomaly, audit, notify
from interlock_core.config import Settings
from interlock_core.db import session_scope
from interlock_core.policy import Decision
from interlock_core.telemetry import current_trace_id
from interlock_core.tokens import KeyResolver, TokenError, verify_run_token
from interlock_gateway.limits import SlidingWindowLimiter
from interlock_gateway.providers import ModelProvider
from interlock_gateway.registry import (
    CallerContext,
    CatalogCache,
    PolicyStore,
    RegistryError,
    load_caller,
)


@dataclass
class ManifestEntry:
    fetched_at: float
    hashes: dict[str, str]  # tool name -> sha256 of its manifest


@dataclass
class GatewayState:
    settings: Settings
    sessions: sessionmaker[Session]
    http: httpx.AsyncClient
    keys: KeyResolver
    catalog: CatalogCache
    policies: PolicyStore
    provider: ModelProvider
    manifests: dict[str, ManifestEntry] = field(default_factory=dict)
    limiter: SlidingWindowLimiter = field(default_factory=SlidingWindowLimiter)
    # token sha256 -> (cached until, caller). Bounds kill-switch latency (ADR 0005).
    callers: dict[str, tuple[float, CallerContext]] = field(default_factory=dict)
    callers_lock: threading.Lock = field(default_factory=threading.Lock)


class AuthFailure(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def bearer_token(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def authenticate(gw: GatewayState, token: str | None) -> CallerContext:
    if not token:
        raise AuthFailure(401, "missing bearer run token")
    key = hashlib.sha256(token.encode()).hexdigest()
    now = time.monotonic()
    ttl = gw.settings.caller_cache_seconds
    if ttl > 0:
        with gw.callers_lock:
            hit = gw.callers.get(key)
        if hit and hit[0] > now and hit[1].claims.expires_at > time.time():
            return hit[1]
    try:
        claims = verify_run_token(gw.settings, gw.keys, token)
    except TokenError as exc:
        raise AuthFailure(401, f"invalid run token: {exc}") from exc
    try:
        with session_scope(gw.sessions) as s:
            caller = load_caller(s, claims)
    except RegistryError as exc:
        with gw.callers_lock:
            gw.callers.pop(key, None)
        raise AuthFailure(403, str(exc)) from exc
    if ttl > 0:
        with gw.callers_lock:
            if len(gw.callers) > 10_000:  # crude bound; entries are tiny and short-lived
                gw.callers.clear()
            gw.callers[key] = (now + ttl, caller)
    return caller


def rate_limited(gw: GatewayState, caller: CallerContext) -> bool:
    s = gw.settings
    return not (
        gw.limiter.allow(f"run:{caller.claims.run_id}", s.rate_limit_run_per_minute)
        and gw.limiter.allow(f"agent:{caller.claims.agent_id}", s.rate_limit_agent_per_minute)
    )


def http_error(status: int, message: str) -> JSONResponse:
    headers = {"WWW-Authenticate": 'Bearer realm="interlock"'} if status == 401 else None
    return JSONResponse({"error": message}, status_code=status, headers=headers)


def base_context(caller: CallerContext) -> dict[str, Any]:
    c = caller.claims
    return {
        "project": c.project,
        "on_behalf_of": c.on_behalf_of,
        "run_id": c.run_id,
        "delegated": caller.delegated,
    }


def record_audit(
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
    detail = dict(detail or {})
    if c.parent_run_id:
        detail.setdefault("parent_run_id", c.parent_run_id)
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
        event_id = str(event.id)
        stopped = None
        if decision.effect.value == "deny" and c.run_id:
            stopped = anomaly.check_run(s, gw.settings, c.tenant, c.run_id)
    if stopped is not None:
        if stopped.stopped_runs or stopped.agent_suspended:
            # The stop is committed; drop cached callers now so the very next call is
            # refused here instead of up to caller_cache_seconds later (ADR 0019).
            forget_callers(
                gw,
                set(stopped.stopped_runs),
                c.agent_id if stopped.agent_suspended else None,
            )
        notify_anomaly(gw.settings, c.tenant, c.run_id, stopped)
    return event_id


def forget_callers(gw: GatewayState, run_ids: set[str], agent_id: str | None = None) -> None:
    """Evict cached callers for these runs (and, if given, every run of this agent)."""
    with gw.callers_lock:
        for key, (_, cached) in list(gw.callers.items()):
            claims = cached.claims
            if claims.run_id in run_ids or (agent_id is not None and claims.agent_id == agent_id):
                del gw.callers[key]


def notify_anomaly(settings: Settings, tenant: str, run_id: str, out: anomaly.Outcome) -> None:
    """Tell the agent's owner that a run was stopped (and the agent flagged)."""
    to = [out.owner] if out.owner else []
    notify.send(
        settings,
        notify.Notification(
            kind="run/auto-stop",
            tenant=tenant,
            to=to,
            subject=f"Run stopped after {out.denials} refused actions: {out.agent_slug}",
            link=f"{settings.console_url}/#/run/{run_id}",
            facts={"runs stopped": len(out.stopped_runs), "agent": out.agent_slug},
        ),
    )
    if out.agent_flagged:
        notify.send(
            settings,
            notify.Notification(
                kind="agent/anomaly",
                tenant=tenant,
                to=to,
                subject=(
                    f"Agent {out.agent_slug} "
                    + ("suspended" if out.agent_suspended else "needs a look")
                    + ": repeated runs stopped for refused actions"
                ),
                link=f"{settings.console_url}/#/agents",
                facts={"suspended": out.agent_suspended},
            ),
        )
