"""RS256 signing keys for run tokens, and JWKS publication/verification (ADR 0005)."""

from __future__ import annotations

import json
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import select
from sqlalchemy.orm import Session

from interlock_core.models import SigningKey


def generate_signing_key() -> SigningKey:
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()
    kid = uuid.uuid4().hex[:16]
    jwk: dict[str, Any] = json.loads(RSAAlgorithm.to_jwk(private.public_key()))
    jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return SigningKey(kid=kid, private_pem=pem, public_jwk=jwk, active=True)


def active_key(session: Session) -> SigningKey:
    """Return the active signing key, creating one on first use."""
    key = session.execute(
        select(SigningKey).where(SigningKey.active.is_(True)).order_by(SigningKey.created_at.desc())
    ).scalar_one_or_none()
    if key is None:
        key = generate_signing_key()
        session.add(key)
        session.flush()
    return key


def jwks(session: Session) -> dict[str, Any]:
    """All keys (active and retired-but-unexpired) so rotation never breaks live tokens."""
    keys = session.execute(select(SigningKey)).scalars().all()
    return {"keys": [k.public_jwk for k in keys]}


class JwksVerifierKeys:
    """Resolves a token's ``kid`` to a public key, from a JWKS URL or a static document."""

    def __init__(
        self,
        url: str | None = None,
        *,
        static: dict[str, Any] | None = None,
        loader: Callable[[], dict[str, Any]] | None = None,
        cache_seconds: int = 300,
        client: httpx.Client | None = None,
    ) -> None:
        self._url = url
        self._static = static
        self._loader = loader
        self._ttl = cache_seconds
        self._client = client
        self._keys: dict[str, Any] = {}
        self._fetched = 0.0
        self._lock = threading.Lock()

    def _load(self) -> None:
        doc = self._static
        if doc is None and self._loader is not None:
            doc = self._loader()
        if doc is None:
            if not self._url:
                raise LookupError("no JWKS source configured")
            client = self._client or httpx.Client(timeout=5)
            resp = client.get(self._url)
            resp.raise_for_status()
            doc = resp.json()
        self._keys = {
            k["kid"]: RSAAlgorithm.from_jwk(json.dumps(k))
            for k in doc.get("keys", [])
            if "kid" in k
        }
        self._fetched = time.monotonic()

    def key_for(self, kid: str) -> Any:
        with self._lock:
            stale = time.monotonic() - self._fetched > self._ttl
            if kid not in self._keys or stale:
                self._load()  # also refetches on an unknown kid: handles key rotation
            if kid not in self._keys:
                raise LookupError(f"unknown signing key {kid!r}")
            return self._keys[kid]

    def resolve(self, token: str) -> Any:
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256":
            raise LookupError("run tokens must be RS256")
        return self.key_for(str(header.get("kid", "")))
