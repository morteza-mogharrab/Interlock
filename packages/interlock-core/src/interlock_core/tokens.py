"""Short-lived run tokens (ADR 0005).

A run token says: *this agent version* is executing *this run* for *this human* on
*this project*, until *this time*. The gateway trusts nothing an agent sends except what
this token proves, and re-checks the registry on every call.

Tokens are RS256 JWTs signed by the control plane and verified by the gateway against
the control plane's JWKS. Sub-agents receive narrower tokens through RFC 8693 token
exchange; those carry ``scope_tools`` and an ``act`` (actor) claim naming the parent run.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Protocol

import jwt

from interlock_core.config import Settings
from interlock_core.keys import DbSigner, Signer
from interlock_core.models import SigningKey


class TokenError(Exception):
    pass


class KeyResolver(Protocol):
    def resolve(self, token: str) -> Any: ...


@dataclass(frozen=True)
class RunClaims:
    agent_id: str
    agent_slug: str
    agent_version: int
    tenant: str
    run_id: str
    project: str
    on_behalf_of: str
    expires_at: int
    token_id: str
    scope_tools: frozenset[str] | None = None
    parent_run_id: str | None = None
    issued_at: int = 0  # "iat": the registry as of this moment is what the run may rely on
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def principal(self) -> str:
        return f"agent:{self.agent_slug}"


def issue_run_token(
    settings: Settings,
    key: Signer | SigningKey,
    *,
    agent_id: str,
    agent_slug: str,
    agent_version: int,
    tenant: str,
    run_id: str,
    project: str,
    on_behalf_of: str,
    ttl_seconds: int | None = None,
    scope_tools: list[str] | None = None,
    parent_run_id: str | None = None,
) -> str:
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": settings.token_issuer,
        "aud": settings.token_audience,
        "sub": f"agent:{agent_slug}",
        "iat": now,
        "nbf": now,
        "exp": now + (ttl_seconds if ttl_seconds is not None else settings.token_ttl_seconds),
        "jti": str(uuid.uuid4()),
        "agent_id": agent_id,
        "agent_version": agent_version,
        "tenant": tenant,
        "run_id": run_id,
        "project": project,
        "obo": on_behalf_of,
    }
    if scope_tools is not None:
        payload["scope_tools"] = sorted(scope_tools)
    if parent_run_id:
        payload["act"] = {"sub": f"run:{parent_run_id}"}
    signer = DbSigner(key) if isinstance(key, SigningKey) else key
    return signer.sign_jwt(payload)


def verify_run_token(settings: Settings, keys: KeyResolver, token: str) -> RunClaims:
    try:
        public_key = keys.resolve(token)
        data = jwt.decode(
            token,
            public_key,
            algorithms=["RS256"],
            audience=settings.token_audience,
            issuer=settings.token_issuer,
            options={"require": ["exp", "iat", "sub", "jti", "aud", "iss"]},
        )
    except (jwt.PyJWTError, LookupError, ValueError) as exc:
        raise TokenError(str(exc)) from exc
    try:
        scope = data.get("scope_tools")
        act = data.get("act") or {}
        return RunClaims(
            agent_id=data["agent_id"],
            agent_slug=data["sub"].removeprefix("agent:"),
            agent_version=int(data["agent_version"]),
            tenant=data["tenant"],
            run_id=data["run_id"],
            project=data["project"],
            on_behalf_of=data["obo"],
            expires_at=int(data["exp"]),
            token_id=data["jti"],
            scope_tools=frozenset(scope) if scope is not None else None,
            parent_run_id=str(act["sub"]).removeprefix("run:") if act.get("sub") else None,
            issued_at=int(data["iat"]),
        )
    except (KeyError, ValueError, TypeError) as exc:
        raise TokenError(f"missing or invalid claim: {exc}") from exc
