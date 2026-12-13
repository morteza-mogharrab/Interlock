"""Cedar policy evaluation (ADR 0002, ADR 0004, ADR 0014).

Two policy sets are evaluated in order:

1. **guard**: Cedar's normal allow/deny, deny by default.
2. **approval**: evaluated only when the guard set allows. A matching ``permit`` here
   turns the decision into ``require_approval``.

Entities: the ``Agent`` (principal), the ``User`` it acts for (``context.user``), and the
resource (a ``Tool`` or a ``Model``). Every policy needs a unique ``@id("...")``.
"""

from __future__ import annotations

import json
import posixpath
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

import cedarpy

NAMESPACE = "Interlock"
# Seniority for delegation-of-authority routing (ADR 0016), lowest first.
ROLE_ORDER = ("approver", "project_director", "admin")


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
    models: frozenset[str] = frozenset()


@dataclass(frozen=True)
class UserFacts:
    email: str
    roles: frozenset[str] = frozenset()
    projects: frozenset[str] = frozenset()
    disciplines: frozenset[str] = frozenset()
    active: bool = True


@dataclass(frozen=True)
class ToolFacts:
    name: str  # "<server>/<tool>"
    risk: str = "unknown"
    context_map: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)

    @property
    def server(self) -> str:
        return self.name.split("/", 1)[0]


@dataclass(frozen=True)
class ModelFacts:
    name: str
    provider: str = "anthropic"


class PolicyLoadError(Exception):
    pass


@dataclass
class PolicySet:
    text: str
    ids: dict[str, str] = field(default_factory=dict)  # cedarpy "policyN" -> @id
    # @id -> every annotation on that policy, e.g. {"approver_role": "project_director"}
    annotations: dict[str, dict[str, str]] = field(default_factory=dict)

    @classmethod
    def parse(cls, text: str) -> PolicySet:
        if not text.strip():
            return cls(text="")
        try:
            parsed = json.loads(cedarpy.policies_to_json_str(text))
        except Exception as exc:  # cedarpy raises plain ValueError on parse errors
            raise PolicyLoadError(f"Cedar parse error: {exc}") from exc
        ids: dict[str, str] = {}
        annotations: dict[str, dict[str, str]] = {}
        for key, body in parsed.get("staticPolicies", {}).items():
            pid = body.get("annotations", {}).get("id")
            if not pid:
                raise PolicyLoadError(f"Every policy needs an @id annotation ({key} has none)")
            if pid in ids.values():
                raise PolicyLoadError(f"Duplicate policy @id {pid!r}")
            ids[key] = pid
            annotations[pid] = {k: str(v) for k, v in body.get("annotations", {}).items()}
        return cls(text=text, ids=ids, annotations=annotations)

    def name(self, key: str) -> str:
        return self.ids.get(key, key)


def read_policy_dir(root: str | Path) -> tuple[str, dict[str, tuple[str, str]]]:
    """Return (schema, {name: (kind, cedar)}) from a policy directory."""
    base = Path(root)
    schema_path = base / "schema.cedarschema"
    if not schema_path.exists():
        raise PolicyLoadError(f"Missing Cedar schema at {schema_path}")
    policies: dict[str, tuple[str, str]] = {}
    for kind in ("guard", "approval"):
        for path in sorted((base / kind).glob("*.cedar")):
            policies[f"{kind}/{path.stem}"] = (kind, path.read_text())
    return schema_path.read_text(), policies


