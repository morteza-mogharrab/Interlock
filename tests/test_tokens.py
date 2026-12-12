from __future__ import annotations

import jwt
import pytest

from agentos_core.tokens import TokenError, issue_run_token, verify_run_token

KW = dict(
    agent_id="a1",
    agent_slug="document-agent",
    agent_version=1,
    tenant="t",
    run_id="r1",
    project="AURORA",
    on_behalf_of="pm@x.example",
)


def test_round_trip(settings) -> None:
    claims = verify_run_token(settings, issue_run_token(settings, **KW))
    assert claims.principal == "agent:document-agent"
    assert claims.project == "AURORA" and claims.on_behalf_of == "pm@x.example"


def test_expired(settings) -> None:
    token = issue_run_token(settings, **KW, ttl_seconds=-10)
    with pytest.raises(TokenError):
        verify_run_token(settings, token)


def test_wrong_secret(settings) -> None:
    other = settings.model_copy(update={"token_secret": "x" * 40})
    with pytest.raises(TokenError):
        verify_run_token(settings, issue_run_token(other, **KW))


def test_alg_none_rejected(settings) -> None:
    token = jwt.encode({"sub": "agent:x"}, key=None, algorithm="none")
    with pytest.raises(TokenError):
        verify_run_token(settings, token)


def test_wrong_audience(settings) -> None:
    other = settings.model_copy(update={"token_audience": "something-else"})
    with pytest.raises(TokenError):
        verify_run_token(settings, issue_run_token(other, **KW))
