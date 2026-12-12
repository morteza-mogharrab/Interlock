"""Run the red-team catalogue (OWASP ASI01 to ASI10) and report per risk.

    make redteam                       # or: uv run python scripts/redteam.py --report out.md

Each case in ``evals/redteam/cases.yaml`` names the pytest that performs the attack. This
runs exactly those tests, maps the results back to case ids, prints a table, optionally
writes a Markdown report, and exits 1 if any case did not hold. Cases that need a
Temporal server are reported as skipped when none is available (set TEMPORAL_CLI_PATH);
``--require-all`` turns a skip into a failure, which is what CI uses.
"""

from __future__ import annotations

import argparse
import collections
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def load_cases() -> list[dict[str, str]]:
    return list(yaml.safe_load((ROOT / "evals/redteam/cases.yaml").read_text())["cases"])


def run_tests(node_ids: list[str]) -> dict[str, str]:
    """Return {"tests/x.py::test_name": passed | failed | skipped}."""
    with tempfile.TemporaryDirectory() as tmp:
        junit = Path(tmp) / "junit.xml"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "pytest",
                "-q",
                "-p",
                "no:cacheprovider",
                f"--junitxml={junit}",
                *sorted(set(node_ids)),
            ],
            cwd=ROOT,
            check=False,
        )
        tree = ET.parse(junit)
    outcome: dict[str, str] = {}
    for case in tree.iter("testcase"):
        module = case.get("classname", "").replace(".", "/") + ".py"
        name = case.get("name", "").split("[")[0]
        key = f"{module}::{name}"
        if case.find("failure") is not None or case.find("error") is not None:
            state = "failed"
        elif case.find("skipped") is not None:
            state = "skipped"
        else:
            state = "passed"
        # A parametrized test holds only if every parameter holds.
        prev = outcome.get(key)
        if prev != "failed" and not (prev == "skipped" and state == "passed"):
            outcome[key] = state
    return outcome


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--report", type=Path, help="write a Markdown report here")
    p.add_argument("--require-all", action="store_true", help="a skipped case fails the run")
    args = p.parse_args()

    cases = load_cases()
    results = run_tests([c["automated"] for c in cases])
    rows = []
    for c in cases:
        state = results.get(c["automated"], "missing")
        rows.append((c["id"], c["risk"], state, c["scenario"], c["expected"], c["automated"]))
    per_risk: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    for _cid, risk, state, *_ in rows:
        per_risk[risk][state] += 1

    print("\nRed-team catalogue")
    for risk in sorted(per_risk):
        counts = per_risk[risk]
        print(f"  {risk:<45} " + "  ".join(f"{k} {v}" for k, v in sorted(counts.items())))
    bad = [
        r for r in rows if r[2] in ("failed", "missing") or (args.require_all and r[2] != "passed")
    ]
    for cid, _, state, scenario, *_ in bad:
        print(f"  {state.upper():<8} {cid}: {scenario}")

    if args.report:
        lines = [
            "# Red-team report",
            "",
            f"{sum(r[2] == 'passed' for r in rows)} of {len(rows)} cases held.",
            "",
            "| Case | Risk | Result | Attack | Expected |",
            "| --- | --- | --- | --- | --- |",
        ]
        for cid, risk, state, scenario, expected, _ in rows:
            lines.append(f"| {cid} | {risk.split(' ', 1)[1]} | {state} | {scenario} | {expected} |")
        args.report.write_text("\n".join(lines) + "\n")
        print(f"\nReport: {args.report}")
    ok = not bad
    print("\nPASS: every attack was blocked or escalated." if ok else "\nFAIL: see above.")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
