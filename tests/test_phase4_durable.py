"""Phase 4 on a real Temporal server: the evals grade a live assessment, and the code
tool does arithmetic for a durable run."""

from __future__ import annotations

import sys

import pytest

from tests import test_durable
from tests.test_durable import WorkerProcess, run_state, start_durable, wait_for

pytestmark = pytest.mark.e2e
durable_stack = test_durable.durable_stack
temporal_address = test_durable.temporal_address
DONE = ("succeeded", "failed", "cancelled")


def test_live_assessment_passes_every_eval_check(durable_stack) -> None:
    sys.path.insert(0, str(test_durable.ROOT / "scripts"))
    from run_evals import run

    with WorkerProcess(durable_stack, "evals"):
        out = run(durable_stack["cp"], 1, test_durable.ROOT / "data" / "aurora")
    failed = [c for c in out["runs"][0]["checks"] if not c["passed"]]

    assert out["mean_score"] == 1.0, failed


def test_durable_run_does_arithmetic_in_the_sandbox(durable_stack) -> None:
    objective = "Calculate the share of budget committed on the top five cost codes."
    with WorkerProcess(durable_stack, "calc") as worker:
        run = start_durable(durable_stack, objective)
        final = wait_for(
            lambda: (s := run_state(durable_stack, run["run_id"]))["status"] in DONE and s,
            90,
            "run to finish",
            worker.logs,
        )
    assert final["status"] == "succeeded", final
    text = final["result"]["text"]
    # Top five codes by commitment: 3,120,000 + 1,760,000 + 1,480,000 + 905,000 + 640,000.
    assert "CAD 7,905,000 committed against CAD 16,100,000 budget (49.1%)" in text, text
    assert "[code: run_python]" in text


def test_phase4_demo_script(durable_stack) -> None:
    sys.path.insert(0, str(test_durable.ROOT / "scripts"))
    from demo_phase4 import passed, run_demo

    settings = durable_stack["settings"]
    with WorkerProcess(durable_stack, "demo4"):
        out = run_demo(
            durable_stack["cp"], durable_stack["gateway"], settings.anomaly_run_deny_limit
        )
    assert passed(out), out