class PolicyEngine:
    def __init__(self, schema: str, guard_text: str, approval_text: str = "") -> None:
        self.schema = schema
        self.guard = PolicySet.parse(guard_text)
        self.approval = PolicySet.parse(approval_text)
        if not self.guard.text:
            raise PolicyLoadError("No guard policies found; refusing to start with an empty set")
        for label, pset in (("guard", self.guard), ("approval", self.approval)):
            if not pset.text:
                continue
            result = cedarpy.validate_policies(pset.text, self.schema)
            if not result.validation_passed:
                errors = "; ".join(str(e) for e in result.errors)
                raise PolicyLoadError(f"{label} policies fail schema validation: {errors}")
        overlap = set(self.guard.ids.values()) & set(self.approval.ids.values())
        if overlap:
            raise PolicyLoadError(f"Policy ids used in both sets: {sorted(overlap)}")

    @classmethod
    def from_sources(cls, schema: str, policies: dict[str, tuple[str, str]]) -> PolicyEngine:
        guard = "\n".join(text for kind, text in policies.values() if kind == "guard")
        approval = "\n".join(text for kind, text in policies.values() if kind == "approval")
        return cls(schema, guard, approval)

    @classmethod
    def from_dir(cls, root: str | Path) -> PolicyEngine:
        schema, policies = read_policy_dir(root)
        return cls.from_sources(schema, policies)

    def approval_routing(self, policy_ids: tuple[str, ...] | list[str]) -> dict[str, str]:
        """Who may decide an approval, from the matching approval policies' annotations.

        ``@approver_role("x")`` names the role an approver needs (delegation of authority);
        ``@escalate_to("y")`` names who else may decide once the approval is escalated.
        When several policies match, the most senior one wins: the last in ROLE_ORDER.
        """
        roles = [
            self.approval.annotations.get(pid, {}).get("approver_role", "approver")
            for pid in policy_ids
            if pid in self.approval.annotations
        ]
        if not roles:
            return {"approver_role": "approver", "escalate_to": "admin"}
        role = max(roles, key=lambda r: ROLE_ORDER.index(r) if r in ROLE_ORDER else 0)
        escalate = "admin"
        for pid in policy_ids:
            ann = self.approval.annotations.get(pid, {})
            if ann.get("approver_role", "approver") == role and ann.get("escalate_to"):
                escalate = ann["escalate_to"]
        return {"approver_role": role, "escalate_to": escalate}

    # -- helpers ------------------------------------------------------------------

    @staticmethod
    def derive_context(tool: ToolFacts, arguments: dict[str, Any]) -> dict[str, Any]:
        """Turn tool arguments into the typed context attributes policies reason about."""
        out: dict[str, Any] = {}
        for attr, rule in tool.context_map.items():
            value = arguments.get(rule.get("from_arg", ""))
            if value is None:
                continue
            transform = rule.get("transform")
            if transform == "email_domain":
                value = _email_domain(value)
                if value is None:
                    continue
            elif transform == "upper":
                if not isinstance(value, str):
                    continue
                value = value.upper()
            elif transform == "int":
                if isinstance(value, bool):
                    continue
                try:
                    value = int(value)
                except (TypeError, ValueError):
                    continue
            elif transform == "lower":
                if not isinstance(value, str):
                    continue
                value = value.lower()
            elif transform == "path":
                value = _clean_path(value)
                if value is None:
                    continue
            elif transform == "set":
                if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                    continue
                value = sorted({v.strip().lower() for v in value if v.strip()})
            elif not isinstance(value, str | int | bool):
                continue  # only scalars reach policy; anything else fails closed
            out[attr] = value
        return out

    @staticmethod
    def _user_entity(user: UserFacts) -> dict[str, Any]:
        return {
            "uid": {"type": f"{NAMESPACE}::User", "id": user.email},
            "attrs": {
                "email": user.email,
                "roles": sorted(user.roles),
                "projects": sorted(user.projects),
                "disciplines": sorted(user.disciplines),
                "active": user.active,
            },
            "parents": [],
        }

    @staticmethod
    def _agent_entity(agent: AgentFacts) -> dict[str, Any]:
        return {
            "uid": {"type": f"{NAMESPACE}::Agent", "id": agent.slug},
            "attrs": {
                "slug": agent.slug,
                "status": agent.status,
                "version": agent.version,
                "allowed_tools": sorted(agent.allowed_tools),
                "allowed_projects": sorted(agent.allowed_projects),
                "models": sorted(agent.models),
            },
            "parents": [],
        }

    # -- decisions ----------------------------------------------------------------

    def _decide(
        self,
        principal: str,
        action: str,
        resource: str,
        entities: list[dict[str, Any]],
        context: dict[str, Any],
    ) -> Decision:
        request = {
            "principal": principal,
            "action": f'{NAMESPACE}::Action::"{action}"',
            "resource": resource,
            "context": context,
        }
        guard = cedarpy.is_authorized(request, self.guard.text, entities, schema=self.schema)
        guard_ids = tuple(self.guard.name(k) for k in guard.diagnostics.reasons)
        errors = tuple(str(e) for e in guard.diagnostics.errors)
        if not guard.allowed:
            return Decision(Effect.deny, guard_ids, errors)  # errors also deny: fail closed
        if self.approval.text:
            appr = cedarpy.is_authorized(request, self.approval.text, entities, schema=self.schema)
            if appr.allowed:
                ids = tuple(self.approval.name(k) for k in appr.diagnostics.reasons)
                return Decision(Effect.require_approval, guard_ids + ids, errors)
        return Decision(Effect.allow, guard_ids, errors)

    def decide_tool(
        self,
        agent: AgentFacts,
        user: UserFacts,
        action: str,
        tool: ToolFacts,
        context: dict[str, Any],
    ) -> Decision:
        entities = [
            self._agent_entity(agent),
            self._user_entity(user),
            {
                "uid": {"type": f"{NAMESPACE}::Tool", "id": tool.name},
                "attrs": {"name": tool.name, "server": tool.server, "risk": tool.risk},
                "parents": [],
            },
        ]
        ctx = context | {"user": {"__entity": {"type": f"{NAMESPACE}::User", "id": user.email}}}
        return self._decide(
            f'{NAMESPACE}::Agent::"{_esc(agent.slug)}"',
            action,
            f'{NAMESPACE}::Tool::"{_esc(tool.name)}"',
            entities,
            ctx,
        )

    def decide_model(
        self, agent: AgentFacts, user: UserFacts, model: ModelFacts, context: dict[str, Any]
    ) -> Decision:
        entities = [
            self._agent_entity(agent),
            self._user_entity(user),
            {
                "uid": {"type": f"{NAMESPACE}::Model", "id": model.name},
                "attrs": {"name": model.name, "provider": model.provider},
                "parents": [],
            },
        ]
        ctx = context | {"user": {"__entity": {"type": f"{NAMESPACE}::User", "id": user.email}}}
        return self._decide(
            f'{NAMESPACE}::Agent::"{_esc(agent.slug)}"',
            "call_model",
            f'{NAMESPACE}::Model::"{_esc(model.name)}"',
            entities,
            ctx,
        )


