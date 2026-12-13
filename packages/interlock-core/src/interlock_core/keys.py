"""RS256 signing keys for run tokens, and JWKS publication/verification (ADR 0005).

Two backends sign (ADR 0022): keys in the ``signing_key`` table (dev, one host), or AWS
KMS asymmetric keys, where the private key never leaves KMS and the control plane only
asks KMS to sign. Either way the public keys are published at /.well-known/jwks.json and
the gateway verifies tokens the same way.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any, Protocol

import httpx
import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from sqlalchemy import select
from sqlalchemy.orm import Session

from interlock_core.config import Settings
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


class Signer(Protocol):
    kid: str

    def sign_jwt(self, payload: dict[str, Any], headers: dict[str, Any] | None = None) -> str: ...


class DbSigner:
    """Signs with a key from the ``signing_key`` table."""

    def __init__(self, key: SigningKey) -> None:
        self.key = key
        self.kid = key.kid

    def sign_jwt(self, payload: dict[str, Any], headers: dict[str, Any] | None = None) -> str:
        return jwt.encode(
            payload,
            self.key.private_pem,
            algorithm="RS256",
            headers={**(headers or {}), "kid": self.kid},
        )


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


class KmsSigner:
    """Signs RS256 JWTs with an AWS KMS key (KeySpec RSA_2048, KeyUsage SIGN_VERIFY)."""

    def __init__(self, key_id: str, client: Any) -> None:
        self.key_id = key_id
        self._kms = client
        self.kid = kms_kid(key_id)

    def sign_jwt(self, payload: dict[str, Any], headers: dict[str, Any] | None = None) -> str:
        header = {"alg": "RS256", "typ": "JWT", **(headers or {}), "kid": self.kid}
        signing_input = (
            _b64(json.dumps(header, separators=(",", ":")).encode())
            + "."
            + _b64(json.dumps(payload, separators=(",", ":")).encode())
        )
        out = self._kms.sign(
            KeyId=self.key_id,
            Message=signing_input.encode(),
            MessageType="RAW",
            SigningAlgorithm="RSASSA_PKCS1_V1_5_SHA_256",
        )
        return f"{signing_input}.{_b64(out['Signature'])}"


def kms_kid(key_id: str) -> str:
    return "kms-" + hashlib.sha256(key_id.encode()).hexdigest()[:16]


def kms_public_jwk(key_id: str, client: Any) -> dict[str, Any]:
    der = client.get_public_key(KeyId=key_id)["PublicKey"]
    public = serialization.load_der_public_key(der)
    if not isinstance(public, rsa.RSAPublicKey):
        raise RuntimeError(f"KMS key {key_id} is not an RSA key; use KeySpec RSA_2048")
    jwk: dict[str, Any] = json.loads(RSAAlgorithm.to_jwk(public))
    jwk.update({"kid": kms_kid(key_id), "use": "sig", "alg": "RS256"})
    return jwk


_KMS_CLIENTS: dict[str, Any] = {}
_KMS_JWKS: dict[str, dict[str, Any]] = {}


def kms_client(settings: Settings) -> Any:
    region = settings.aws_region or "default"
    if region not in _KMS_CLIENTS:
        import boto3

        _KMS_CLIENTS[region] = boto3.client("kms", region_name=settings.aws_region or None)
    return _KMS_CLIENTS[region]


def _kms_ids(settings: Settings) -> list[str]:
    return [k.strip() for k in settings.kms_key_ids.split(",") if k.strip()]


def signer(session: Session, settings: Settings | None = None) -> Signer:
    """The signer for new tokens and anchors under the configured backend."""
    if settings is not None and settings.signing_backend == "kms":
        ids = _kms_ids(settings)
        if not ids:
            raise RuntimeError("INTERLOCK_SIGNING_BACKEND=kms needs INTERLOCK_KMS_KEY_IDS")
        return KmsSigner(ids[0], kms_client(settings))
    return DbSigner(active_key(session))


def jwks(session: Session, settings: Settings | None = None) -> dict[str, Any]:
    """All keys (active and retired-but-unexpired) so rotation never breaks live tokens."""
    keys = [k.public_jwk for k in session.execute(select(SigningKey)).scalars().all()]
    if settings is not None and settings.signing_backend == "kms":
        for key_id in _kms_ids(settings):
            if key_id not in _KMS_JWKS:  # public keys never change for a KMS key id
                _KMS_JWKS[key_id] = kms_public_jwk(key_id, kms_client(settings))
            keys.append(_KMS_JWKS[key_id])
    return {"keys": keys}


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
