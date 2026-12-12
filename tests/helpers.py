from __future__ import annotations

from sqlalchemy.orm import Session, sessionmaker

from agentos_control_plane import service
from agentos_core.config import Settings
from agentos_core.db import session_scope

PM = "pm.aurora@aurora-energy.example"


def start_run(
    sessions: sessionmaker[Session],
    settings: Settings,
    agent_slug: str = "document-agent",
    project: str = "AURORA",
) -> tuple[str, str]:
    with session_scope(sessions) as s:
        tenant = service.get_tenant(s, "aurora-energy")
        agent = service.get_agent(s, tenant, agent_slug)
        run, token = service.start_run(
            s,
            settings,
            tenant=tenant,
            agent=agent,
            version=None,
            project=project,
            on_behalf_of=PM,
            objective="Summarise Q1 invoices",
        )
        return str(run.id), token
