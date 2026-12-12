"""Phase 3 delegation of authority (ADR 0016): change-order policies, approval routing by
role, reminders and escalation, and the policy simulator."""

from __future__ import annotations

import uuid
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from interlock_control_plane import service
from interlock_control_plane.app import create_app as create_cp
from interlock_core.db import session_scope
from interlock_core.models import Approval, AuditEvent
from interlock_core.policy import Effect, PolicyEngine
from interlock_gateway.app import create_app as create_gw
from tests.helpers import start_run
from tests.test_gateway import FakeUpstream, call
from tests.test_policy import CTX, FIELD, PM, agent, invoke

ROOT = Path(__file__).resolve().parent.parent
CO = "changes/submit_change_order"


def co(amount: int) -> dict[str, object]:
    return {"project": "AURORA", "cost_code": "2100", "amount_cad": amount, "description": "x"}


@pytest.fixture(scope="module")
def policies() -> PolicyEngine:
    return PolicyEngine.from_dir(ROOT / "policies")


@pytest.mark.parametrize(
    ("amount", "effect", "policy", "role"),
    [
        (40_000, Effect.allow, "agent-may-use-registered-tools", None),
        (186_000, Effect.require_approval, "doa-change-order-up-to-250k", "approver"),
        (420_000, Effect.require_approval, "doa-change-order-over-250k", "project_director"),
        (1_500_000, Effect.deny, "change-orders-over-1m-are-not-for-agents", None),
        (0, Effect.deny, "change-orders-need-an-amount", None),
    ],
)
def test_change_orders_follow_the_doa_table(policies, amount, effect, policy, role) -> None:
    d = invoke(policies, agent({CO}), CO, co(amount))
    assert d.effect is effect and policy in d.policy_ids
    if role:
        assert policies.approval_routing(d.policy_ids)["approver_role"] == role


def test_only_project_controls_may_submit_change_orders(policies) -> None:
    d = invoke(policies, agent({CO}), CO, co(40_000), user=FIELD)
    assert d.effect is Effect.deny and "change-orders-require-project-controls" in d.policy_ids
    assert invoke(policies, agent({CO}), CO, co(40_000), user=PM, ctx=CTX).effect is Effect.allow


def test_routing_picks_the_most_senior_role(policies) -> None:
    both = ("doa-change-order-up-to-250k", "doa-change-order-over-250k")
    assert policies.approval_routing(both) == {
        "approver_role": "project_director",
        "escalate_to": "admin",
    }
    assert policies.approval_routing(("doa-change-order-up-to-250k",)) == {
        "approver_role": "approver",
        "escalate_to": "project_director",
    }
    # Plain approvals (no annotations): any approver, escalating to an admin.
    assert policies.approval_routing(("email-internal-needs-approval",)) == {
        "approver_role": "approver",
        "escalate_to": "admin",
    }


def _approval(**request: object) -> Approval:
    return Approval(id=uuid.uuid4(), status="pending", request=dict(request))


def test_approval_deciders() -> None:
    assert service.approval_deciders(_approval()) == {"approver", "admin"}
    director = _approval(approver_role="project_director", escalate_to="admin")
    assert service.approval_deciders(director) == {"project_director"}
    director.request = dict(director.request) | {"escalated": True}
    assert service.approval_deciders(director) == {"project_director", "admin"}


# --- Gateway + control plane --------------------------------------------------------


@pytest.fixture
def gw(settings, sessions, keys):
    http = httpx.AsyncClient(transport=httpx.MockTransport(FakeUpstream()))
    app = create_gw(settings, http_client=http, session_factory=sessions, keys=keys)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def cp(settings, sessions):
    with TestClient(create_cp(settings, session_factory=sessions)) as c:
        yield c


def auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


WORKER = {"Authorization": "Bearer test-worker-key"}


def _ask(gw, settings, sessions, amount: int) -> str:
    _, token = start_run(sessions, settings, agent_slug="project-analyst")
    r = call(gw, token, "changes", "submit_change_order", co(amount))
    assert r["result"]["structuredContent"]["interlock_decision"] == "require_approval", r
    return str(r["result"]["structuredContent"]["approval_id"])


