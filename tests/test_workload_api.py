"""The v1.0 workload contract: projects and tool-server registration over the API,
generic Cedar context slots, and ``interlock-admin apply``."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from interlock_control_plane.app import create_app as create_cp
from interlock_control_plane.workload import WorkloadError, apply, expand
from interlock_core.db import session_scope
from interlock_core.models import AuditEvent, Tool, ToolServer
from interlock_core.policy import PolicyEngine, ToolFacts, validate_context_map

ADMIN = {"Authorization": "Bearer dev-admin"}
PM = {"Authorization": "Bearer dev-pm"}
SPEC = {
    "url": "http://inventory.test/mcp",
    "tools": {
        "reserve_part": {
            "risk": "write",
            "context": {
                "target_project": {"from_arg": "project", "transform": "upper"},
                "item": {"from_arg": "part", "transform": "upper"},
                "amount": {"from_arg": "qty", "transform": "int"},
            },
        },
        "stock": {"risk": "read"},
    },
}


@pytest.fixture
def cp(settings, sessions):
    with TestClient(create_cp(settings, session_factory=sessions)) as c:
        yield c


def test_projects_are_created_by_admins_only(cp) -> None:
    body = {"code": "HARBOUR", "name": "Harbour stores (synthetic)"}
    assert cp.post("/v1/projects", json=body, headers=PM).status_code == 403
    r = cp.post("/v1/projects", json=body, headers=ADMIN)
    assert r.status_code == 200 and r.json()["code"] == "HARBOUR"
    codes = [p["code"] for p in cp.get("/v1/projects", headers=ADMIN).json()]
    assert "HARBOUR" in codes and "AURORA" in codes
    # People see only their own projects.
    assert "HARBOUR" not in [p["code"] for p in cp.get("/v1/projects", headers=PM).json()]
    bad = cp.post("/v1/projects", json={"code": "lower case", "name": "x"}, headers=ADMIN)
    assert bad.status_code == 422


def test_tool_servers_register_and_are_audited(cp, sessions) -> None:
    assert cp.put("/v1/tool-servers/inventory", json=SPEC, headers=PM).status_code == 403
    r = cp.put("/v1/tool-servers/inventory", json=SPEC, headers=ADMIN)
    assert r.status_code == 200, r.text
    assert {t["name"] for t in r.json()["tools"]} == {"inventory/reserve_part", "inventory/stock"}
    with session_scope(sessions) as s:
        ev = s.execute(
            select(AuditEvent).where(AuditEvent.action == "tool-server/register")
        ).scalar_one()
        assert ev.agent == "admin@aurora-energy.example" or ev.on_behalf_of
        assert ev.detail["tools"] == ["reserve_part", "stock"]


def test_moving_a_server_clears_its_approved_manifests(cp, sessions) -> None:
    cp.put("/v1/tool-servers/inventory", json=SPEC, headers=ADMIN)
    with session_scope(sessions) as s:
        for t in s.execute(select(Tool).join(ToolServer).where(ToolServer.name == "inventory")):
            t[0].approved_sha256 = t[0].observed_sha256 = "a" * 64
    same = cp.put("/v1/tool-servers/inventory", json=SPEC, headers=ADMIN).json()
    assert not same["manifests_reset"]
    moved = cp.put(
        "/v1/tool-servers/inventory",
        json=SPEC | {"url": "http://elsewhere.test/mcp"},
        headers=ADMIN,
    ).json()
    assert moved["manifests_reset"]
    assert all(t["approved_sha256"] is None for t in moved["tools"])


def test_tools_left_out_are_disabled_not_deleted(cp) -> None:
    cp.put("/v1/tool-servers/inventory", json=SPEC, headers=ADMIN)
    fewer = SPEC | {"tools": {"stock": {"risk": "read"}}}
    out = cp.put("/v1/tool-servers/inventory", json=fewer, headers=ADMIN).json()
    assert {t["name"]: t["enabled"] for t in out["tools"]} == {
        "inventory/reserve_part": False,
        "inventory/stock": True,
    }


@pytest.mark.parametrize(
    ("name", "spec", "problem"),
    [
        ("memory", SPEC, "reserved"),
        ("inventory", SPEC | {"tools": {}}, "at least one tool"),
        (
            "inventory",
            SPEC | {"tools": {"x": {"context": {"user": {"from_arg": "u"}}}}},
            "not a context slot",
        ),
        (
            "inventory",
            SPEC | {"tools": {"x": {"context": {"item": {"from_arg": "p", "transform": "eval"}}}}},
            "unknown transform",
        ),
        (
            "inventory",
            SPEC | {"tools": {"x": {"context": {"labels": {"from_arg": "tags"}}}}},
            "use transform 'set'",
        ),
    ],
)
def test_bad_registrations_are_refused(cp, name, spec, problem) -> None:
    r = cp.put(f"/v1/tool-servers/{name}", json=spec, headers=ADMIN)
    assert r.status_code in (400, 422) and problem in r.text, r.text


def _facts(context_map) -> ToolFacts:
    return ToolFacts(name="inventory/reserve_part", risk="write", context_map=context_map)


@pytest.mark.parametrize(
    ("transform", "value", "expected"),
    [
        ("path", "calcs/../.github/workflows/ci.yml", ".github/workflows/ci.yml"),
        ("path", "/etc/passwd", "etc/passwd"),
        ("path", "../outside.txt", None),
        ("path", "a/../../b", None),
        ("lower", "Valves", "valves"),
        ("set", ["Urgent", "urgent ", "Spares"], ["spares", "urgent"]),
        ("set", "not a list", None),
        ("int", True, None),
        ("int", "42", 42),
    ],
)
def test_context_transforms(transform, value, expected) -> None:
    out = PolicyEngine.derive_context(
        _facts({"item": {"from_arg": "x", "transform": transform}}), {"x": value}
    )
    assert out.get("item") == expected


def test_context_map_validation_lists_every_problem() -> None:
    assert validate_context_map({"item": {"from_arg": "path", "transform": "path"}}) == []
    problems = validate_context_map({"project": {"from_arg": "p"}, "amount": {"transform": "int"}})
    assert len(problems) == 2


def test_expand_reads_only_named_variables() -> None:
    assert expand("${A:-x}/${B}", {"B": "y"}) == "x/y"
    with pytest.raises(WorkloadError):
        expand("${MISSING}", {})


def test_apply_needs_an_admin(cp, tmp_path: Path) -> None:
    manifest = tmp_path / "w.yaml"
    manifest.write_text("name: demo\n")
    cp.headers.update(PM)
    with pytest.raises(WorkloadError, match="needs an admin"):
        apply(manifest, cp)


def test_generic_slots_work_in_cedar_including_sets() -> None:
    from interlock_core.policy import AgentFacts, Effect, UserFacts, read_policy_dir

    root = Path(__file__).resolve().parent.parent / "policies"
    schema, policies = read_policy_dir(root)
    policies["guard/99-test"] = (
        "guard",
        '@id("no-urgent-parts-over-ten")\n'
        "forbid (principal, action, resource)\n"
        'when { context has labels && context.labels.contains("urgent") &&\n'
        "       context has amount && context.amount > 10 };\n",
    )
    engine = PolicyEngine.from_sources(schema, policies)
    t = _facts(
        {
            "item": {"from_arg": "part", "transform": "upper"},
            "amount": {"from_arg": "qty", "transform": "int"},
            "labels": {"from_arg": "tags", "transform": "set"},
        }
    )
    a = AgentFacts("stores", "active", 1, frozenset({t.name}), frozenset({"AURORA"}), frozenset())
    user = UserFacts(
        "pm.aurora@aurora-energy.example",
        frozenset({"operator"}),
        frozenset({"AURORA"}),
        frozenset(),
    )
    base = {"project": "AURORA", "on_behalf_of": user.email, "run_id": "r", "delegated": False}

    def decide(args):
        return engine.decide_tool(a, user, "invoke_tool", t, base | engine.derive_context(t, args))

    assert decide({"part": "v-1", "qty": 5, "tags": ["Urgent"]}).effect is Effect.allow
    denied = decide({"part": "v-1", "qty": 50, "tags": ["Urgent"]})
    assert denied.effect is Effect.deny and denied.policy_ids == ("no-urgent-parts-over-ten",)
