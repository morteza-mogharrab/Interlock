from __future__ import annotations

from pathlib import Path

import pytest

from agentos_gateway.policy import AgentFacts, Effect, PolicyEngine, PolicyLoadError

ROOT = Path(__file__).resolve().parent.parent
CTX = {"project": "AURORA", "on_behalf_of": "pm.aurora@aurora-energy.example", "run_id": "r1"}


@pytest.fixture(scope="module")
def engine() -> PolicyEngine:
    return PolicyEngine(ROOT / "policies")


def agent(tools: set[str], projects: set[str] = frozenset({"AURORA"}), status: str = "active"):
    return AgentFacts("document-agent", status, 1, frozenset(tools), frozenset(projects))


def test_unlisted_tool_is_denied(engine: PolicyEngine) -> None:
    d = engine.decide(
        agent({"documents/read_document"}),
        "invoke_tool",
        engine.tool_facts("documents/search_documents"),
        CTX,
    )
    assert d.effect is Effect.deny
    assert d.policy_ids == ()  # nothing permitted it: Cedar's default deny


def test_listed_tool_is_allowed_and_names_policy(engine: PolicyEngine) -> None:
    d = engine.decide(
        agent({"documents/read_document"}),
        "invoke_tool",
        engine.tool_facts("documents/read_document"),
        CTX,
    )
    assert d.effect is Effect.allow
    assert d.policy_ids == ("agent-may-use-registered-tools",)


def test_project_boundary(engine: PolicyEngine) -> None:
    d = engine.decide(
        agent({"documents/read_document"}),
        "invoke_tool",
        engine.tool_facts("documents/read_document"),
        CTX | {"project": "BOREALIS"},
    )
    assert d.effect is Effect.deny
    assert "project-boundary" in d.policy_ids


def test_argument_cannot_escape_run_project(engine: PolicyEngine) -> None:
    ctx = CTX | engine.derive_context("documents/read_document", {"project": "BOREALIS"})
    d = engine.decide(
        agent({"documents/read_document"}),
        "invoke_tool",
        engine.tool_facts("documents/read_document"),
        ctx,
    )
    assert d.effect is Effect.deny
    assert d.policy_ids == ("tool-arguments-stay-in-run-project",)


def test_kill_switch(engine: PolicyEngine) -> None:
    d = engine.decide(
        agent({"documents/read_document"}, status="suspended"),
        "invoke_tool",
        engine.tool_facts("documents/read_document"),
        CTX,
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
    ctx = CTX | engine.derive_context("email/send_email", {"to": to})
    d = engine.decide(
        agent({"email/send_email"}), "invoke_tool", engine.tool_facts("email/send_email"), ctx
    )
    assert d.effect is expected


def test_send_email_list_recipient_fails_closed(engine: PolicyEngine) -> None:
    ctx = CTX | engine.derive_context("email/send_email", {"to": ["x@aurora-energy.example"]})
    d = engine.decide(
        agent({"email/send_email"}), "invoke_tool", engine.tool_facts("email/send_email"), ctx
    )
    assert d.effect is Effect.deny


def test_listing_hides_unregistered_tools(engine: PolicyEngine) -> None:
    a = agent({"email/draft_email"})
    assert engine.decide(a, "list_tool", engine.tool_facts("email/draft_email"), CTX).allowed
    assert not engine.decide(a, "list_tool", engine.tool_facts("email/send_email"), CTX).allowed


def _write_policies(root: Path, guard: str) -> Path:
    (root / "guard").mkdir(parents=True)
    (root / "approval").mkdir()
    (root / "schema.cedarschema").write_text((ROOT / "policies/schema.cedarschema").read_text())
    (root / "guard" / "a.cedar").write_text(guard)
    return root


def test_policy_without_id_is_rejected(tmp_path: Path) -> None:
    root = _write_policies(tmp_path, "permit(principal, action, resource);")
    with pytest.raises(PolicyLoadError, match="@id"):
        PolicyEngine(root)


def test_policy_failing_schema_is_rejected(tmp_path: Path) -> None:
    root = _write_policies(
        tmp_path,
        '@id("bad")\npermit(principal is AgentOS::Agent, action, resource)'
        " when { principal.no_such_attr == 1 };",
    )
    with pytest.raises(PolicyLoadError, match="schema validation"):
        PolicyEngine(root)


def test_empty_guard_set_refuses_to_start(tmp_path: Path) -> None:
    root = _write_policies(tmp_path, "")
    with pytest.raises(PolicyLoadError, match="empty"):
        PolicyEngine(root)
