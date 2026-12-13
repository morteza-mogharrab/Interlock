"""Control plane API: sign-in, roles, runs, delegation, policies, tools, approvals."""

from __future__ import annotations

import time
import uuid

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from interlock_control_plane.app import create_app
from interlock_core.db import session_scope
from interlock_core.keys import JwksVerifierKeys, generate_signing_key
from interlock_core.models import Approval, AuditEvent
from interlock_core.tokens import verify_run_token


@pytest.fixture
def cp(settings, sessions):
    with TestClient(create_app(settings, session_factory=sessions)) as c:
        yield c


def auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


RUN = {"agent_slug": "project-analyst", "project": "AURORA", "objective": "cost risks"}


def test_sign_in_is_required(cp) -> None:
    assert cp.get("/v1/me").status_code == 401
    assert cp.get("/v1/me", headers=auth("wrong")).status_code == 401
    me = cp.get("/v1/me", headers=auth("dev-pm")).json()
    assert me["email"] == "pm.aurora@aurora-energy.example" and "operator" in me["roles"]


def test_dev_keys_are_refused_in_production(settings, sessions) -> None:
    prod = settings.model_copy(update={"environment": "production"})
    with TestClient(create_app(prod, session_factory=sessions)) as c:
        assert c.get("/v1/me", headers=auth("dev-admin")).status_code == 401


def test_jwks_publishes_public_keys_only(cp) -> None:
    keys = cp.get("/.well-known/jwks.json").json()["keys"]
    assert keys and all(k["kty"] == "RSA" and "kid" in k for k in keys)
    assert not any("d" in k or "p" in k for k in keys)


def test_run_is_always_for_the_signed_in_user(cp, settings) -> None:
    r = cp.post("/v1/runs", json=RUN, headers=auth("dev-pm"))
    assert r.status_code == 201, r.text
    keys = JwksVerifierKeys(static=cp.get("/.well-known/jwks.json").json())
    claims = verify_run_token(settings, keys, r.json()["token"])
    assert claims.on_behalf_of == "pm.aurora@aurora-energy.example"
    spoof = RUN | {"on_behalf_of": "admin@aurora-energy.example"}
    assert cp.post("/v1/runs", json=spoof, headers=auth("dev-pm")).status_code == 403


def test_runs_need_operator_role_and_project_membership(cp) -> None:
    assert cp.post("/v1/runs", json=RUN, headers=auth("dev-lead")).status_code == 403  # approver
    other = RUN | {"project": "BOREALIS"}
    assert cp.post("/v1/runs", json=other, headers=auth("dev-pm")).status_code == 403
    assert cp.post("/v1/runs", json=other, headers=auth("dev-borealis")).status_code == 201


def test_kill_switch_is_admin_only_and_audited(cp, sessions) -> None:
    url = "/v1/tenants/aurora-energy/agents/project-analyst/suspend"
    assert cp.post(url, headers=auth("dev-pm")).status_code == 403
    assert cp.post(url, headers=auth("dev-admin")).status_code == 204
    assert cp.post("/v1/runs", json=RUN, headers=auth("dev-pm")).status_code == 409
    with session_scope(sessions) as s:
        e = s.execute(select(AuditEvent).where(AuditEvent.action == "agent/suspended")).scalar_one()
        assert e.agent == "user:admin@aurora-energy.example"


def test_token_exchange_endpoint(cp) -> None:
    parent = cp.post("/v1/runs", json=RUN, headers=auth("dev-pm")).json()
    body = {
        "subject_token": parent["token"],
        "audience": "cost-analyst",
        "scope": "sql/query",
        "objective": "look up commitments",
        "budget_usd": 5,
    }
    r = cp.post("/v1/token/exchange", json=body)
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["scope"] == "sql/query" and out["token_type"] == "Bearer"
    child = cp.get(f"/v1/runs/{out['run_id']}", headers=auth("dev-pm")).json()
    assert child["parent_run_id"] == parent["run_id"]
    assert child["budget_usd"] <= 1.0  # never more than the parent has left
    assert (
        cp.post("/v1/token/exchange", json=body | {"scope": "email/send_email"}).status_code == 400
    )
    assert cp.post("/v1/token/exchange", json=body | {"grant_type": "password"}).status_code == 400
    assert (
        cp.post("/v1/token/exchange", json=body | {"audience": "document-agent"}).status_code == 403
    )


def test_policy_edits_are_validated_versioned_and_audited(cp) -> None:
    bad = {"kind": "guard", "cedar": '@id("x") permit(principal, action, resource) when {1};'}
    assert cp.put("/v1/policies/guard/50-x", json=bad, headers=auth("dev-admin")).status_code == 400
    good = {
        "kind": "guard",
        "cedar": '@id("no-sql-on-borealis")\nforbid (principal, action, resource is '
        'Interlock::Tool) when { resource.server == "sql" && context.project == "BOREALIS" };',
    }
    assert cp.put("/v1/policies/guard/50-x", json=good, headers=auth("dev-pm")).status_code == 403
    r = cp.put("/v1/policies/guard/50-x", json=good, headers=auth("dev-admin"))
    assert r.status_code == 200 and r.json()["version"] == 1
    r = cp.put("/v1/policies/guard/50-x", json=good, headers=auth("dev-admin"))
    assert r.json()["version"] == 2
    names = [p["name"] for p in cp.get("/v1/policies", headers=auth("dev-pm")).json()]
    assert names.count("guard/50-x") == 1 and "guard/00-baseline" in names


