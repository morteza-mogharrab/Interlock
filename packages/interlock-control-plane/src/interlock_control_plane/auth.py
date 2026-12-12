"""Human sign-in for the control plane (ADR 0014).

Two ways to present a bearer credential:

* **OIDC access token** from Keycloak (dev) or Entra ID (production), verified against the
  identity provider's JWKS with issuer and audience checks. The ``email`` claim names the
  user. Roles and projects come from Interlock's own ``app_user`` table, not from the
  token, so the identity provider proves *who* and Interlock decides *what*.
* **Development API keys** (``INTERLOCK_DEV_API_KEYS=key:email,...``), refused when
  ``INTERLOCK_ENVIRONMENT=production``.

Unknown or deactivated users are refused even with a valid token.
"""

from __future__ import annotations

import hmac
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any

import jwt
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session

from interlock_control_plane import service
from interlock_control_plane.deps import get_db
from interlock_core.config import Settings
from interlock_core.keys import JwksVerifierKeys
from interlock_core.models import AppUser, Tenant

ROLES = ("admin", "operator", "approver", "viewer")


@dataclass(frozen=True)
class Principal:
    user: AppUser
    tenant: Tenant
    method: str  # "oidc" | "dev-key"

    @property
    def email(self) -> str:
        return self.user.email

    @property
    def roles(self) -> frozenset[str]:
        return frozenset(self.user.roles or [])

    @property
    def projects(self) -> frozenset[str]:
        return frozenset(self.user.projects or [])

    def has_any(self, *roles: str) -> bool:
        return "admin" in self.roles or bool(self.roles & set(roles))


class OidcVerifier:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._keys = (
            JwksVerifierKeys(settings.oidc_jwks_url, cache_seconds=settings.jwks_cache_seconds)
            if settings.oidc_jwks_url
            else None
        )

    @property
    def enabled(self) -> bool:
        return self._keys is not None

    def email_for(self, token: str) -> str:
        if self._keys is None:
            raise HTTPException(401, "OIDC sign-in is not configured")
        try:
            claims: dict[str, Any] = jwt.decode(
                token,
                self._keys.resolve(token),
                algorithms=["RS256"],
                audience=self._settings.oidc_audience,
                issuer=self._settings.oidc_issuer or None,
                options={"require": ["exp", "iat", "iss"]},
            )
        except (jwt.PyJWTError, LookupError, ValueError) as exc:
            raise HTTPException(401, f"invalid access token: {exc}") from exc
        email = claims.get("email") or claims.get("preferred_username")
        if not isinstance(email, str) or "@" not in email:
            raise HTTPException(401, "access token has no email claim")
        return email


def _dev_key_email(settings: Settings, presented: str) -> str | None:
    if settings.environment == "production":
        return None
    for key, email in settings.dev_api_key_map().items():
        if hmac.compare_digest(key.encode(), presented.encode()):
            return email
    return None


def current_principal(request: Request, s: Annotated[Session, Depends(get_db)]) -> Principal:
    settings: Settings = request.app.state.settings
    oidc: OidcVerifier = request.app.state.oidc
    auth = request.headers.get("authorization", "")
    if not auth.lower().startswith("bearer "):
        raise HTTPException(
            401, "sign in required", headers={"WWW-Authenticate": 'Bearer realm="interlock"'}
        )
    presented = auth[7:].strip()
    email = _dev_key_email(settings, presented)
    method = "dev-key"
    if email is None:
        if presented.count(".") != 2:
            raise HTTPException(401, "unknown API key")
        email, method = oidc.email_for(presented), "oidc"
    found = service.find_user(s, email)
    if found is None:
        raise HTTPException(403, f"{email} is not registered in Interlock")
    user, tenant = found
    if not user.active:
        raise HTTPException(403, f"{email} is deactivated")
    return Principal(user=user, tenant=tenant, method=method)


CurrentPrincipal = Annotated[Principal, Depends(current_principal)]


def require(*roles: str) -> Callable[[Principal], Principal]:
    def check(principal: CurrentPrincipal) -> Principal:
        if not principal.has_any(*roles):
            raise HTTPException(403, f"requires one of roles: {', '.join(roles)}")
        return principal

    return check
