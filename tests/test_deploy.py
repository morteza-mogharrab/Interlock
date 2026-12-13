"""Deployment artefacts (v1.0): one version everywhere, and the Helm chart keeps the
isolation of the Compose stack. The chart checks render it with helm when helm is on PATH
(or in $HELM); CI always has it. Terraform has its own tests (deploy/terraform/aws/tests),
run by CI with `terraform test`."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.conftest import ROOT

VERSION = "1.0.0"
CHART = ROOT / "deploy/helm/interlock"


def test_one_version_everywhere() -> None:
    import interlock_core

    assert interlock_core.__version__ == VERSION
    for pyproject in [ROOT / "pyproject.toml", *ROOT.glob("packages/*/pyproject.toml")]:
        assert tomllib.loads(pyproject.read_text())["project"]["version"] == VERSION, pyproject
    chart = yaml.safe_load((CHART / "Chart.yaml").read_text())
    assert chart["version"] == chart["appVersion"] == VERSION
    tf = (ROOT / "deploy/terraform/aws/variables.tf").read_text()
    assert re.search(r'variable "image_tag" \{[^}]*default\s*=\s*"' + VERSION, tf)
    import json

    assert json.loads((ROOT / "console/package.json").read_text())["version"] == VERSION
    assert f"## [{VERSION}]" in (ROOT / "CHANGELOG.md").read_text()


def _helm() -> str:
    helm = os.environ.get("HELM") or shutil.which("helm")
    if not helm:
        pytest.skip("helm not installed (CI renders the chart)")
    return helm


def _render(values: str) -> list[dict[str, Any]]:
    out = subprocess.run(
        [
            _helm(),
            "template",
            "t",
            str(CHART),
            "--kube-version",
            "1.31.0",
            "-f",
            str(CHART / values),
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [d for d in yaml.safe_load_all(out) if d]


def _pods(docs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    pods = {}
    for d in docs:
        if d["kind"] in ("Deployment", "StatefulSet"):
            pods[d["metadata"]["name"]] = d["spec"]["template"]["spec"]
        elif d["kind"] == "CronJob":
            pods[d["metadata"]["name"]] = d["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    return pods


def _env(spec: dict[str, Any]) -> set[str]:
    return {e["name"] for c in spec["containers"] for e in c.get("env", [])}


@pytest.mark.parametrize("values", ["ci/trial-values.yaml", "ci/production-values.yaml"])
def test_chart_keeps_the_compose_isolation(values: str) -> None:
    pods = _pods(_render(values))
    worker = pods["t-interlock-worker"]
    # agents network: the worker never sees the database, the model key or sign-in keys.
    assert not {"INTERLOCK_DATABASE_URL", "INTERLOCK_DATABASE_PASSWORD"} & _env(worker)
    assert not {"ANTHROPIC_API_KEY", "INTERLOCK_DEV_API_KEYS"} & _env(worker)
    # Only the gateway holds the model provider key (ADR 0012).
    holders = {name for name, spec in pods.items() if "ANTHROPIC_API_KEY" in _env(spec)}
    assert holders == {"t-interlock-gateway"}
    for name, spec in pods.items():
        if "-tool-" in name:
            refs = [e for c in spec["containers"] for e in c.get("env", []) if "valueFrom" in e]
            assert refs == [], f"{name} must hold no secrets"
            assert spec["automountServiceAccountToken"] is False


@pytest.mark.parametrize("values", ["ci/trial-values.yaml", "ci/production-values.yaml"])
def test_chart_pods_are_locked_down(values: str) -> None:
    for name, spec in _pods(_render(values)).items():
        assert spec["securityContext"]["runAsNonRoot"] is True, name
        assert spec.get("automountServiceAccountToken") is False, name
        for c in spec["containers"] + spec.get("initContainers", []):
            sc = c["securityContext"]
            assert sc["allowPrivilegeEscalation"] is False, (name, c["name"])
            assert sc["capabilities"]["drop"] == ["ALL"], (name, c["name"])
            if "postgres" not in name and "temporal" not in name:
                assert sc["readOnlyRootFilesystem"] is True, (name, c["name"])
                assert c["image"].endswith(f":{VERSION}"), (name, c["image"])


def test_chart_network_policies_fence_tools_and_agents() -> None:
    docs = _render("ci/trial-values.yaml")
    policies = {d["metadata"]["name"]: d["spec"] for d in docs if d["kind"] == "NetworkPolicy"}
    deny = policies["t-interlock-default-deny"]
    assert deny["policyTypes"] == ["Ingress", "Egress"] and "ingress" not in deny
    for name in ("t-interlock-tool-server-ingress", "t-interlock-sandbox-server-ingress"):
        rules = policies[name]["ingress"]
        sources = [r["from"][0]["podSelector"]["matchLabels"] for r in rules]
        assert [src["app.kubernetes.io/component"] for src in sources] == ["gateway"], name
    # Every tool server pod is selected by one of them.
    tool_pods = _pods(docs)
    for pod_name in (n for n in tool_pods if "-tool-" in n):
        deployment = next(
            d for d in docs if d["metadata"]["name"] == pod_name and d["kind"] == "Deployment"
        )
        labels = deployment["spec"]["template"]["metadata"]["labels"]
        assert {"interlock/net-tool-server", "interlock/net-sandbox-server"} & set(labels), pod_name
    worker_ports = {
        p["port"] for r in policies["t-interlock-worker-egress"]["egress"] for p in r["ports"]
    }
    assert worker_ports == {8000, 8080, 7233}
    # Tool servers resolve nothing: the DNS policy leaves them out.
    dns = policies["t-interlock-dns"]["podSelector"]["matchExpressions"]
    assert {e["key"] for e in dns} == {"interlock/net-tool-server", "interlock/net-sandbox-server"}


def test_chart_refuses_to_render_without_its_required_settings() -> None:
    result = subprocess.run(
        [_helm(), "template", "t", str(CHART), "--kube-version", "1.31.0"],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0
    assert "temporal.address" in result.stderr or "secrets.existingSecret" in result.stderr


def test_terraform_module_is_complete() -> None:
    """Cheap structural checks that run everywhere; `terraform test` does the real work."""
    tf = ROOT / "deploy/terraform/aws"
    names = {p.name for p in tf.glob("*.tf")}
    assert {"versions.tf", "variables.tf", "network.tf", "data.tf", "ecs.tf", "alb.tf"} <= names
    assert (tf / "tests/plan.tftest.hcl").exists()
    text = "".join(p.read_text() for p in tf.glob("*.tf"))
    assert 'INTERLOCK_SIGNING_BACKEND       = "kms"' in text
    assert 'mode  = "COMPLIANCE"' in text or 'mode = "COMPLIANCE"' in text
    assert Path(ROOT / "scripts/push-images.sh").stat().st_mode & 0o111
