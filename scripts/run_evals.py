"""Grade Interlock's status assessment against the project data (ADR 0021).

Starts ``--runs`` status assessments for the Aurora PM through the control plane, waits
for each, grades the text with ``interlock_agents.evals`` and prints a table. Exits 1 if
the mean score is below ``--threshold``.

    make evals                                   # stack up, mock model: expects 1.0
    uv run python scripts/run_evals.py --runs 3 --threshold 0.9   # with Claude behind it
    uv run python scripts/run_evals.py --text-file report.md      # grade a saved text
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from interlock_agents.evals import Report, grade, load_truth

ROOT = Path(__file__).resolve().parent.parent
CP = os.getenv("INTERLOCK_CONTROL_PLANE_URL", "http://localhost:8000")
PM = {"Authorization": "Bearer dev-pm"}
OBJECTIVE = "Assess the status of Project Aurora for the monthly leadership review."


def assess(cp: str, timeout: float = 240) -> str:
    with httpx.Client(base_url=cp, timeout=30) as http:
        body = {
            "agent_slug": "status-coordinator",
            "project": "AURORA",
            "objective": OBJECTIVE,
            "durable": True,
        }
        r = http.post("/v1/runs", json=body, headers=PM)
        r.raise_for_status()
        run_id = r.json()["run_id"]
        deadline = time.time() + timeout
        while time.time() < deadline:
            run = http.get(f"/v1/runs/{run_id}", headers=PM).json()
            if run["status"] in ("succeeded", "failed", "cancelled"):
                if run["status"] != "succeeded":
                    raise SystemExit(f"assessment run {run_id} {run['status']}")
                return str(run["result"].get("text", ""))
            time.sleep(0.5)
    raise SystemExit(f"assessment run {run_id} did not finish in {timeout:.0f}s")


def show(report: Report, label: str) -> None:
    print(f"\n{label}: score {report.score:.2f}")
    for c in report.checks:
        print(f"  {'PASS' if c.passed else 'FAIL'}  {c.name:<20} {c.detail}")


def run(cp: str, runs: int, data_dir: Path, texts: list[str] | None = None) -> dict[str, Any]:
    truth = load_truth(data_dir)
    texts = texts if texts is not None else [assess(cp) for _ in range(runs)]
    reports = [grade(t, truth) for t in texts]
    for i, rep in enumerate(reports, 1):
        show(rep, f"assessment {i}")
    mean = sum(r.score for r in reports) / len(reports)
    return {
        "mean_score": round(mean, 3),
        "runs": [r.as_dict() | {"text": t} for r, t in zip(reports, texts, strict=True)],
    }


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--control-plane", default=CP)
    p.add_argument("--runs", type=int, default=1)
    p.add_argument("--threshold", type=float, default=1.0)
    p.add_argument("--data-dir", type=Path, default=ROOT / "data" / "aurora")
    p.add_argument("--text-file", type=Path, help="grade this text instead of starting runs")
    p.add_argument("--out", type=Path, help="write the JSON report here")
    args = p.parse_args()
    texts = [args.text_file.read_text(encoding="utf-8")] if args.text_file else None
    out = run(args.control_plane, args.runs, args.data_dir, texts)
    if args.out:
        args.out.write_text(json.dumps(out, indent=2))
    ok = out["mean_score"] >= args.threshold
    print(
        f"\n{'PASS' if ok else 'FAIL'}: mean score {out['mean_score']:.2f} "
        f"(threshold {args.threshold})"
    )
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
