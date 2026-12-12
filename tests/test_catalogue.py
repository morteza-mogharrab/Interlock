"""Keeps the red-team catalogue honest (Phase 4 gate): every OWASP ASI risk has at least
five automated cases, every case points at a real test, and ids are unique."""

from __future__ import annotations

import ast
import collections
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
MIN_PER_RISK = 5


def _tests_in(path: Path) -> set[str]:
    tree = ast.parse(path.read_text())
    return {
        n.name
        for n in tree.body
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef) and n.name.startswith("test_")
    }


def test_every_risk_has_enough_automated_cases_pointing_at_real_tests() -> None:
    cases = yaml.safe_load((ROOT / "evals/redteam/cases.yaml").read_text())["cases"]
    ids = [c["id"] for c in cases]
    assert len(ids) == len(set(ids)), [i for i, n in collections.Counter(ids).items() if n > 1]
    per_risk = collections.Counter(
        c["risk"].split()[0] for c in cases if c["status"] == "automated"
    )
    assert set(per_risk) == {f"ASI{i:02d}" for i in range(1, 11)}
    assert all(n >= MIN_PER_RISK for n in per_risk.values()), per_risk
    assert all(c["status"] == "automated" for c in cases), (
        "the Phase 4 gate allows no planned cases"
    )
    for case in cases:
        assert case["id"].startswith(case["risk"].split()[0]), case["id"]
        path, _, name = case["automated"].partition("::")
        assert name, f"{case['id']} must name one test function"
        assert name in _tests_in(ROOT / path), f"{case['id']}: {case['automated']} not found"
