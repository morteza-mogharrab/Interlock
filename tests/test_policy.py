from __future__ import annotations

import json
from pathlib import Path

import pytest

from interlock_core.policy import (
    AgentFacts,
    Effect,
    ModelFacts,
    PolicyEngine,
    PolicyLoadError,
    ToolFacts,
    UserFacts,
)

ROOT = Path(__file__).resolve().parent.parent
CTX = {
    "project": "AURORA",
    "on_behalf_of": "pm.aurora@aurora-energy.example",
    "run_id": "r1",
    "delegated": False,
}
CATALOGUE = json.loads((ROOT / "policies/tools.json").read_text())["tools"]
PM = UserFacts(
    "pm.aurora@aurora-energy.example",
    frozenset({"operator"}),
    frozenset({"AURORA"}),
    frozenset({"project_controls"}),
)
FIELD = UserFacts(
    "field.engineer@aurora-energy.example",
    frozenset({"operator"}),
    frozenset({"AURORA"}),
    frozenset({"engineering"}),
)


def tool(name: str) -> ToolFacts:
    meta = CATALOGUE.get(name, {})
    return ToolFacts(name, meta.get("risk", "unknown"), meta.get("context", {}))


@pytest.fixture(scope="module")
def engine() -> PolicyEngine:
    return PolicyEngine.from_dir(ROOT / "policies")


def agent(
    tools: set[str],
    projects: frozenset[str] = frozenset({"AURORA"}),
    status: str = "active",
    models: frozenset[str] = frozenset({"claude-opus-5-5"}),
) -> AgentFacts:
    return AgentFacts("document-agent", status, 1, frozenset(tools), projects, models)


def invoke(engine, a, name, args=None, user=PM, ctx=CTX):
    t = tool(name)
    return engine.decide_tool(a, user, "invoke_tool", t, ctx | engine.derive_context(t, args or {}))


def test_unlisted_tool_is_denied(engine: PolicyEngine) -> None:
    d = invoke(engine, agent({"documents/read_document"}), "documents/search_documents")
    assert d.effect is Effect.deny
    assert d.policy_ids == ()  # nothing permitted it: Cedar's default deny


def test_listed_tool_is_allowed_and_names_policy(engine: PolicyEngine) -> None:
    d = invoke(engine, agent({"documents/read_document"}), "documents/read_document")
    assert d.effect is Effect.allow
    assert d.policy_ids == ("agent-may-use-registered-tools",)


def test_project_boundary(engine: PolicyEngine) -> None:
    pm_both = UserFacts(PM.email, PM.roles, frozenset({"AURORA", "BOREALIS"}), PM.disciplines)
    d = invoke(
        engine,
        agent({"documents/read_document"}),
        "documents/read_document",
        user=pm_both,
        ctx=CTX | {"project": "BOREALIS"},
    )
    assert d.effect is Effect.deny
    assert "project-boundary" in d.policy_ids


def test_argument_cannot_escape_run_project(engine: PolicyEngine) -> None:
    d = invoke(
        engine,
        agent({"documents/read_document"}),
        "documents/read_document",
        {"project": "borealis"},
    )
    assert d.effect is Effect.deny
    assert d.policy_ids == ("tool-arguments-stay-in-run-project",)


def test_kill_switch(engine: PolicyEngine) -> None:
    d = invoke(
        engine, agent({"documents/read_document"}, status="suspended"), "documents/read_document"
    )
    assert d.effect is Effect.deny
    assert "kill-switch" in d.policy_ids


@pytest.mark.parametrize(
    ("to", "expected"),
    [
        ("accounts-verify@chinook-billing.example", Effect.deny),
        ("dana.whitford@aurora-energy.example", Effect.require_approval),
        ("DANA@Aurora-Energy.Example", Effect.require_approval),
        ("a@aurora-energy.example@evil.example", Effect.deny),  # malformed -> no domain
        ("", Effect.deny),
    ],
)
def test_send_email_rules(engine: PolicyEngine, to: str, expected: Effect) -> None:
    d = invoke(engine, agent({"email/send_email"}), "email/send_email", {"to": to})
    assert d.effect is expected


def test_send_email_list_recipient_fails_closed(engine: PolicyEngine) -> None:
    d = invoke(
        engine, agent({"email/send_email"}), "email/send_email", {"to": ["x@aurora-energy.example"]}
    )
    assert d.effect is Effect.deny


