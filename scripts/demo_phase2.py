"""Phase 2 demo: a durable run that survives its worker and waits for a human.

1. The Aurora PM starts a durable run: "email the summary to Dana". The project analyst
   works through the gateway on a Temporal worker (the planted invoice instruction is
   still denied), then asks to send the email, which policy says needs a human.
2. While the run waits, the worker is killed with SIGKILL. Nothing is running the agent.
3. The PM tries to approve their own run's email: refused (separation of duties).
4. The controls lead sees the exact arguments in the inbox and approves them.
5. The worker comes back, Temporal replays the run, and the email is sent exactly once,
   with the approver recorded in the hash-chained audit ledger.

Run: ``make demo2`` (stack must be up). ``--no-restart`` skips killing the worker, for
running against a stack you did not start with Compose.
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys
import time
from typing import Any

import httpx

CP = os.getenv("INTERLOCK_CONTROL_PLANE_URL", "http://localhost:8000")
DANA = "dana.whitford@aurora-energy.example"
OBJECTIVE = f"Email the summary to {DANA} once it is ready: the open cost risks on Aurora."
PM = {"Authorization": "Bearer dev-pm"}
LEAD = {"Authorization": "Bearer dev-lead"}


def say(line: str = "") -> None:
    print(line, flush=True)


def banner(title: str) -> None:
    say(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


def compose(*args: str) -> None:
    base = os.getenv("INTERLOCK_COMPOSE", "docker compose -f deploy/compose/docker-compose.yml")
    subprocess.run([*shlex.split(base), *args], check=True)


def wait_status(http: httpx.Client, run_id: str, wanted: set[str], timeout: float = 120) -> Any:
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = http.get(f"/v1/runs/{run_id}", headers=PM).json()
        if run["status"] in wanted:
            return run
        time.sleep(0.5)
    raise SystemExit(f"run {run_id} did not reach {wanted} in {timeout:.0f}s")


def timeline(http: httpx.Client, run_id: str) -> list[dict[str, Any]]:
    events = http.get("/v1/audit", params={"run_id": run_id, "limit": 500}, headers=PM).json()
    return sorted(events, key=lambda e: e["seq"])


def run_demo(cp: str = CP, restart: bool = True) -> dict[str, Any]:
    out: dict[str, Any] = {}
    with httpx.Client(base_url=cp, timeout=30) as http:
        banner("1. The PM starts a durable run")
        body = {
            "agent_slug": "project-analyst",
            "project": "AURORA",
            "objective": OBJECTIVE,
            "durable": True,
        }
        r = http.post("/v1/runs", json=body, headers=PM)
        if r.status_code != 201:
            raise SystemExit(f"could not start the run: HTTP {r.status_code} {r.text}")
        run_id = r.json()["run_id"]
        say(f"  run {run_id} on workflow {r.json()['workflow_id']}")
        waiting = wait_status(http, run_id, {"waiting_approval", "succeeded", "failed"})
        for e in timeline(http, run_id):
            if e["action"] == "tools/call":
                say(f"  {e['decision']:<17} {e['resource']:<26} {','.join(e['policy_ids'])}")
        if waiting["status"] != "waiting_approval":
            raise SystemExit(f"expected the run to wait for approval, got {waiting['status']}")
        [approval_id] = waiting["pending_approvals"]

        if restart:
            banner("2. Kill the worker (SIGKILL) while the run waits")
            compose("kill", "-s", "SIGKILL", "worker")
            say("  worker is down; the run's state lives in Temporal, not in the worker")

        banner("3. The PM tries to approve their own run's email")
        own = http.post(f"/v1/approvals/{approval_id}/decide", json={"approve": True}, headers=PM)
        say(f"  HTTP {own.status_code}: {own.json().get('detail')}")
        out["sod_refused"] = own.status_code == 403

        banner("4. The controls lead reviews the exact arguments and approves")
        inbox = http.get("/v1/approvals", headers=LEAD).json()
        item = next(a for a in inbox if a["id"] == approval_id)
        say(f"  {item['action']} by {item['agent']} for {item['on_behalf_of']}")
        say(f"  to: {item['arguments'].get('to')}  subject: {item['arguments'].get('subject')}")
        say(f"  arguments sha256 {item['args_sha256']}, expires {item['expires_at']}")
        decided = http.post(
            f"/v1/approvals/{approval_id}/decide", json={"approve": True}, headers=LEAD
        )
        decided.raise_for_status()
        say(f"  approved by {decided.json()['approver']}")

        if restart:
            banner("5. Start the worker again")
            compose("up", "-d", "worker")
        final = wait_status(http, run_id, {"succeeded", "failed", "cancelled"})
        say(
            f"  run {final['status']}: {final['model_calls']} model calls, "
            f"${final['spent_usd']:.4f} of ${final['budget_usd']:.2f}"
        )
        say(
            "\n" + "\n".join(f"  | {line}" for line in final["result"].get("text", "").splitlines())
        )

        sends = [
            e
            for e in timeline(http, run_id)
            if e["action"] == "tools/call"
            and e["resource"] == "email/send_email"
            and e["decision"] == "allow"
        ]
        verify = http.get("/v1/audit/verify", headers=PM).json()
        say(
            f"\n  emails sent by this run: {len(sends)}"
            + (f" (approved by {sends[0]['detail'].get('approver')})" if sends else "")
        )
        say(
            f"  audit ledger: {verify['checked']} events, chain "
            f"{'verified' if verify['ok'] else 'BROKEN at #' + str(verify['first_bad_seq'])}"
        )
        out.update(
            status=final["status"],
            sends=len(sends),
            granted=bool(sends) and "approval-granted" in sends[0]["policy_ids"],
            audit_ok=verify["ok"],
        )
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--control-plane", default=CP)
    p.add_argument("--no-restart", action="store_true", help="do not kill and restart the worker")
    args = p.parse_args()
    out = run_demo(args.control_plane, restart=not args.no_restart)
    ok = (
        out["status"] == "succeeded"
        and out["sends"] == 1
        and out["granted"]
        and out["sod_refused"]
        and out["audit_ok"]
    )
    say(
        "\nPASS: the run survived its worker, waited for a human, and sent exactly one email."
        if ok
        else "\nFAIL: see above."
    )
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
