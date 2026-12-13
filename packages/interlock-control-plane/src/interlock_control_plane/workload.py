"""Apply a workload manifest through the public control-plane API (v1.0).

A workload is everything an outside team brings to Interlock: projects, people, tool
servers and the tools they may expose, Cedar policies and agents. None of it needs a
change to the runtime. ``interlock-admin apply workloads/<name>/workload.yaml`` makes the
platform match the manifest, idempotently, using only the HTTP API an admin could call
by hand, so every change is authenticated, validated and audited like any other.

Manifest (YAML)::

    name: harbour-inventory
    projects: [{code: HARBOUR, name: ...}]
    people:                      # merged into existing people, never removes access
      - {email: ..., roles: [stores_lead], projects: [HARBOUR]}
    tool_servers:
      inventory:
        url: ${INVENTORY_URL:-http://localhost:9300/mcp}
        tools: {reserve_part: {risk: write, context: {...}}}
    policies:                    # file paths are relative to the manifest
      - {name: guard/50-inventory, kind: guard, file: policies/guard.cedar}
    agents:
      - slug: stores-agent
        display_name: ...
        owner: ...
        sponsor: ...
        version: {allowed_tools: [...], allowed_projects: [...], models: [...]}
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

_VAR = re.compile(r"\$\{([A-Z0-9_]+)(?::-([^}]*))?\}")
VERSION_FIELDS = ("model", "allowed_tools", "allowed_projects", "models", "may_delegate_to")


class WorkloadError(Exception):
    pass


@dataclass
class Report:
    name: str
    changes: list[str] = field(default_factory=list)
    unchanged: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [f"workload {self.name}: {len(self.changes)} changed, {len(self.unchanged)} same"]
        out += [f"  changed  {c}" for c in self.changes]
        out += [f"  same     {u}" for u in self.unchanged]
        return out


def expand(value: str, env: dict[str, str] | None = None) -> str:
    """``${VAR}`` and ``${VAR:-default}`` from the environment; nothing else."""
    env = dict(os.environ) if env is None else env

    def sub(m: re.Match[str]) -> str:
        if m.group(1) in env:
            return env[m.group(1)]
        if m.group(2) is not None:
            return m.group(2)
        raise WorkloadError(f"environment variable {m.group(1)} is not set")

    return _VAR.sub(sub, value)


def load(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text())
    if not isinstance(data, dict) or not isinstance(data.get("name"), str):
        raise WorkloadError(f"{path}: a workload manifest needs a name")
    return data


def _check(r: httpx.Response, what: str) -> Any:
    if r.status_code >= 400:
        try:
            detail = r.json().get("detail", r.text)
        except ValueError:
            detail = r.text
        raise WorkloadError(f"{what}: HTTP {r.status_code}: {detail}")
    return r.json() if r.content else None


def apply(
    path: Path,
    http: httpx.Client,
    *,
    approve_manifests: bool = False,
    env: dict[str, str] | None = None,
) -> Report:
    """Make the platform match the manifest. ``http`` carries an admin's credentials."""
    spec = load(path)
    base = path.parent
    report = Report(spec["name"])
    me = _check(http.get("/v1/me"), "who am I")
    if "admin" not in me.get("roles", []):
        raise WorkloadError("applying a workload needs an admin")
    tenant = me["tenant"]

    current_projects = {p["code"]: p for p in _check(http.get("/v1/projects"), "projects")}
    for p in spec.get("projects", []):
        want = {"code": p["code"], "name": p["name"]}
        want["classification"] = p.get("classification", "internal")
        have = current_projects.get(p["code"])
        if have and all(have.get(k) == v for k, v in want.items()):
            report.unchanged.append(f"project {p['code']}")
            continue
        _check(http.post("/v1/projects", json=want), f"project {p['code']}")
        report.changes.append(f"project {p['code']}")

    people = {u["email"]: u for u in _check(http.get("/v1/users"), "people")}
    for person in spec.get("people", []):
        email = person["email"]
        have = people.get(email)
        merged = {
            "email": email,
            "display_name": person.get("display_name") or (have or {}).get("display_name", ""),
            "roles": sorted(set((have or {}).get("roles", [])) | set(person.get("roles", []))),
            "projects": sorted(
                set((have or {}).get("projects", [])) | set(person.get("projects", []))
            ),
            "disciplines": sorted(
                set((have or {}).get("disciplines", [])) | set(person.get("disciplines", []))
            ),
            "active": True if have is None else have.get("active", True),
        }
        if have and all(have.get(k) == v for k, v in merged.items()):
            report.unchanged.append(f"person {email}")
            continue
        _check(http.put("/v1/users", json=merged), f"person {email}")
        report.changes.append(f"person {email}")

    tools = {t["name"]: t for t in _check(http.get("/v1/tools"), "tools")}
    for name, server in (spec.get("tool_servers") or {}).items():
        body = {
            "url": expand(server["url"], env),
            "tools": server["tools"],
            "enabled": server.get("enabled", True),
        }
        same = all(
            f"{name}/{t}" in tools and tools[f"{name}/{t}"]["url"] == body["url"]
            for t in body["tools"]
        )
        out = _check(http.put(f"/v1/tool-servers/{name}", json=body), f"tool server {name}")
        (report.unchanged if same else report.changes).append(f"tool server {name}")
        if approve_manifests:
            for tool in out["tools"]:
                if tool["enabled"] and tool["pin_status"] == "unapproved":
                    _check(
                        http.post(
                            f"/v1/tools/{tool['name']}/approve-manifest",
                            json={"sha256": tool["observed_sha256"]},
                        ),
                        f"approve {tool['name']}",
                    )
                    report.changes.append(f"manifest {tool['name']} approved")

    policies = {
        p["name"]: p for p in _check(http.get("/v1/policies"), "policies") if p.get("active")
    }
    for p in spec.get("policies", []):
        text = (base / p["file"]).read_text() if "file" in p else p["cedar"]
        have = policies.get(p["name"])
        if have and have["cedar"].strip() == text.strip() and have["kind"] == p.get("kind"):
            report.unchanged.append(f"policy {p['name']}")
            continue
        body = {"kind": p.get("kind", "guard"), "cedar": text}
        _check(http.put(f"/v1/policies/{p['name']}", json=body), f"policy {p['name']}")
        report.changes.append(f"policy {p['name']}")

    agents = {a["slug"]: a for a in _check(http.get(f"/v1/tenants/{tenant}/agents"), "agents")}
    for a in spec.get("agents", []):
        slug = a["slug"]
        if slug not in agents:
            body = {k: a[k] for k in ("slug", "display_name", "owner", "sponsor")}
            body |= {"tenant": tenant, "description": a.get("description", "")}
            agents[slug] = _check(http.post("/v1/agents", json=body), f"agent {slug}")
            report.changes.append(f"agent {slug}")
        want = {k: a.get("version", {}).get(k, [] if k != "model" else "") for k in VERSION_FIELDS}
        versions = agents[slug].get("versions") or []
        latest = max(versions, key=lambda v: v["version"]) if versions else None
        if latest and all(_same(latest.get(k), v) for k, v in want.items()):
            report.unchanged.append(f"agent {slug} version {latest['version']}")
            continue
        out = _check(
            http.post(f"/v1/tenants/{tenant}/agents/{slug}/versions", json=want),
            f"agent {slug} version",
        )
        report.changes.append(f"agent {slug} version {out['version']}")
    return report


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, list) and isinstance(b, list):
        return sorted(a) == sorted(b)
    return bool(a == b)
