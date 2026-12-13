"""Seed the synthetic Aurora Energy tenant: projects, people, tools, policies and agents.

Idempotent: safe to run on every ``make up``. If an agent's seeded definition changes, a
new immutable version is added rather than editing the old one.
``python -m interlock_control_plane.seed``
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from interlock_control_plane import service
from interlock_core.config import Settings, get_settings
from interlock_core.db import lock_schema, make_engine, make_session_factory, session_scope
from interlock_core.keys import active_key

TENANT = "aurora-energy"
DOMAIN = "aurora-energy.example"


@dataclass(frozen=True)
class UserSpec:
    email: str
    display_name: str
    roles: list[str]
    projects: list[str]
    disciplines: list[str]


USERS = [
    UserSpec(
        f"admin@{DOMAIN}",
        "Platform admin",
        ["admin", "approver"],
        ["AURORA", "BOREALIS"],
        ["project_controls"],
    ),
    # Project manager on Aurora: starts runs, can see cost data.
    UserSpec(
        f"pm.aurora@{DOMAIN}",
        "Dana Whitford (PM, Aurora)",
        ["operator", "approver"],
        ["AURORA"],
        ["project_controls"],
    ),
    # Project controls lead: approves outbound actions for Aurora runs.
    UserSpec(
        f"controls.lead@{DOMAIN}",
        "Priya Natarajan (Project Controls Lead)",
        ["approver", "viewer"],
        ["AURORA"],
        ["project_controls"],
    ),
    # Field engineer on Aurora: may use agents, may not see commercial data.
    UserSpec(
        f"field.engineer@{DOMAIN}",
        "Sam Okafor (Field Engineer)",
        ["operator"],
        ["AURORA"],
        ["engineering"],
    ),
    # Project director: decides change orders above the controls lead's authority (ADR 0016).
    UserSpec(
        f"director@{DOMAIN}",
        "Morgan Reyes (Project Director, Aurora)",
        ["approver", "project_director", "viewer"],
        ["AURORA"],
        ["project_controls"],
    ),
    UserSpec(
        f"pm.borealis@{DOMAIN}",
        "Lee Martel (PM, Borealis)",
        ["operator", "approver"],
        ["BOREALIS"],
        ["project_controls"],
    ),
]


@dataclass(frozen=True)
class AgentSpec:
    slug: str
    display_name: str
    description: str
    owner: str
    sponsor: str
    allowed_tools: list[str]
    allowed_projects: list[str]
    config: dict[str, Any] = field(default_factory=dict)
    model: str = "claude-opus-5-5"


_OWNER = f"platform@{DOMAIN}"
_SPONSOR = f"pm.aurora@{DOMAIN}"
_READ_DOCS = ["documents/search_documents", "documents/read_document"]
_SQL = ["sql/list_tables", "sql/query"]
_MEMORY = ["memory/recall", "memory/remember"]
# Built-in tool servers run inside the gateway; they are always registered.
BUILTIN_SERVERS = {"memory": "internal://memory"}
_MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "interlock-mock"]

AGENTS = [
    AgentSpec(
        slug="document-agent",
        display_name="Document agent",
        description="Reads project documents, proposes memories and drafts internal summaries.",
        owner=_OWNER,
        sponsor=_SPONSOR,
        allowed_tools=[*_READ_DOCS, *_MEMORY, "email/draft_email"],
        allowed_projects=["AURORA"],
        config={"models": _MODELS},
    ),
    AgentSpec(
        slug="coordinator-agent",
        display_name="Coordinator agent",
        description="Plans work and may send internal email, subject to approval.",
        owner=_OWNER,
        sponsor=_SPONSOR,
        allowed_tools=[*_READ_DOCS, "email/draft_email", "email/send_email"],
        allowed_projects=["AURORA"],
        config={"models": _MODELS},
    ),
    AgentSpec(
        slug="project-analyst",
        display_name="Project analyst (LLM reference agent)",
        description="Answers project questions from documents and cost data, with citations.",
        owner=_OWNER,
        sponsor=_SPONSOR,
        allowed_tools=[
            *_READ_DOCS,
            *_SQL,
            "email/draft_email",
            "email/send_email",
            "memory/recall",
            "changes/submit_change_order",
            "code/run_python",
        ],
        allowed_projects=["AURORA", "BOREALIS"],
        config={"models": _MODELS, "may_delegate_to": ["cost-analyst"], "effort": "high"},
    ),
    AgentSpec(
        slug="cost-analyst",
        display_name="Cost analyst (sub-agent)",
        description="Read-only cost queries, reached only through delegation.",
        owner=_OWNER,
        sponsor=_SPONSOR,
        allowed_tools=_SQL,
        allowed_projects=["AURORA", "BOREALIS"],
        config={"models": _MODELS},
    ),
    AgentSpec(
        slug="schedule-analyst",
        display_name="Schedule analyst (sub-agent)",
        description="Milestone forecasts against baseline and the schedule narrative.",
        owner=_OWNER,
        sponsor=_SPONSOR,
        allowed_tools=[*_READ_DOCS, *_SQL],
        allowed_projects=["AURORA", "BOREALIS"],
        config={"models": _MODELS},
    ),
    AgentSpec(
        slug="status-coordinator",
        display_name="Status assessment coordinator",
        description=(
            "Runs a project status assessment: delegates cost, schedule and document "
            "reviews to specialists, then writes one cited assessment."
        ),
        owner=_OWNER,
        sponsor=_SPONSOR,
        allowed_tools=[*_READ_DOCS, *_SQL, *_MEMORY, "email/draft_email"],
        allowed_projects=["AURORA", "BOREALIS"],
        config={
            "models": _MODELS,
            "may_delegate_to": ["cost-analyst", "schedule-analyst", "document-agent"],
            "workflow": "status_assessment",
        },
    ),
]


def _ensure_agent(s: Session, tenant: Any, spec: AgentSpec) -> None:
    try:
        agent = service.get_agent(s, tenant, spec.slug)
    except service.NotFound:
        agent = service.create_agent(
            s,
            tenant,
            slug=spec.slug,
            display_name=spec.display_name,
            owner=spec.owner,
            sponsor=spec.sponsor,
            description=spec.description,
        )
    latest = service.latest_version(s, agent)
    wanted = (sorted(set(spec.allowed_tools)), sorted(set(spec.allowed_projects)), spec.config)
    if (
        latest is None
        or (
            list(latest.allowed_tools),
            list(latest.allowed_projects),
            dict(latest.config or {}),
        )
        != wanted
    ):
        service.add_version(
            s,
            agent,
            model=spec.model,
            allowed_tools=spec.allowed_tools,
            allowed_projects=spec.allowed_projects,
            config=spec.config,
        )


def seed(s: Session, settings: Settings | None = None) -> None:
    settings = settings or get_settings()
    demo = settings.seed_demo
    tenant = service.get_or_create_tenant(
        s, TENANT, "Aurora Energy (synthetic)" if demo else "Interlock"
    )
    demo_projects = ["AURORA", "BOREALIS"] if demo else []
    if demo:
        service.get_or_create_project(s, tenant, "AURORA", "Project Aurora gas plant (synthetic)")
        service.get_or_create_project(
            s, tenant, "BOREALIS", "Project Borealis pipeline (synthetic)"
        )
        for u in USERS:
            service.upsert_user(
                s,
                tenant,
                email=u.email,
                display_name=u.display_name,
                roles=u.roles,
                projects=u.projects,
                disciplines=u.disciplines,
            )
    if settings.bootstrap_admin:
        # The first real person (signs in with OIDC); everyone else is added through the API.
        service.upsert_user(
            s,
            tenant,
            email=settings.bootstrap_admin.strip().lower(),
            display_name="Bootstrap admin",
            roles=["admin", "operator", "approver", "viewer"],
            projects=demo_projects,
            disciplines=[],
        )
    policy_dir = Path(settings.policy_dir)
    servers = settings.seed_tool_server_map() | BUILTIN_SERVERS
    service.seed_tools(s, servers, policy_dir / "tools.json")
    service.seed_policies(s, tenant, str(policy_dir), author="seed")
    if demo:
        for spec in AGENTS:
            _ensure_agent(s, tenant, spec)
    if settings.signing_backend == "db":
        active_key(s)


def main() -> None:
    settings = get_settings()
    factory = make_session_factory(make_engine(settings.database_url))
    with session_scope(factory) as s:
        lock_schema(s)  # replicas starting together seed one at a time
        seed(s, settings)
    servers = sorted(settings.seed_tool_server_map() | BUILTIN_SERVERS)
    if settings.seed_demo:
        print(
            f"Seeded tenant {TENANT!r}: projects AURORA, BOREALIS; {len(USERS)} users; "
            f"{len(AGENTS)} agents; tool servers {servers}."
        )
    else:
        admin = settings.bootstrap_admin or "none (set INTERLOCK_BOOTSTRAP_ADMIN)"
        print(f"Seeded tenant {TENANT!r} without demo data; admin {admin}; tool servers {servers}.")


if __name__ == "__main__":
    main()