def test_big_change_order_needs_the_director_until_escalated(gw, cp, settings, sessions):
    aid = _ask(gw, settings, sessions, 420_000)
    inbox = {a["id"]: a for a in cp.get("/v1/approvals", headers=auth("dev-lead")).json()}
    assert inbox[aid]["approver_role"] == "project_director"
    assert inbox[aid]["escalate_to"] == "admin" and inbox[aid]["can_decide"] is False
    director = {a["id"]: a for a in cp.get("/v1/approvals", headers=auth("dev-director")).json()}
    assert director[aid]["can_decide"] is True

    decide = f"/v1/approvals/{aid}/decide"
    lead = cp.post(decide, json={"approve": True}, headers=auth("dev-lead"))
    assert lead.status_code == 403 and "delegation of authority" in lead.text
    assert cp.post(decide, json={"approve": True}, headers=auth("dev-admin")).status_code == 403

    follow = f"/v1/internal/approvals/{aid}/follow-up"
    assert cp.post(follow, json={"step": "remind"}).status_code in (401, 403)
    r = cp.post(follow, json={"step": "remind"}, headers=WORKER).json()
    assert r["changed"] is True and r["reminders"] == 1
    r = cp.post(follow, json={"step": "escalate"}, headers=WORKER).json()
    assert r["changed"] is True and r["to_role"] == "admin"
    assert cp.post(follow, json={"step": "escalate"}, headers=WORKER).json()["changed"] is False

    after = {a["id"]: a for a in cp.get("/v1/approvals", headers=auth("dev-admin")).json()}
    assert after[aid]["escalated"] is True and after[aid]["reminders"] == 1
    assert cp.post(decide, json={"approve": True}, headers=auth("dev-admin")).status_code == 200
    # Decided: nothing more to follow up.
    assert cp.post(follow, json={"step": "remind"}, headers=WORKER).json()["changed"] is False

    with session_scope(sessions) as s:
        actions = [
            e.action
            for e in s.execute(select(AuditEvent).order_by(AuditEvent.seq)).scalars()
            if e.action.startswith("approval/")
        ]
        assert actions[-3:] == ["approval/remind", "approval/escalate", "approval/decide"]


def test_small_change_order_is_for_any_approver(gw, cp, settings, sessions):
    aid = _ask(gw, settings, sessions, 186_000)
    r = cp.post(f"/v1/approvals/{aid}/decide", json={"approve": True}, headers=auth("dev-lead"))
    assert r.status_code == 200, r.text


# --- Simulator ----------------------------------------------------------------------

SIM = {
    "agent_slug": "project-analyst",
    "user_email": "pm.aurora@aurora-energy.example",
    "project": "AURORA",
    "tool": CO,
    "arguments": co(186_000),
}
LOWER_LIMIT = """
@id("doa-change-order-over-100k")
@approver_role("project_director")
@escalate_to("admin")
permit (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"changes/submit_change_order"
)
when { context has amount_cad && context.amount_cad > 100000 };
"""


def test_simulator_shows_the_effect_of_a_policy_change(cp) -> None:
    same = cp.post("/v1/policies/simulate", json=SIM, headers=auth("dev-lead"))
    assert same.status_code == 200, same.text
    body = same.json()
    assert body["changed"] is False and body["current"]["approver_role"] == "approver"
    assert body["context"]["amount_cad"] == 186_000

    change = {"approval/20-lower-limit": {"kind": "approval", "cedar": LOWER_LIMIT}}
    r = cp.post("/v1/policies/simulate", json=SIM | {"changes": change}, headers=auth("dev-lead"))
    body = r.json()
    assert body["changed"] is True
    assert body["proposed"]["approver_role"] == "project_director"
    assert "doa-change-order-over-100k" in body["proposed"]["policy_ids"]
    # Nothing was saved.
    names = [p["name"] for p in cp.get("/v1/policies", headers=auth("dev-lead")).json()]
    assert "approval/20-lower-limit" not in names

    retire = {"guard/30-change-orders": {"kind": "guard", "cedar": ""}}
    big = SIM | {"arguments": co(1_500_000), "changes": retire}
    body = cp.post("/v1/policies/simulate", json=big, headers=auth("dev-lead")).json()
    assert body["current"]["decision"] == "deny" and body["proposed"]["decision"] != "deny"


def test_simulator_rejects_bad_policy_and_needs_an_approver(cp) -> None:
    bad = SIM | {"changes": {"guard/x": {"kind": "guard", "cedar": "permit (oops"}}}
    assert cp.post("/v1/policies/simulate", json=bad, headers=auth("dev-lead")).status_code == 400
    assert cp.post("/v1/policies/simulate", json=SIM, headers=auth("dev-field")).status_code == 403
