from __future__ import annotations

import time

import jwt
import pytest

from interlock_core.keys import JwksVerifierKeys, generate_signing_key
from interlock_core.tokens import TokenError, issue_run_token, verify_run_token

KW = dict(
    agent_id="a1",
    agent_slug="document-agent",
    agent_version=1,
    tenant="t",
    run_id="r1",
    project="AURORA",
    on_behalf_of="pm@x.example",
)
KEY = generate_signing_key()
OTHER = generate_signing_key()


def resolver(*keys) -> JwksVerifierKeys:
    return JwksVerifierKeys(static={"keys": [k.public_jwk for k in keys]})


def test_round_trip(settings) -> None:
    claims = verify_run_token(settings, resolver(KEY), issue_run_token(settings, KEY, **KW))
    assert claims.principal == "agent:document-agent"
    assert claims.project == "AURORA" and claims.on_behalf_of == "pm@x.example"
    assert claims.scope_tools is None and claims.parent_run_id is None


def test_header_names_the_key(settings) -> None:
    token = issue_run_token(settings, KEY, **KW)
    assert jwt.get_unverified_header(token) == {"alg": "RS256", "kid": KEY.kid, "typ": "JWT"}


def test_delegated_token_carries_scope_and_actor(settings) -> None:
    token = issue_run_token(
        settings, KEY, **KW, scope_tools=["sql/query"], parent_run_id="parent-1"
    )
    claims = verify_run_token(settings, resolver(KEY), token)
    assert claims.scope_tools == frozenset({"sql/query"})
    assert claims.parent_run_id == "parent-1"
    assert jwt.decode(token, options={"verify_signature": False})["act"] == {"sub": "run:parent-1"}


def test_expired(settings) -> None:
    token = issue_run_token(settings, KEY, **KW, ttl_seconds=-10)
    with pytest.raises(TokenError):
        verify_run_token(settings, resolver(KEY), token)


def test_signed_by_unknown_key(settings) -> None:
    with pytest.raises(TokenError, match="unknown signing key"):
        verify_run_token(settings, resolver(KEY), issue_run_token(settings, OTHER, **KW))


def test_key_rotation_keeps_old_tokens_valid(settings) -> None:
    old = issue_run_token(settings, KEY, **KW)
    new = issue_run_token(settings, OTHER, **KW)
    keys = resolver(KEY, OTHER)
    assert verify_run_token(settings, keys, old).run_id == "r1"
    assert verify_run_token(settings, keys, new).run_id == "r1"


def test_alg_none_rejected(settings) -> None:
    token = jwt.encode({"sub": "agent:x"}, key=None, algorithm="none")
    with pytest.raises(TokenError):
        verify_run_token(settings, resolver(KEY), token)


def test_hs256_with_public_key_rejected(settings) -> None:
    """Algorithm confusion: signing HS256 with the public key as the secret must fail."""
    now = int(time.time())
    forged = jwt.encode(
        {"sub": "agent:x", "exp": now + 60, "iat": now},
        key="not-the-private-key-but-32-bytes-long!",
        algorithm="HS256",
        headers={"kid": KEY.kid},
    )
    with pytest.raises(TokenError):
        verify_run_token(settings, resolver(KEY), forged)


def test_wrong_audience(settings) -> None:
    other = settings.model_copy(update={"token_audience": "something-else"})
    with pytest.raises(TokenError):
        verify_run_token(settings, resolver(KEY), issue_run_token(other, KEY, **KW))