def _esc(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


# What a tool's context_map may fill and how (validated when a tool server is registered).
TRANSFORMS = frozenset({"email_domain", "upper", "lower", "int", "path", "set"})
CONTEXT_SLOTS = frozenset(
    {
        "target_project",
        "recipient_domain",
        "amount_usd",
        "amount_cad",
        "amount",
        "currency",
        "item",
        "category",
        "labels",
    }
)


def validate_context_map(context_map: dict[str, Any]) -> list[str]:
    """Problems with a tool's context_map; empty when it is usable."""
    problems = []
    for attr, rule in context_map.items():
        if attr not in CONTEXT_SLOTS:
            problems.append(f"{attr!r} is not a context slot (allowed: {sorted(CONTEXT_SLOTS)})")
            continue
        if not isinstance(rule, dict) or not isinstance(rule.get("from_arg"), str):
            problems.append(f"{attr!r} needs a from_arg naming the tool argument")
            continue
        transform = rule.get("transform")
        if transform is not None and transform not in TRANSFORMS:
            problems.append(f"{attr!r}: unknown transform {transform!r}")
        if attr == "labels" and transform != "set":
            problems.append("'labels' is a set: use transform 'set'")
    return problems


def _clean_path(value: Any) -> str | None:
    """A repository-relative path, normalised; anything escaping the root is dropped."""
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        return None
    norm = posixpath.normpath(value.strip().replace("\\", "/")).lstrip("/")
    if norm in ("", ".") or norm == ".." or norm.startswith("../"):
        return None
    return norm


def _email_domain(value: Any) -> str | None:
    if not isinstance(value, str) or value.count("@") != 1:
        return None
    local, domain = value.rsplit("@", 1)
    domain = domain.strip().lower().rstrip(".")
    if not local or not domain or any(c.isspace() for c in value):
        return None
    return domain
