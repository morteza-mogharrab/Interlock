"""State and helpers shared by the MCP and model routes of the gateway."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session, sessionmaker

from interlock_core import audit
from interlock_core.config import Settings
from interlock_core.db import session_scope
from interlock_core.policy import Decision
from interlock_core.telemetry import current_trace_id
from interlock_core.tokens import KeyResolver, TokenError, verify_run_token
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
    try:
        claims = verify_run_token(gw.settings, gw.keys, token)
    except TokenError as exc:
        raise AuthFailure(401, f"invalid run token: {exc}") from exc
    try:
        with session_scope(gw.sessions) as s:
            return load_caller(s, claims)
    except RegistryError as exc:
        raise AuthFailure(403, str(exc)) from exc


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
        return str(event.id)
