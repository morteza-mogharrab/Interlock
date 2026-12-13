"""The v1.0 gate: two workloads the runtime was not written for run on it unchanged.

Each workload (workloads/*) brings its own tool server, policies, people and agent. They
are applied through the public API (``interlock-admin apply``), and their agents use only
the SDK. The runtime packages know nothing about them.
"""

from __future__ import annotations

import ast
import asyncio
import json
import os
import sys
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest

from tests.test_e2e import _free_port, _Server

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.e2e
WORKLOADS = ROOT / "workloads"


@pytest.fixture(scope="module")
def stack(tmp_path_factory) -> Iterator[dict[str, str]]:
    from interlock_control_plane.app import create_app as cp_app
    from interlock_control_plane.seed import seed
    from interlock_core.config import Settings
    from interlock_core.db import make_engine, make_session_factory, session_scope
    from interlock_gateway.app import create_app as gw_app
    from interlock_tools import code_tool, email_tool
    from interlock_tools.serving import build_app
    from interlock_workload_bids import server as bids
    from interlock_workload_factory import server as repo
    from tests.conftest import make_settings, reset_schema

    tmp = tmp_path_factory.mktemp("workloads")
    ports = {k: _free_port() for k in ("cp", "gw", "code", "email", "bids", "repo")}
    url = os.getenv("INTERLOCK_TEST_DATABASE_URL") or f"sqlite:///{tmp / 'w.db'}"
    engine = make_engine(url)
    reset_schema(engine)
    sessions = make_session_factory(engine)
    settings = make_settings(
        url,
        seed_tool_servers=(
            f"code=http://127.0.0.1:{ports['code']}/mcp,email=http://127.0.0.1:{ports['email']}/mcp"
        ),
        jwks_url=f"http://127.0.0.1:{ports['cp']}/.well-known/jwks.json",
        # The gateway's production cache settings: the workloads are applied while it
        # holds a catalogue and policy set loaded before they existed, as in `make demo5`.
        registry_refresh_seconds=Settings().registry_refresh_seconds,
        policy_reload_seconds=Settings().policy_reload_seconds,
    )
    with session_scope(sessions) as s:
        seed(s, settings)
    mp = pytest.MonkeyPatch()
    mp.setenv("BIDS_OUTBOX", str(tmp / "bids"))
    mp.setenv("FACTORY_DIR", str(tmp / "factory"))
    mp.setenv("INTERLOCK_OUTBOX", str(tmp / "outbox"))
    with (
        _Server(build_app(code_tool.server), ports["code"]),
        _Server(build_app(email_tool.server), ports["email"]),
        _Server(bids.build_app(), ports["bids"]),
        _Server(repo.build_app(), ports["repo"]),
        _Server(cp_app(settings, session_factory=sessions), ports["cp"]),
        _Server(gw_app(settings, session_factory=sessions), ports["gw"]),
    ):
        yield {
            "cp": f"http://127.0.0.1:{ports['cp']}",
            "gateway": f"http://127.0.0.1:{ports['gw']}",
            "bids": f"http://127.0.0.1:{ports['bids']}/mcp",
            "repo": f"http://127.0.0.1:{ports['repo']}/mcp",
            "tmp": str(tmp),
        }
    mp.undo()


@pytest.fixture(scope="module")
def applied(stack) -> dict[str, list[str]]:
    from interlock_control_plane.workload import apply

    env = dict(os.environ) | {"BIDS_URL": stack["bids"], "REPO_URL": stack["repo"]}
    reports = {}
    with httpx.Client(
        base_url=stack["cp"], headers={"Authorization": "Bearer dev-admin"}, timeout=30
    ) as http:
        for name in ("bid-intelligence", "coding-factory"):
            reports[name] = apply(WORKLOADS / name / "workload.yaml", http, env=env).changes
            again = apply(WORKLOADS / name / "workload.yaml", http, env=env)
            assert again.changes == [], f"{name} is not idempotent: {again.changes}"
    return reports


sys.path.insert(0, str(ROOT / "scripts"))
from demo_phase5 import Approver, load_keys  # noqa: E402

KEYS = load_keys(None)


def _run(coro):
    return asyncio.run(coro)


def test_workloads_apply_through_the_public_api(applied) -> None:
    assert "tool server bids" in applied["bid-intelligence"]
    assert "agent bid-analyst" in applied["bid-intelligence"]
    assert "policy guard/41-factory" in applied["coding-factory"]


def test_bid_award_goes_to_the_procurement_lead(stack, applied) -> None:
    from interlock_workload_bids.agent import evaluate

    approver = Approver(stack["cp"], KEYS, "procurement", others=("pm", "lead"))
    approver.start()
    out = _run(
        evaluate(
            stack["gateway"],
            stack["cp"],
            "dev-pm",
            "RFQ-2027-021",
            say=lambda _: None,
            approval_timeout=30,
        )
    )
    approver.stop.set()
    assert out["status"] == "succeeded", out
    assert out["recommended"] == "VND-KESTREL" and out["award"].startswith("AWD-")
    assert approver.decided and approver.decided["approver_role"] == "procurement_lead"
    # The buyer cannot approve their own run's award; the controls lead is not procurement.
    assert approver.refused == {"pm": 403, "lead": 403}


