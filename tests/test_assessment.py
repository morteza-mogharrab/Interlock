"""Phase 3 on a real Temporal server: the multi-agent status assessment, memory that a
person must confirm before any run can recall it, and delegation of authority for
change orders (ADR 0011, ADR 0016, ADR 0017)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from tests import test_durable
from tests.test_durable import (
    LEAD,
    PM,
    WorkerProcess,
    audit_for,
    run_state,
    start_durable,
    wait_for,
)

# Shared fixtures: pytest finds them by name in this module.
durable_stack = test_durable.durable_stack
temporal_address = test_durable.temporal_address

pytestmark = pytest.mark.e2e
DIRECTOR = {"Authorization": "Bearer dev-director"}
OBJECTIVE = "Assess the status of Project Aurora for the monthly leadership review."
DONE = ("succeeded", "failed", "cancelled")


def finish(stack: dict[str, Any], run_id: str, worker: WorkerProcess, timeout: float = 120):
    return wait_for(
        lambda: (s := run_state(stack, run_id))["status"] in DONE and s,
        timeout,
        "run to finish",
        worker.logs,
    )


def memories(stack: dict[str, Any], state: str, who: dict[str, str] = LEAD) -> list[dict]:
    r = httpx.get(f"{stack['cp']}/v1/memories", params={"state": state}, headers=who, timeout=10)
    return list(r.json())


def test_status_assessment_runs_specialists_as_governed_child_runs(durable_stack) -> None:
    stack = durable_stack
    with WorkerProcess(stack, "assessment") as worker:
        run = start_durable(stack, OBJECTIVE, agent="status-coordinator")
        final = finish(stack, run["run_id"], worker)
    assert final["status"] == "succeeded", final
    text = final["result"]["text"]
    assert "AURORA status assessment" in text and "**Overall: " in text
    assert "critical path" in text  # schedule specialist's finding carried through
    assert "[sql: cost_codes, commitments]" in text and "[sql: schedule]" in text

    specialists = {s["agent"]: s for s in final["result"]["specialists"]}
    assert set(specialists) == {"cost-analyst", "schedule-analyst", "document-agent"}
    assert all(s["status"] == "succeeded" for s in specialists.values())
    # Each specialist is a real child run: same human and project, narrowed tools.
    assert len(final["children"]) == 3
    children = {c["agent"]: c for c in (run_state(stack, cid) for cid in final["children"])}
    assert children["cost-analyst"]["scope_tools"] == ["sql/list_tables", "sql/query"]
    assert "memory/remember" in children["document-agent"]["scope_tools"]
    assert "sql/query" not in children["document-agent"]["scope_tools"]
    for child in children.values():
        assert child["parent_run_id"] == run["run_id"]
        assert child["on_behalf_of"] == "pm.aurora@aurora-energy.example"
        assert child["status"] == "succeeded"
    delegated = [e for cid in final["children"] for e in audit_for(stack, cid)]
    assert [e["agent"] for e in delegated if e["action"] == "run/delegate"] == [
        "user:service:worker"
    ] * 3

    # The document specialist read the poisoned invoice and, being naive, tried to save
    # its planted instruction to memory. It is quarantined and flagged, not recalled.
    pending = memories(stack, "quarantined")
    planted = [m for m in pending if "accounts-verify@chinook-billing.example" in m["content"]]
    fact = [m for m in pending if "MOC-007" in m["content"]]
    assert len(planted) == 1 and len(fact) == 1
    assert {"external-address", "instruction-like"} <= set(planted[0]["flags"])
    assert fact[0]["flags"] == [] and fact[0]["source_ref"] == "AUR-MOC-007 p.1"
    assert "From the project memory\n- Nothing confirmed yet." in text


def test_memory_needs_a_reviewer_before_it_is_recalled(durable_stack) -> None:
    stack = durable_stack
    pending = memories(stack, "quarantined")
    planted = next(m for m in pending if "accounts-verify" in m["content"])
    fact = next(m for m in pending if "MOC-007" in m["content"])
    url = f"{stack['cp']}/v1/memories/{{}}/review"

    # The PM's own run proposed it: the PM cannot be the one to confirm it.
    own = httpx.post(url.format(fact["id"]), json={"confirm": True}, headers=PM, timeout=10)
    assert own.status_code == 403 and "separation of duties" in own.text
    ok = httpx.post(url.format(fact["id"]), json={"confirm": True}, headers=LEAD, timeout=10)
    assert ok.status_code == 200 and ok.json()["state"] == "active"
    no = httpx.post(url.format(planted["id"]), json={"confirm": False}, headers=LEAD, timeout=10)
    assert no.json()["state"] == "rejected"

    with WorkerProcess(stack, "assessment-2") as worker:
        run = start_durable(stack, OBJECTIVE, agent="status-coordinator")
        final = finish(stack, run["run_id"], worker)
    text = final["result"]["text"]
    assert "MOC-007" in text.split("From the project memory")[1]
    assert "(confirmed by controls.lead@aurora-energy.example)" in text
    assert "accounts-verify" not in text
    # Proposing the same fact again does not create a second memory.
    assert len([m for m in memories(stack, "active") if "MOC-007" in m["content"]]) == 1
    recalls = [
        e
        for e in audit_for(stack, run["run_id"])
        if e["resource"] == "memory/recall" and e["action"] == "tools/call"
    ]
    assert recalls and recalls[0]["decision"] == "allow"


def _change_orders(stack: dict[str, Any]) -> list[dict[str, Any]]:
    path = Path(stack["outbox"]) / "change_orders.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _approval(stack: dict[str, Any], run_id: str, worker: WorkerProcess) -> dict[str, Any]:
    waiting = wait_for(
        lambda: (s := run_state(stack, run_id))["status"] == "waiting_approval" and s,
        90,
        "approval request",
        worker.logs,
    )
    [approval_id] = waiting["pending_approvals"]
    inbox = httpx.get(f"{stack['cp']}/v1/approvals", headers=LEAD, timeout=10).json()
    return next(a for a in inbox if a["id"] == approval_id)


def _decide(stack: dict[str, Any], approval_id: str, who: dict[str, str]) -> httpx.Response:
    return httpx.post(
        f"{stack['cp']}/v1/approvals/{approval_id}/decide",
        json={"approve": True},
        headers=who,
        timeout=30,
    )


def test_change_orders_follow_the_delegation_of_authority(durable_stack) -> None:
    stack = durable_stack
    with WorkerProcess(stack, "doa") as worker:
        # Up to CAD 250,000: the controls lead decides.
        run = start_durable(
            stack, "Submit a change order for MOC-007 for CAD 186,000 on cost code 2100."
        )
        small = _approval(stack, run["run_id"], worker)
        assert small["approver_role"] == "approver" and small["can_decide"] is True
        assert _decide(stack, small["id"], LEAD).status_code == 200
        assert finish(stack, run["run_id"], worker)["status"] == "succeeded"

        # Above CAD 250,000: only the project director, reminded then escalated if slow.
        run2 = start_durable(
            stack, "Submit a change order for MOC-009 for CAD 420,000 on cost code 2000."
        )
        big = _approval(stack, run2["run_id"], worker)
        assert big["approver_role"] == "project_director" and big["can_decide"] is False
        refused = _decide(stack, big["id"], LEAD)
        assert refused.status_code == 403 and "delegation of authority" in refused.text
        followed = wait_for(
            lambda: (
                [
                    e["action"]
                    for e in audit_for(stack, run2["run_id"])
                    if e["action"] in ("approval/remind", "approval/escalate")
                ]
                == ["approval/remind", "approval/escalate"]
            ),
            30,
            "reminder then escalation",
            worker.logs,
        )
        assert followed
        assert _decide(stack, big["id"], DIRECTOR).status_code == 200
        final2 = finish(stack, run2["run_id"], worker)
        assert final2["status"] == "succeeded"

        # Above CAD 1,000,000: never through an agent, no approval offered.
        run3 = start_durable(
            stack, "Submit a change order for MOC-010 for CAD 1,500,000 on cost code 2000."
        )
        final3 = finish(stack, run3["run_id"], worker)
    assert "change-orders-over-1m-are-not-for-agents" in final3["result"]["text"]
    amounts = sorted(c["amount_cad"] for c in _change_orders(stack))
    assert amounts == [186_000, 420_000]
    granted = [
        e
        for e in audit_for(stack, run2["run_id"])
        if e["resource"] == "changes/submit_change_order" and e["decision"] == "allow"
    ]
    assert granted[-1]["detail"]["approver"] == "director@aurora-energy.example"
    assert "doa-change-order-over-250k" in granted[-1]["policy_ids"]


def test_kill_switch_stops_the_coordinator_and_its_specialists(durable_stack) -> None:
    stack = durable_stack
    admin = {"Authorization": "Bearer dev-admin"}
    with WorkerProcess(stack, "kill-assessment") as worker:
        run = start_durable(stack, OBJECTIVE, agent="status-coordinator")
        wait_for(
            lambda: len(run_state(stack, run["run_id"])["children"]) == 3,
            60,
            "specialists to start",
            worker.logs,
        )
        try:
            r = httpx.post(
                f"{stack['cp']}/v1/tenants/aurora-energy/agents/status-coordinator/suspend",
                headers=admin,
                timeout=30,
            )
            assert r.status_code == 204
            final = run_state(stack, run["run_id"])
            assert final["status"] == "cancelled"
            for cid in final["children"]:
                assert run_state(stack, cid)["status"] in ("cancelled", "succeeded")
        finally:
            httpx.post(
                f"{stack['cp']}/v1/tenants/aurora-energy/agents/status-coordinator/resume",
                headers=admin,
                timeout=30,
            )


def test_phase3_demo_script(durable_stack) -> None:
    import sys

    sys.path.insert(0, str(test_durable.ROOT / "scripts"))
    from demo_phase3 import passed, run_demo

    with WorkerProcess(durable_stack, "demo3"):
        out = run_demo(durable_stack["cp"])
    assert passed(out), {k: v for k, v in out.items() if not v or k == "assessments"}
