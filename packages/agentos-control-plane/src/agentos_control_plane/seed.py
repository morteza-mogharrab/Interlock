"""Seed the synthetic Aurora Energy tenant and the two Phase 0 demo agents.

Idempotent: safe to run on every ``make up``. ``python -m agentos_control_plane.seed``
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.orm import Session

from agentos_control_plane import service
from agentos_core.config import get_settings
from agentos_core.db import make_engine, make_session_factory, session_scope

TENANT = "aurora-energy"


@dataclass(frozen=True)
class AgentSpec:
    slug: str
    display_name: str
    description: str
    owner: str
    sponsor: str
    allowed_tools: list[str]
    allowed_projects: list[str]


_OWNER = "platform@aurora-energy.example"
_SPONSOR = "pm.aurora@aurora-energy.example"
_READ_DOCS = ["documents/search_documents", "documents/read_document"]

AGENTS = [
    AgentSpec(
        slug="document-agent",
        display_name="Document agent",
        description="Reads project documents and drafts internal summaries.",
        owner=_OWNER,
        sponsor=_SPONSOR,
        allowed_tools=[*_READ_DOCS, "email/draft_email"],
        allowed_projects=["AURORA"],
    ),
    AgentSpec(
        slug="coordinator-agent",
        display_name="Coordinator agent",
        description="Plans work and may send internal email, subject to approval.",
        owner=_OWNER,
        sponsor=_SPONSOR,
        allowed_tools=[*_READ_DOCS, "email/draft_email", "email/send_email"],
        allowed_projects=["AURORA"],
    ),
]


def seed(s: Session) -> None:
    tenant = service.get_or_create_tenant(s, TENANT, "Aurora Energy (synthetic)")
    service.get_or_create_project(s, tenant, "AURORA", "Project Aurora gas plant (synthetic)")
    service.get_or_create_project(s, tenant, "BOREALIS", "Project Borealis (synthetic)")
    for spec in AGENTS:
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
        if not agent.versions:
            service.add_version(
                s,
                agent,
                model="claude-sonnet-5-5",
                allowed_tools=spec.allowed_tools,
                allowed_projects=spec.allowed_projects,
            )


def main() -> None:
    factory = make_session_factory(make_engine(get_settings().database_url))
    with session_scope(factory) as s:
        seed(s)
    print("Seeded tenant 'aurora-energy' with projects AURORA, BOREALIS and 2 agents.")


if __name__ == "__main__":
    main()
