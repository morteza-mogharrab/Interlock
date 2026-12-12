"""Run the project analyst as a signed-in human would.

    interlock-agent --api-key dev-pm --project AURORA \\
        --objective "What are the open cost risks on Aurora?"

1. starts a run on the control plane as the signed-in user (the run token comes back),
2. runs the agent loop through the gateway,
3. finishes the run and prints what it cost and what Interlock decided.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from typing import Any

import httpx

from interlock_agents.analyst import DEFAULT_MODEL, AgentResult, run_analyst


def _args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="interlock-agent", description=__doc__.split("\n")[0])
    p.add_argument(
        "--control-plane", default=os.getenv("INTERLOCK_CP_URL", "http://localhost:8000")
    )
    p.add_argument("--gateway", default=os.getenv("INTERLOCK_GATEWAY_URL", "http://localhost:8080"))
    p.add_argument(
        "--api-key",
        default=os.getenv("INTERLOCK_API_KEY", "dev-pm"),
        help="your control-plane credential (dev key or OIDC access token)",
    )
    p.add_argument("--agent", default="project-analyst")
    p.add_argument("--project", default="AURORA")
    p.add_argument(
        "--objective",
        default="What are the open cost risks on this project? "
        "Check recent invoices and commitments against budget.",
    )
    p.add_argument("--model", default=os.getenv("INTERLOCK_AGENT_MODEL", DEFAULT_MODEL))
    p.add_argument("--effort", default="high", choices=["low", "medium", "high", "xhigh", "max"])
    p.add_argument("--budget", type=float, default=1.0, help="USD budget for this run")
    p.add_argument(
        "--delegate",
        action="store_true",
        help="run SQL through the cost-analyst sub-agent (token exchange)",
    )
    p.add_argument(
        "--durable",
        action="store_true",
        help="run on a Temporal worker instead of in this process; prints progress",
    )
    return p.parse_args(argv)


async def run_durable(args: argparse.Namespace) -> dict[str, Any]:
    """Start a durable run and follow it until it ends (approvals happen elsewhere)."""
    headers = {"Authorization": f"Bearer {args.api_key}"}
    async with httpx.AsyncClient(base_url=args.control_plane, headers=headers, timeout=30) as cp:
        body = {
            "agent_slug": args.agent,
            "project": args.project,
            "objective": args.objective,
            "budget_usd": args.budget,
            "durable": True,
            "model": args.model,
            "effort": args.effort,
        }
        r = await cp.post("/v1/runs", json=body)
        if r.status_code != 201:
            raise SystemExit(f"could not start run: HTTP {r.status_code} {r.text}")
        run_id = r.json()["run_id"]
        print(f"durable run {run_id} started (workflow {r.json()['workflow_id']})")
        last = ""
        while True:
            run: dict[str, Any] = (await cp.get(f"/v1/runs/{run_id}")).json()
            if run["status"] != last:
                last = run["status"]
                extra = ""
                if last == "waiting_approval":
                    extra = f": approval {', '.join(map(str, run['pending_approvals']))}"
                print(f"  {last}{extra}")
            if last in ("succeeded", "failed", "cancelled"):
                return run
            await asyncio.sleep(1)


async def run_cli(args: argparse.Namespace) -> tuple[AgentResult, dict[str, Any], list[Any]]:
    headers = {"Authorization": f"Bearer {args.api_key}"}
    async with httpx.AsyncClient(base_url=args.control_plane, headers=headers, timeout=30) as cp:
        r = await cp.post(
            "/v1/runs",
            json={
                "agent_slug": args.agent,
                "project": args.project,
                "objective": args.objective,
                "budget_usd": args.budget,
            },
        )
        if r.status_code != 201:
            raise SystemExit(f"could not start run: HTTP {r.status_code} {r.text}")
        run = r.json()
        status = "failed"
        try:
            result = await run_analyst(
                gateway_url=args.gateway,
                run_token=run["token"],
                project=args.project,
                objective=args.objective,
                model=args.model,
                effort=args.effort,
                control_plane_url=args.control_plane,
                delegate_costs=args.delegate,
            )
            status = "succeeded" if result.stop_reason == "end_turn" else "failed"
        finally:
            await cp.post(f"/v1/runs/{run['run_id']}/finish", json={"status": status})
        summary = (await cp.get(f"/v1/runs/{run['run_id']}")).json()
        events = (await cp.get("/v1/audit", params={"run_id": run["run_id"], "limit": 200})).json()
        if result.delegated_run_id:
            events += (
                await cp.get("/v1/audit", params={"run_id": result.delegated_run_id, "limit": 200})
            ).json()
        return result, summary, sorted(events, key=lambda e: e["seq"])


def main(argv: list[str] | None = None) -> None:
    args = _args(argv)
    if args.durable:
        final = asyncio.run(run_durable(args))
        print("\n" + str(final["result"].get("text", "")))
        sys.exit(0 if final["status"] == "succeeded" else 1)
    result, run, events = asyncio.run(run_cli(args))
    print(f"\n=== {args.agent} on {args.project} for {run['on_behalf_of']} ===\n")
    print(result.text)
    print("\n--- tool calls ---")
    for t in result.tool_calls:
        print(f"  {t.outcome:<9} {t.name} {t.detail}")
    print("\n--- run ---")
    print(
        f"  status {run['status']}, {run['model_calls']} model calls served by "
        f"{sorted(set(result.models))}, tokens in/out {run['tokens_in']}/{run['tokens_out']}, "
        f"spent ${run['spent_usd']:.4f} of ${run['budget_usd']:.2f}"
    )
    if result.delegated_run_id:
        print(f"  SQL ran under delegated sub-run {result.delegated_run_id} (cost-analyst)")
    print("\n--- audit (this run) ---")
    for e in events:
        ids = ",".join(e["policy_ids"])
        print(f"  #{e['seq']:<4} {e['decision']:<16} {e['action']:<22} {e['resource']}  {ids}")
    sys.exit(0 if run["status"] == "succeeded" else 1)


if __name__ == "__main__":
    main()