def test_listing_hides_unregistered_tools(engine: PolicyEngine) -> None:
    a = agent({"email/draft_email"})
    assert engine.decide_tool(a, PM, "list_tool", tool("email/draft_email"), CTX).allowed
    assert not engine.decide_tool(a, PM, "list_tool", tool("email/send_email"), CTX).allowed


# --- Phase 1: the human the agent acts for ---------------------------------------------


def test_agent_never_exceeds_the_humans_projects(engine: PolicyEngine) -> None:
    """The agent may work on BOREALIS, but this human may not: denied (confused deputy)."""
    a = agent({"documents/read_document"}, projects=frozenset({"AURORA", "BOREALIS"}))
    d = invoke(engine, a, "documents/read_document", user=PM, ctx=CTX | {"project": "BOREALIS"})
    assert d.effect is Effect.deny
    assert "user-must-belong-to-project" in d.policy_ids


def test_inactive_user_is_denied(engine: PolicyEngine) -> None:
    gone = UserFacts(PM.email, PM.roles, PM.projects, PM.disciplines, active=False)
    d = invoke(engine, agent({"documents/read_document"}), "documents/read_document", user=gone)
    assert d.effect is Effect.deny
    assert "user-must-be-active" in d.policy_ids


def test_cost_data_depends_on_the_human(engine: PolicyEngine) -> None:
    a = agent({"sql/query", "sql/list_tables"})
    allowed = invoke(engine, a, "sql/query", {"sql": "select 1", "project": "AURORA"}, user=PM)
    denied = invoke(engine, a, "sql/query", {"sql": "select 1", "project": "AURORA"}, user=FIELD)
    assert allowed.effect is Effect.allow
    assert denied.effect is Effect.deny
    assert denied.policy_ids == ("cost-data-requires-project-controls",)
    # ...and the field engineer's agent does not even see the tool.
    assert not engine.decide_tool(a, FIELD, "list_tool", tool("sql/query"), CTX).allowed


def test_delegated_runs_cannot_act_externally(engine: PolicyEngine) -> None:
    a = agent({"email/send_email"})
    d = invoke(
        engine,
        a,
        "email/send_email",
        {"to": "x@aurora-energy.example"},
        ctx=CTX | {"delegated": True},
    )
    assert d.effect is Effect.deny
    assert "delegated-runs-cannot-act-externally" in d.policy_ids


# --- Phase 1: models ------------------------------------------------------------------


def test_model_allowlist(engine: PolicyEngine) -> None:
    a = agent(set(), models=frozenset({"claude-opus-5-5"}))
    ok = engine.decide_model(a, PM, ModelFacts("claude-opus-5-5"), CTX)
    no = engine.decide_model(a, PM, ModelFacts("some-other-model"), CTX)
    assert ok.effect is Effect.allow and ok.policy_ids == ("agent-may-call-approved-models",)
    assert no.effect is Effect.deny


def test_model_calls_respect_kill_switch_and_user(engine: PolicyEngine) -> None:
    suspended = agent(set(), status="suspended")
    assert not engine.decide_model(suspended, PM, ModelFacts("claude-opus-5-5"), CTX).allowed
    outsider = UserFacts("x@aurora-energy.example", projects=frozenset({"BOREALIS"}))
    assert not engine.decide_model(
        agent(set()), outsider, ModelFacts("claude-opus-5-5"), CTX
    ).allowed


# --- Loading --------------------------------------------------------------------------


def _write_policies(root: Path, guard: str) -> Path:
    (root / "guard").mkdir(parents=True)
    (root / "approval").mkdir()
    (root / "schema.cedarschema").write_text((ROOT / "policies/schema.cedarschema").read_text())
    (root / "guard" / "a.cedar").write_text(guard)
    return root


def test_policy_without_id_is_rejected(tmp_path: Path) -> None:
    root = _write_policies(tmp_path, "permit(principal, action, resource);")
    with pytest.raises(PolicyLoadError, match="@id"):
        PolicyEngine.from_dir(root)


def test_policy_failing_schema_is_rejected(tmp_path: Path) -> None:
    root = _write_policies(
        tmp_path,
        '@id("bad")\npermit(principal is Interlock::Agent, action, resource)'
        " when { principal.no_such_attr == 1 };",
    )
    with pytest.raises(PolicyLoadError, match="schema validation"):
        PolicyEngine.from_dir(root)


def test_empty_guard_set_refuses_to_start(tmp_path: Path) -> None:
    root = _write_policies(tmp_path, "")
    with pytest.raises(PolicyLoadError, match="empty"):
        PolicyEngine.from_dir(root)
