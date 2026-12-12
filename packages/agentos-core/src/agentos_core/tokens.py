"""Short-lived run tokens.

A run token says: *this agent version* is executing *this run* for *this human* on
*this project*, until *this time*. The gateway trusts nothing an agent sends except
what this token proves. Phase 0 signs with HS256; Phase 1 swaps in Keycloak-issued
tokens with RFC 8693 token exchange (ADR 0005) without changing ``RunClaims``.
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass

import jwt

from agentos_core.config import Settings


class TokenError(Exception):
    pass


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

    @property
    def principal(self) -> str:
        return f"agent:{self.agent_slug}"


def issue_run_token(
    settings: Settings,
    *,
    agent_id: str,
    agent_slug: str,
    agent_version: int,
    tenant: str,
    run_id: str,
    project: str,
    on_behalf_of: str,
    ttl_seconds: int | None = None,
) -> str:
    now = int(time.time())
    payload = {
        "iss": settings.token_issuer,
        "aud": settings.token_audience,
        "sub": f"agent:{agent_slug}",
        "iat": now,
        "nbf": now,
        "exp": now + (ttl_seconds or settings.token_ttl_seconds),
        "jti": str(uuid.uuid4()),
        "agent_id": agent_id,
        "agent_version": agent_version,
        "tenant": tenant,
        "run_id": run_id,
        "project": project,
        "obo": on_behalf_of,
    }
    return jwt.encode(payload, settings.token_secret, algorithm="HS256")


def verify_run_token(settings: Settings, token: str) -> RunClaims:
    try:
        data = jwt.decode(
            token,
            settings.token_secret,
            algorithms=["HS256"],
            audience=settings.token_audience,
            issuer=settings.token_issuer,
            options={"require": ["exp", "iat", "sub", "jti", "aud", "iss"]},
        )
    except jwt.PyJWTError as exc:
        raise TokenError(str(exc)) from exc
    try:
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
        )
    except (KeyError, ValueError) as exc:
        raise TokenError(f"missing or invalid claim: {exc}") from exc
