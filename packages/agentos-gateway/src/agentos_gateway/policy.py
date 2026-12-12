"""Cedar policy evaluation for the gateway.

Two policy sets are evaluated in order (ADR 0004):

1. **guard**: Cedar's normal allow/deny, deny by default.
2. **approval**: evaluated only when the guard set allows. A matching ``permit`` here
   turns the decision into ``require_approval``.

Each policy must carry an ``@id("...")`` annotation, so refusals and audit rows can name
the policy that produced them.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

import cedarpy

NAMESPACE = "AgentOS"


class Effect(StrEnum):
    allow = "allow"
    deny = "deny"
    require_approval = "require_approval"


@dataclass(frozen=True)
class Decision:
    effect: Effect
    policy_ids: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()

    @property
    def allowed(self) -> bool:
        return self.effect is Effect.allow


@dataclass(frozen=True)
class AgentFacts:
    slug: str
    status: str
    version: int
    allowed_tools: frozenset[str]
    allowed_projects: frozenset[str]


@dataclass(frozen=True)
class ToolFacts:
    name: str  # "<server>/<tool>"
    risk: str = "read"

    @property
    def server(self) -> str:
        return self.name.split("/", 1)[0]


class PolicyLoadError(Exception):
    pass


@dataclass
class _PolicySet:
    text: str
    ids: dict[str, str] = field(default_factory=dict)  # cedarpy "policyN" -> @id

    @classmethod
    def from_files(cls, files: list[Path]) -> _PolicySet:
        text = "\n".join(p.read_text() for p in files)
        if not text.strip():
            return cls(text="")
        try:
            parsed = json.loads(cedarpy.policies_to_json_str(text))
        except Exception as exc:  # cedarpy raises plain ValueError on parse errors
            raise PolicyLoadError(f"Cedar parse error: {exc}") from exc
        ids: dict[str, str] = {}
        for key, body in parsed.get("staticPolicies", {}).items():
            pid = body.get("annotations", {}).get("id")
            if not pid:
                raise PolicyLoadError(f"Every policy needs an @id annotation ({key} has none)")
            if pid in ids.values():
                raise PolicyLoadError(f"Duplicate policy @id {pid!r}")
            ids[key] = pid
        return cls(text=text, ids=ids)

    def name(self, key: str) -> str:
        return self.ids.get(key, key)


class PolicyEngine:
    def __init__(self, policy_dir: str | Path) -> None:
        root = Path(policy_dir)
        schema_path = root / "schema.cedarschema"
        if not schema_path.exists():
            raise PolicyLoadError(f"Missing Cedar schema at {schema_path}")
        self.schema = schema_path.read_text()
        self.guard = _PolicySet.from_files(sorted((root / "guard").glob("*.cedar")))
        self.approval = _PolicySet.from_files(sorted((root / "approval").glob("*.cedar")))
        if not self.guard.text:
            raise PolicyLoadError("No guard policies found; refusing to start with an empty set")
        for label, pset in (("guard", self.guard), ("approval", self.approval)):
            if not pset.text:
                continue
            result = cedarpy.validate_policies(pset.text, self.schema)
            if not result.validation_passed:
                errors = "; ".join(str(e) for e in result.errors)
                raise PolicyLoadError(f"{label} policies fail schema validation: {errors}")
        tools_path = root / "tools.json"
        self.tool_meta: dict[str, dict[str, Any]] = (
            json.loads(tools_path.read_text()).get("tools", {}) if tools_path.exists() else {}
        )

    # -- helpers ------------------------------------------------------------------

    def tool_facts(self, name: str) -> ToolFacts:
        meta = self.tool_meta.get(name, {})
        return ToolFacts(name=name, risk=str(meta.get("risk", "unknown")))

    def derive_context(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Turn tool arguments into the typed context attributes policies reason about."""
        out: dict[str, Any] = {}
        for attr, rule in self.tool_meta.get(tool, {}).get("context", {}).items():
            value = arguments.get(rule.get("from_arg", ""))
            if value is None:
                continue
            transform = rule.get("transform")
            if transform == "email_domain":
                value = _email_domain(value)
                if value is None:
                    continue
            elif transform == "int":
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    continue
            out[attr] = value
        return out

    @staticmethod
    def _entities(agent: AgentFacts, tool: ToolFacts) -> list[dict[str, Any]]:
        return [
            {
                "uid": {"type": f"{NAMESPACE}::Agent", "id": agent.slug},
                "attrs": {
                    "slug": agent.slug,
                    "status": agent.status,
                    "version": agent.version,
                    "allowed_tools": sorted(agent.allowed_tools),
                    "allowed_projects": sorted(agent.allowed_projects),
                },
                "parents": [],
            },
            {
                "uid": {"type": f"{NAMESPACE}::Tool", "id": tool.name},
                "attrs": {"name": tool.name, "server": tool.server, "risk": tool.risk},
                "parents": [],
            },
        ]

    # -- decisions ----------------------------------------------------------------

    def decide(
        self, agent: AgentFacts, action: str, tool: ToolFacts, context: dict[str, Any]
    ) -> Decision:
        request = {
            "principal": f'{NAMESPACE}::Agent::"{_esc(agent.slug)}"',
            "action": f'{NAMESPACE}::Action::"{action}"',
            "resource": f'{NAMESPACE}::Tool::"{_esc(tool.name)}"',
            "context": context,
        }
        entities = self._entities(agent, tool)
        guard = cedarpy.is_authorized(request, self.guard.text, entities, schema=self.schema)
        guard_ids = tuple(self.guard.name(k) for k in guard.diagnostics.reasons)
        errors = tuple(str(e) for e in guard.diagnostics.errors)
        if not guard.allowed:
            # Fail closed: evaluation errors also deny.
            return Decision(Effect.deny, guard_ids, errors)
        if self.approval.text:
            appr = cedarpy.is_authorized(request, self.approval.text, entities, schema=self.schema)
            if appr.allowed:
                ids = tuple(self.approval.name(k) for k in appr.diagnostics.reasons)
                return Decision(Effect.require_approval, guard_ids + ids, errors)
        return Decision(Effect.allow, guard_ids, errors)


def _esc(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _email_domain(value: Any) -> str | None:
    if not isinstance(value, str) or value.count("@") != 1:
        return None
    local, domain = value.rsplit("@", 1)
    domain = domain.strip().lower().rstrip(".")
    if not local or not domain or any(c.isspace() for c in value):
        return None
    return domain