def test_tool_registry_and_manifest_approval(cp) -> None:
    tools = {t["name"]: t for t in cp.get("/v1/tools", headers=auth("dev-pm")).json()}
    assert tools["sql/query"]["pin_status"] == "unobserved"
    assert tools["email/send_email"]["risk"] == "external"
    r = cp.post("/v1/tools/sql/query/approve-manifest", json={}, headers=auth("dev-admin"))
    assert r.status_code == 400  # nothing observed yet: nothing to approve
    r = cp.post(
        "/v1/tools/sql/query/approve-manifest", json={"sha256": "a" * 64}, headers=auth("dev-admin")
    )
    assert r.json()["approved_sha256"] == "a" * 64


def test_approvals_enforce_separation_of_duties(cp, sessions) -> None:
    run = cp.post("/v1/runs", json=RUN, headers=auth("dev-pm")).json()
    with session_scope(sessions) as s:
        a = Approval(
            id=uuid.uuid4(),
            run_id=uuid.UUID(run["run_id"]),
            action="email/send_email",
            request={},
            reason="approve-outbound-email",
        )
        s.add(a)
        approval_id = str(a.id)
    pending = cp.get("/v1/approvals", headers=auth("dev-lead")).json()
    assert [p["id"] for p in pending] == [approval_id]
    assert cp.get("/v1/approvals", headers=auth("dev-borealis")).json() == []
    url = f"/v1/approvals/{approval_id}/decide"
    r = cp.post(url, json={"approve": True}, headers=auth("dev-pm"))
    assert r.status_code == 403 and "separation of duties" in r.json()["detail"]
    assert cp.post(url, json={"approve": True}, headers=auth("dev-borealis")).status_code == 403
    r = cp.post(url, json={"approve": True}, headers=auth("dev-lead"))
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert cp.post(url, json={"approve": False}, headers=auth("dev-lead")).status_code == 409


def test_finish_run(cp) -> None:
    run = cp.post("/v1/runs", json=RUN, headers=auth("dev-pm")).json()
    url = f"/v1/runs/{run['run_id']}/finish"
    assert cp.post(url, json={"status": "succeeded"}, headers=auth("dev-field")).status_code == 403
    assert cp.post(url, json={"status": "succeeded"}, headers=auth("dev-pm")).status_code == 204
    assert (
        cp.get(f"/v1/runs/{run['run_id']}", headers=auth("dev-pm")).json()["status"] == "succeeded"
    )


def test_oidc_access_tokens(settings, sessions) -> None:
    """Keycloak/Entra-style RS256 access token, verified against the IdP's JWKS."""
    idp = generate_signing_key()
    oidc = settings.model_copy(
        update={
            "oidc_issuer": "http://keycloak.test/realms/interlock",
            "oidc_audience": "interlock-control-plane",
            "oidc_jwks_url": "http://keycloak.test/certs",
        }
    )
    app = create_app(oidc, session_factory=sessions)
    app.state.oidc._keys = JwksVerifierKeys(static={"keys": [idp.public_jwk]})
    now = int(time.time())

    def token(**over: object) -> str:
        claims = {
            "iss": oidc.oidc_issuer,
            "aud": "interlock-control-plane",
            "iat": now,
            "exp": now + 300,
            "email": "field.engineer@aurora-energy.example",
        } | over
        return jwt.encode(claims, idp.private_pem, algorithm="RS256", headers={"kid": idp.kid})

    with TestClient(app) as c:
        assert c.get("/v1/me", headers=auth(token()))
        me = c.get("/v1/me", headers=auth(token()))
        assert me.status_code == 200 and me.json()["email"].startswith("field.engineer")
        assert c.get("/v1/me", headers=auth(token(aud="other"))).status_code == 401
        assert c.get("/v1/me", headers=auth(token(exp=now - 10))).status_code == 401
        stranger = token(email="stranger@aurora-energy.example")
        assert c.get("/v1/me", headers=auth(stranger)).status_code == 403


def test_every_route_commits_before_it_replies() -> None:
    """Writes are committed before the 2xx goes out, never after (FastAPI's default)."""
    from fastapi.routing import APIRoute

    from interlock_control_plane.deps import get_db
    from tests.conftest import make_settings

    app = create_app(make_settings("sqlite://"), session_factory=lambda: None)
    found: list[str | None] = []

    def walk(dep) -> None:
        for d in dep.dependencies:
            if d.call is get_db:
                found.append(d.scope)
            walk(d)

    for route in app.routes:
        if isinstance(route, APIRoute):
            walk(route.dependant)
    assert found and set(found) == {"function"}, set(found)


def test_a_client_can_act_on_a_reply_at_once(settings, sessions) -> None:
    """Create an agent, then add its version straight away, over a real server.

    The commit is slowed down so that a commit after the reply (the CI 404 on
    ``interlock-admin apply``) would fail here every time.
    """
    import httpx

    from tests.test_e2e import _free_port, _Server

    def slow_sessions():
        s = sessions()
        commit = s.commit

        def slow_commit() -> None:
            time.sleep(0.3)
            commit()

        s.commit = slow_commit  # type: ignore[method-assign]
        return s

    port = _free_port()
    with (
        _Server(create_app(settings, session_factory=slow_sessions), port),
        httpx.Client(base_url=f"http://127.0.0.1:{port}", headers=auth("dev-admin")) as http,
    ):
        body = {
            "tenant": "aurora-energy",
            "slug": "reply-race-agent",
            "display_name": "Race",
            "owner": "admin@aurora-energy.example",
            "sponsor": "admin@aurora-energy.example",
        }
        assert http.post("/v1/agents", json=body).status_code == 201
        r = http.post("/v1/tenants/aurora-energy/agents/reply-race-agent/versions", json={})
        assert r.status_code == 201, r.text
