"""Control plane side of durable runs, with a recording stand-in for Temporal."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from interlock_control_plane.app import create_app
from interlock_core.db import session_scope
from interlock_core.keys import JwksVerifierKeys
from interlock_core.models import Approval, AuditEvent, Run, RunStatus
from interlock_core.tokens import verify_run_token

RUN = {
    "agent_slug": "project-analyst",
    "project": "AURORA",
    "objective": "Draft an email to dana.whitford@aurora-energy.example about cost risks",
    "durable": True,
}
WORKER = {"Authorization": "Bearer test-worker-key"}


def auth(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


class FakeHandle:
    def __init__(self, client: FakeTemporal, wid: str) -> None:
        self.client, self.wid = client, wid

    async def signal(self, name: str, arg: Any) -> None:
        self.client.signals.append((self.wid, name, arg))

    async def cancel(self) -> None:
        self.client.cancelled.append(self.wid)


class FakeTemporal:
    def __init__(self) -> None:
        self.started: list[dict[str, Any]] = []
        self.signals: list[tuple[str, str, Any]] = []
        self.cancelled: list[str] = []
        self.fail = False

    async def start_workflow(self, name: str, arg: Any, *, id: str, task_queue: str) -> None:
        if self.fail:
            raise RuntimeError("temporal is down")
        self.started.append({"name": name, "arg": arg, "id": id, "task_queue": task_queue})

    def get_workflow_handle(self, wid: str) -> FakeHandle:
        return FakeHandle(self, wid)


@pytest.fixture
def temporal() -> FakeTemporal:
    return FakeTemporal()


@pytest.fixture
def cp(settings, sessions, temporal):
    with TestClient(create_app(settings, session_factory=sessions, temporal_client=temporal)) as c:
        yield c


def start(cp) -> dict[str, Any]:
    r = cp.post("/v1/runs", json=RUN, headers=auth("dev-pm"))
    assert r.status_code == 201, r.text
    return r.json()


def test_durable_run_starts_a_workflow_and_returns_no_token(cp, temporal):
    run = start(cp)
    assert run["token"] is None and run["workflow_id"] == f"run-{run['run_id']}"
    [wf] = temporal.started
    assert wf["name"] == "AgentRunWorkflow" and wf["id"] == run["workflow_id"]
    assert wf["task_queue"] == "interlock-agents"
    assert wf["arg"]["run_id"] == run["run_id"] and wf["arg"]["project"] == "AURORA"
    # Nothing secret goes into workflow history.
    assert set(wf["arg"]) == {
        "run_id",
        "project",
        "objective",
        "model",
        "effort",
        "max_turns",
        "max_tokens",
        "approval_timeout_seconds",
        "tool_timeout_seconds",
        "approval_remind_seconds",
        "approval_escalate_seconds",
    }
    assert "eyJ" not in str(wf["arg"])  # no JWTs
    detail = cp.get(f"/v1/runs/{run['run_id']}", headers=auth("dev-pm")).json()
    assert detail["workflow_id"] == run["workflow_id"] and detail["status"] == "running"
    listed = cp.get("/v1/runs", headers=auth("dev-pm")).json()
    assert [r["run_id"] for r in listed] == [run["run_id"]]


def test_runs_list_is_limited_to_your_projects(cp):
    start(cp)
    assert cp.get("/v1/runs", headers=auth("dev-borealis")).json() == []
    assert len(cp.get("/v1/runs", headers=auth("dev-admin")).json()) == 1


def test_temporal_down_fails_the_run_cleanly(cp, temporal, sessions):
    temporal.fail = True
    r = cp.post("/v1/runs", json=RUN, headers=auth("dev-pm"))
    assert r.status_code == 503
    with session_scope(sessions) as s:
        run = s.execute(select(Run)).scalar_one()
        assert run.status is RunStatus.failed


def test_internal_routes_need_the_worker_key(cp):
    run = start(cp)
    url = f"/v1/internal/runs/{run['run_id']}/token"
    assert cp.post(url).status_code == 401
    assert cp.post(url, headers=auth("dev-admin")).status_code == 401
    assert cp.post(url, headers=auth("wrong")).status_code == 401


def test_worker_gets_a_short_lived_token_for_the_run(cp, settings):
    run = start(cp)
    r = cp.post(f"/v1/internal/runs/{run['run_id']}/token", headers=WORKER)
    assert r.status_code == 200, r.text
    keys = JwksVerifierKeys(static=cp.get("/.well-known/jwks.json").json())
    claims = verify_run_token(settings, keys, r.json()["token"])
    assert claims.run_id == run["run_id"]
    assert claims.on_behalf_of == "pm.aurora@aurora-energy.example"
    assert r.json()["expires_in"] == settings.token_ttl_seconds


def test_no_token_for_finished_or_unknown_runs(cp):
    run = start(cp)
    done = {"status": "succeeded", "result": {"text": "ok", "stop_reason": "end_turn"}}
    assert (
        cp.post(
            f"/v1/internal/runs/{run['run_id']}/complete", json=done, headers=WORKER
        ).status_code
        == 204
    )
    assert cp.post(f"/v1/internal/runs/{run['run_id']}/token", headers=WORKER).status_code == 409
    assert cp.post(f"/v1/internal/runs/{uuid.uuid4()}/token", headers=WORKER).status_code == 404


def test_status_and_completion_are_recorded_and_audited(cp, sessions):
    run = start(cp)
    rid = run["run_id"]
    r = cp.post(
        f"/v1/internal/runs/{rid}/status", json={"status": "waiting_approval"}, headers=WORKER
    )
    assert r.status_code == 204
    assert cp.get(f"/v1/runs/{rid}", headers=auth("dev-pm")).json()["status"] == "waiting_approval"
    result = {"text": "Draft saved.", "stop_reason": "end_turn"}
    cp.post(
        f"/v1/internal/runs/{rid}/complete",
        json={"status": "succeeded", "result": result},
        headers=WORKER,
    )
    detail = cp.get(f"/v1/runs/{rid}", headers=auth("dev-pm")).json()
    assert detail["status"] == "succeeded" and detail["result"]["text"] == "Draft saved."
    with session_scope(sessions) as s:
        e = s.execute(select(AuditEvent).where(AuditEvent.action == "run/complete")).scalar_one()
        assert e.agent == "user:service:worker" and "Draft saved" not in str(e.detail)
        assert len(e.detail["result_sha256"]) == 64


def _pending_approval(sessions, run_id: str) -> str:
    with session_scope(sessions) as s:
        a = Approval(
            run_id=uuid.UUID(run_id),
            action="email/send_email",
            request={"arguments": {"to": "dana.whitford@aurora-energy.example", "body": "hi"}},
            reason="approve-outbound-email",
        )
        s.add(a)
        s.flush()
        return str(a.id)


def test_deciding_an_approval_signals_the_workflow(cp, sessions, temporal):
    run = start(cp)
    approval_id = _pending_approval(sessions, run["run_id"])
    inbox = cp.get("/v1/approvals", headers=auth("dev-lead")).json()
    assert inbox[0]["arguments"]["to"] == "dana.whitford@aurora-energy.example"
    assert inbox[0]["agent"] == "project-analyst"
    # Separation of duties still applies: the PM cannot approve their own run's action.
    assert (
        cp.post(
            f"/v1/approvals/{approval_id}/decide", json={"approve": True}, headers=auth("dev-pm")
        ).status_code
        == 403
    )
    r = cp.post(
        f"/v1/approvals/{approval_id}/decide", json={"approve": True}, headers=auth("dev-lead")
    )
    assert r.status_code == 200, r.text
    [(wid, name, arg)] = temporal.signals
    assert wid == run["workflow_id"] and name == "approval_decided"
    assert arg == {
        "approval_id": approval_id,
        "approved": True,
        "approver": "controls.lead@aurora-energy.example",
    }
    status = cp.get(f"/v1/internal/approvals/{approval_id}", headers=WORKER).json()
    assert status["status"] == "approved"


def test_kill_switch_cancels_active_durable_runs(cp, sessions, temporal):
    run = start(cp)
    r = cp.post(
        "/v1/tenants/aurora-energy/agents/project-analyst/suspend", headers=auth("dev-admin")
    )
    assert r.status_code == 204
    assert temporal.cancelled == [run["workflow_id"]]
    assert (
        cp.get(f"/v1/runs/{run['run_id']}", headers=auth("dev-pm")).json()["status"] == "cancelled"
    )
    # And the worker can no longer get a token, so even an in-flight step stops.
    assert cp.post(f"/v1/internal/runs/{run['run_id']}/token", headers=WORKER).status_code == 409
    # A late completion from the workflow keeps the result but not a "succeeded" status.
    done = {"status": "succeeded", "result": {"text": "late", "stop_reason": "end_turn"}}
    cp.post(f"/v1/internal/runs/{run['run_id']}/complete", json=done, headers=WORKER)
    assert (
        cp.get(f"/v1/runs/{run['run_id']}", headers=auth("dev-pm")).json()["status"] == "cancelled"
    )


def test_user_cancel_stops_the_workflow(cp, temporal):
    run = start(cp)
    r = cp.post(
        f"/v1/runs/{run['run_id']}/finish", json={"status": "cancelled"}, headers=auth("dev-pm")
    )
    assert r.status_code == 204
    assert temporal.cancelled == [run["workflow_id"]]


def test_cors_allows_the_console_origin_only(cp):
    ok = cp.options(
        "/v1/me",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
    )
    assert ok.headers.get("access-control-allow-origin") == "http://localhost:5173"
    bad = cp.options(
        "/v1/me",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in bad.headers
