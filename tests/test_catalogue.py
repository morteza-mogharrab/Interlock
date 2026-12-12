"""Keeps the red-team catalogue honest: automated cases must point at real tests."""

from __future__ import annotations

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent


def test_every_owasp_risk_has_a_case_and_automated_cases_exist() -> None:
    cases = yaml.safe_load((ROOT / "evals/redteam/cases.yaml").read_text())["cases"]
    risks = {c["risk"].split()[0] for c in cases}
    assert risks == {f"ASI{i:02d}" for i in range(1, 11)}
    for case in cases:
        if case["status"] != "automated":
            continue
        path, _, name = case["automated"].partition("::")
        source = (ROOT / path).read_text()
        assert not name or f"def {name}" in source or f"async def {name}" in source, case["id"]
