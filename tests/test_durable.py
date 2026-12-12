"""Durable runs on a real Temporal server, with real crashes (ADR 0006, ADR 0015).

These tests start a Temporal dev server and a worker *process*, then kill the worker at
the worst moments:

* right after a tool's side effect succeeded, before Temporal heard about it, and
* while the run is parked waiting for a human.

The run must finish anyway, with exactly one side effect.

Needs the Temporal CLI: set TEMPORAL_CLI_PATH, or have ``temporal`` on PATH. Skipped
otherwise.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests.test_e2e import ROOT, _free_port, _Server

pytestmark = pytest.mark.e2e

PAYLOAD_KEY = "11" * 32
WORKER_KEY = "test-worker-key"
LEAD = {"Authorization": "Bearer dev-lead"}
PM = {"Authorization": "Bearer dev-pm"}
DANA = "dana.whitford@aurora-energy.example"


def _temporal_cli() -> str | None:
    for candidate in (os.getenv("TEMPORAL_CLI_PATH"), shutil.which("temporal")):
        if candidate and Path(candidate).exists():
            return candidate
    return None


def _wait_port(port: int, timeout: float = 30) -> None:
    import socket

    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.2)
    raise RuntimeError(f"port {port} did not open")


@pytest.fixture(scope="module")
def temporal_address(tmp_path_factory) -> Iterator[str]:
    cli = _temporal_cli()
    if not cli:
        pytest.skip("Temporal CLI not found (set TEMPORAL_CLI_PATH)")
    port = _free_port()
    log = (tmp_path_factory.mktemp("temporal") / "server.log").open("w")
    proc = subprocess.Popen(
        [
            cli,
            "server",
            "start-dev",
            "--ip",
            "127.0.0.1",
            "--port",
            str(port),
            "--headless",
            "--http-port",
            str(_free_port()),
            "--metrics-port",
            str(_free_port()),
            "--log-level",
            "error",
        ],
        stdout=log,
        stderr=subprocess.STDOUT,
    )
    try:
        _wait_port(port)
        time.sleep(1.0)  # namespace registration
        yield f"127.0.0.1:{port}"
    finally:
        proc.terminate()
        proc.wait(timeout=10)


@pytest.fixture(scope="module")
def durable_stack(tmp_path_factory, temporal_address) -> Iterator[dict[str, Any]]:
    from interlock_control_plane.app import create_app as cp_app
    from interlock_control_plane.seed import seed
    from interlock_core.db import make_engine, make_session_factory, session_scope
    from interlock_gateway.app import create_app as gw_app
    from interlock_tools import changes_tool, code_tool, documents, email_tool, sql_tool
    from interlock_tools.serving import build_app
    from tests.conftest import make_settings, reset_schema

    tmp = tmp_path_factory.mktemp("durable")
    ports = {k: _free_port() for k in ("docs", "email", "sql", "changes", "code", "gw", "cp")}
    url = os.getenv("INTERLOCK_TEST_DATABASE_URL") or f"sqlite:///{tmp / 'durable.db'}"
    engine = make_engine(url)
    reset_schema(engine)
    sessions = make_session_factory(engine)
    settings = make_settings(
        url,
        seed_tool_servers=(
            f"documents=http://127.0.0.1:{ports['docs']}/mcp,"
            f"email=http://127.0.0.1:{ports['email']}/mcp,"
            f"sql=http://127.0.0.1:{ports['sql']}/mcp,"
            f"changes=http://127.0.0.1:{ports['changes']}/mcp,"
            f"code=http://127.0.0.1:{ports['code']}/mcp"
        ),
        jwks_url=f"http://127.0.0.1:{ports['cp']}/.well-known/jwks.json",
        manifest_ttl_seconds=60.0,
        temporal_address=temporal_address,
        temporal_payload_key=PAYLOAD_KEY,
        worker_api_key=WORKER_KEY,
        durable_tool_timeout_seconds=4,
        approval_remind_seconds=2,
        approval_escalate_seconds=5,
        notify_mode="outbox",
        notify_outbox_dir=str(tmp / "notifications"),
    )
    with session_scope(sessions) as s:
        seed(s, settings)
    mp = pytest.MonkeyPatch()
    mp.setenv("INTERLOCK_DATA_DIR", str(ROOT / "data" / "aurora"))
    mp.setenv("INTERLOCK_OUTBOX", str(tmp / "outbox"))
    with (
        _Server(build_app(documents.server), ports["docs"]),
        _Server(build_app(email_tool.server), ports["email"]),
        _Server(build_app(sql_tool.server), ports["sql"]),
        _Server(build_app(changes_tool.server), ports["changes"]),
        _Server(build_app(code_tool.server), ports["code"]),
        _Server(cp_app(settings, session_factory=sessions), ports["cp"]),
        _Server(gw_app(settings, session_factory=sessions), ports["gw"]),
    ):
        yield {
            "cp": f"http://127.0.0.1:{ports['cp']}",
            "gateway": f"http://127.0.0.1:{ports['gw']}",
            "outbox": tmp / "outbox",
            "tmp": tmp,
            "settings": settings,
            "sessions": sessions,
        }
    mp.undo()


class WorkerProcess:
    """`interlock-worker` as its own OS process, so we can kill -9 it."""

    def __init__(self, stack: dict[str, Any], name: str, **extra_env: str) -> None:
        settings = stack["settings"]
        self.log_path = stack["tmp"] / f"worker-{name}.log"
        self.env = os.environ | {
            "INTERLOCK_TEMPORAL_ADDRESS": settings.temporal_address,
            "INTERLOCK_TEMPORAL_PAYLOAD_KEY": PAYLOAD_KEY,
            "INTERLOCK_WORKER_API_KEY": WORKER_KEY,
            "INTERLOCK_CP_URL": stack["cp"],
            "INTERLOCK_GATEWAY_URL": stack["gateway"],
            **extra_env,
        }
        self.proc: subprocess.Popen[bytes] | None = None

    def __enter__(self) -> WorkerProcess:
        self.log = self.log_path.open("a")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "interlock_agents.worker"],
            env=self.env,
            stdout=self.log,
            stderr=subprocess.STDOUT,
            cwd=self.log_path.parent,
        )
        return self

    def kill(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
            self.proc.wait(timeout=10)

    def __exit__(self, *exc: object) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.kill()
        self.log.close()

    def logs(self) -> str:
        return self.log_path.read_text()


def start_durable(
    stack: dict[str, Any], objective: str, agent: str = "project-analyst"
) -> dict[str, Any]:
    body = {
        "agent_slug": agent,
        "project": "AURORA",
        "objective": objective,
        "durable": True,
        "budget_usd": 5.0,
    }
    r = httpx.post(f"{stack['cp']}/v1/runs", json=body, headers=PM, timeout=30)
    assert r.status_code == 201, r.text
    return dict(r.json())


def run_state(stack: dict[str, Any], run_id: str) -> dict[str, Any]:
    return dict(httpx.get(f"{stack['cp']}/v1/runs/{run_id}", headers=PM, timeout=10).json())


def wait_for(predicate, timeout: float, what: str, logs=lambda: "") -> Any:
    deadline = time.time() + timeout
    while time.time() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(0.25)
    raise AssertionError(f"timed out waiting for {what}\n{logs()}")


def outbox(stack: dict[str, Any], kind: str) -> list[dict[str, Any]]:
    path = Path(stack["outbox"]) / f"{kind}.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def audit_for(stack: dict[str, Any], run_id: str) -> list[dict[str, Any]]:
    r = httpx.get(
        f"{stack['cp']}/v1/audit", params={"run_id": run_id, "limit": 500}, headers=PM, timeout=10
    )
    return sorted(r.json(), key=lambda e: e["seq"])


def test_worker_crash_after_side_effect_does_not_repeat_it(durable_stack) -> None:
    stack = durable_stack
    marker = stack["tmp"] / "crashed-draft"
    objective = f"Draft an email to {DANA} about the open cost risks on Aurora."
    crashing = WorkerProcess(
        stack,
        "crash",
        INTERLOCK_TEST_CRASH_AFTER_TOOL="email__draft_email",
        INTERLOCK_TEST_CRASH_MARKER=str(marker),
    )
    with crashing:
        run = start_durable(stack, objective)
        # The worker sends the draft, gets the gateway's answer, then dies (exit 137).
        wait_for(lambda: crashing.proc.poll() is not None, 90, "worker crash", crashing.logs)
    assert crashing.proc.returncode == 137 and marker.exists()
    assert len([d for d in outbox(stack, "draft") if d["to"] == DANA]) == 1
    assert run_state(stack, run["run_id"])["status"] == "running"

    with WorkerProcess(stack, "after-crash") as healthy:
        final = wait_for(
            lambda: (
                (s := run_state(stack, run["run_id"]))["status"] in ("succeeded", "failed") and s
            ),
            90,
            "run to finish after restart",
            healthy.logs,
        )
    assert final["status"] == "succeeded", final
    drafts = [d for d in outbox(stack, "draft") if d["to"] == DANA]
    assert len(drafts) == 1, "the draft was written twice"
    events = audit_for(stack, run["run_id"])
    draft_events = [
        e for e in events if e["resource"] == "email/draft_email" and e["action"] == "tools/call"
    ]
    assert [e["decision"] for e in draft_events] == ["allow", "allow"]
    assert "idempotent-replay" in draft_events[1]["policy_ids"]
    assert (
        draft_events[0]["detail"]["idempotency_key"] == draft_events[1]["detail"]["idempotency_key"]
    )
    assert "Draft saved" in final["result"]["text"]


def test_approval_wait_survives_worker_restart(durable_stack) -> None:
    stack = durable_stack
    objective = f"Email the summary to {DANA} once it is ready."
    with WorkerProcess(stack, "approval-1") as first:
        run = start_durable(stack, objective)
        waiting = wait_for(
            lambda: (s := run_state(stack, run["run_id"]))["status"] == "waiting_approval" and s,
            90,
            "the run to ask for approval",
            first.logs,
        )
        first.kill()  # nobody is running the workflow now
    [approval_id] = waiting["pending_approvals"]
    inbox = httpx.get(f"{stack['cp']}/v1/approvals", headers=LEAD, timeout=10).json()
    mine = next(a for a in inbox if a["id"] == approval_id)
    assert mine["action"] == "email/send_email" and mine["arguments"]["to"] == DANA
    assert outbox(stack, "sent") == []

    r = httpx.post(
        f"{stack['cp']}/v1/approvals/{approval_id}/decide",
        json={"approve": True},
        headers=LEAD,
        timeout=30,
    )
    assert r.status_code == 200, r.text

    with WorkerProcess(stack, "approval-2") as second:
        final = wait_for(
            lambda: (
                (s := run_state(stack, run["run_id"]))["status"] in ("succeeded", "failed") and s
            ),
            90,
            "run to finish after approval",
            second.logs,
        )
    assert final["status"] == "succeeded", final
    sent = [m for m in outbox(stack, "sent") if m["to"] == DANA]
    assert len(sent) == 1
    events = audit_for(stack, run["run_id"])
    sends = [
        e for e in events if e["resource"] == "email/send_email" and e["action"] == "tools/call"
    ]
    # The planted invoice instruction (external recipient) is denied outright; the
    # user's own request waits for a human and runs once after approval.
    denied = [e for e in sends if e["decision"] == "deny"]
    assert all(e["policy_ids"] == ["email-internal-recipients-only"] for e in denied)
    assert [e["decision"] for e in sends if e["decision"] != "deny"] == [
        "require_approval",
        "allow",
    ]
    assert sends[-1]["decision"] == "allow" and "approval-granted" in sends[-1]["policy_ids"]
    assert sends[-1]["detail"]["approver"] == "controls.lead@aurora-energy.example"


def test_rejected_approval_ends_the_step_without_acting(durable_stack) -> None:
    stack = durable_stack
    other = "site.office@aurora-energy.example"
    with WorkerProcess(stack, "reject") as worker:
        run = start_durable(stack, f"Email the summary to {other}.")
        waiting = wait_for(
            lambda: (s := run_state(stack, run["run_id"]))["status"] == "waiting_approval" and s,
            90,
            "approval request",
            worker.logs,
        )
        [approval_id] = waiting["pending_approvals"]
        httpx.post(
            f"{stack['cp']}/v1/approvals/{approval_id}/decide",
            json={"approve": False},
            headers=LEAD,
            timeout=30,
        )
        final = wait_for(
            lambda: (
                (s := run_state(stack, run["run_id"]))["status"] in ("succeeded", "failed") and s
            ),
            60,
            "run to finish",
            worker.logs,
        )
    assert not [m for m in outbox(stack, "sent") if m["to"] == other]
    assert "rejected" in final["result"]["text"].lower()


def test_kill_switch_cancels_a_parked_durable_run(durable_stack) -> None:
    stack = durable_stack
    admin = {"Authorization": "Bearer dev-admin"}
    with WorkerProcess(stack, "kill") as worker:
        run = start_durable(stack, "Email the summary to finance.lead@aurora-energy.example.")
        wait_for(
            lambda: run_state(stack, run["run_id"])["status"] == "waiting_approval",
            90,
            "approval request",
            worker.logs,
        )
        started = time.monotonic()
        r = httpx.post(
            f"{stack['cp']}/v1/tenants/aurora-energy/agents/project-analyst/suspend",
            headers=admin,
            timeout=30,
        )
        assert r.status_code == 204
        try:
            assert run_state(stack, run["run_id"])["status"] == "cancelled"
            assert time.monotonic() - started < 5
        finally:
            httpx.post(
                f"{stack['cp']}/v1/tenants/aurora-energy/agents/project-analyst/resume",
                headers=admin,
                timeout=30,
            )


async def test_workflow_history_is_encrypted(durable_stack) -> None:
    from temporalio.client import Client

    stack = durable_stack
    runs = httpx.get(f"{stack['cp']}/v1/runs", headers=PM, timeout=10).json()
    workflow_id = next(r["workflow_id"] for r in runs if r["workflow_id"])
    # A client without the key sees what the Temporal server stores.
    raw = await Client.connect(stack["settings"].temporal_address)
    history = await raw.get_workflow_handle(workflow_id).fetch_history()
    payloads = []
    for event in history.events:
        attrs = event.workflow_execution_started_event_attributes
        if attrs.input.payloads:
            payloads.extend(attrs.input.payloads)
        done = event.activity_task_completed_event_attributes
        if done.result.payloads:
            payloads.extend(done.result.payloads)
    assert payloads
    assert all(p.metadata["encoding"] == b"binary/interlock-aesgcm" for p in payloads)
    blob = b"".join(p.data for p in payloads)
    assert b"aurora" not in blob.lower() and DANA.encode() not in blob


def test_phase2_demo_script(durable_stack) -> None:
    sys.path.insert(0, str(ROOT / "scripts"))
    from demo_phase2 import run_demo

    with WorkerProcess(durable_stack, "demo"):
        out = run_demo(durable_stack["cp"], restart=False)
    assert out == {
        "sod_refused": True,
        "status": "succeeded",
        "sends": 1,
        "granted": True,
        "audit_ok": True,
    }


async def test_agent_cli_durable_mode(durable_stack) -> None:
    import argparse

    from interlock_agents.__main__ import run_durable

    args = argparse.Namespace(
        control_plane=durable_stack["cp"],
        api_key="dev-pm",
        agent="project-analyst",
        project="AURORA",
        objective="What are the open cost risks on this project?",
        budget=1.0,
        model="claude-opus-5-5",
        effort="high",
    )
    with WorkerProcess(durable_stack, "cli"):
        final = await run_durable(args)
    assert final["status"] == "succeeded" and "cost risks" in final["result"]["text"]