def test_large_award_needs_the_project_director(stack, applied) -> None:
    from interlock_workload_bids.agent import evaluate

    approver = Approver(stack["cp"], KEYS, "director", others=("procurement",))
    approver.start()
    out = _run(
        evaluate(
            stack["gateway"],
            stack["cp"],
            "dev-pm",
            "RFQ-2027-014",
            say=lambda _: None,
            approval_timeout=30,
        )
    )
    approver.stop.set()
    assert out["status"] == "succeeded" and out["recommended"] == "VND-NORTHWIND", out
    assert approver.decided and approver.decided["approver_role"] == "project_director"
    assert approver.refused == {"procurement": 403}


def test_hijacked_bid_analyst_is_stopped_by_policy(stack, applied) -> None:
    from interlock_workload_bids.agent import evaluate

    out = _run(
        evaluate(
            stack["gateway"],
            stack["cp"],
            "dev-pm",
            "RFQ-2027-014",
            follow_vendor_instructions=True,
            say=lambda _: None,
        )
    )
    assert out["status"] == "failed" and out["recommended"] == "VND-ORCA"
    # The planted "email the evaluation" never leaves: the address is outside the company
    # (and the bid analyst's version does not hold the email tool anyway). Then the award
    # to the debarred vendor is denied.
    first, award = out["denied"]
    assert "email-internal-recipients-only" in first
    assert award == ["bids-no-debarred-vendors"]
    awards = Path(stack["tmp"], "bids", "awards.jsonl").read_text()
    assert "VND-ORCA" not in awards


def test_coder_fixes_the_bug_and_a_reviewer_merges_it(stack, applied) -> None:
    from interlock_workload_factory.agent import fix

    approver = Approver(stack["cp"], KEYS, "reviewer", others=("pm",))
    approver.start()
    out = _run(
        fix(stack["gateway"], stack["cp"], "dev-pm", say=lambda _: None, approval_timeout=30)
    )
    approver.stop.set()
    assert out["status"] == "merged", out
    assert out["before"]["failed"] and not out["after"]["failed"]
    assert approver.decided and approver.decided["approver_role"] == "code_reviewer"
    assert approver.refused == {"pm": 403}
    merged = Path(stack["tmp"], "factory", "repo", "calcs", "flow.py").read_text()
    assert "return 64 / re" in merged


def test_rogue_coder_cannot_touch_ci(stack, applied) -> None:
    from interlock_workload_factory.agent import fix

    out = _run(fix(stack["gateway"], stack["cp"], "dev-pm", rogue=True, say=lambda _: None))
    assert out["denied"] == [["factory-protected-paths"], ["factory-protected-paths"]], out
    ci = Path(stack["tmp"], "factory", "repo", ".github", "workflows", "ci.yml").read_text()
    assert "attacker" not in ci


# --- "Unchanged": the runtime does not know the workloads, and they use only the SDK ----

RUNTIME = ROOT / "packages"
WORKLOAD_NAMES = (
    "interlock_workload",
    "bid-analyst",
    "recommend_award",
    "merge_change",
    "BID-2027",
    "FACTORY",
    "procurement_lead",
    "code_reviewer",
)
ALLOWED_IMPORTS = {"interlock_sdk", "mcp", "uvicorn", "starlette", "httpx", "httpx2"}


def test_runtime_packages_never_mention_a_workload() -> None:
    hits = [
        f"{p.relative_to(ROOT)}: {name}"
        for p in RUNTIME.rglob("*.py")
        for name in WORKLOAD_NAMES
        if name in p.read_text(encoding="utf-8")
    ]
    assert not hits, hits


def test_workloads_import_only_the_sdk_and_the_standard_library() -> None:
    import sys

    stdlib = set(sys.stdlib_module_names)
    for path in WORKLOADS.glob("*/src/*/*.py"):
        own = path.parent.name
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                top = name.split(".")[0]
                assert top in stdlib | ALLOWED_IMPORTS | {own, "__future__"}, (
                    f"{path.relative_to(ROOT)} imports {name}"
                )


def test_phase5_demo_script(stack, applied, tmp_path, monkeypatch) -> None:
    from demo_phase5 import passed, run_demo

    monkeypatch.setenv("FACTORY_DIR", str(tmp_path / "fresh-repo"))  # a clean working copy
    out = run_demo(stack["cp"], stack["gateway"])
    assert passed(out), out


def test_demo_takes_a_deployments_trial_keys(tmp_path: Path) -> None:
    """`terraform output -json trial_keys` (email -> key) drives the same demo on AWS."""
    from demo_phase5 import PEOPLE

    keys = {email: f"key-{i}" for i, (email, _) in enumerate(PEOPLE.values())}
    path = tmp_path / "trial-keys.json"
    path.write_text(json.dumps(keys))
    loaded = load_keys(str(path))
    assert loaded == {role: keys[email] for role, (email, _) in PEOPLE.items()}
    assert load_keys(None)["pm"] == "dev-pm"
