from __future__ import annotations

from sqlalchemy.orm import Session, sessionmaker

from interlock_control_plane import service
from interlock_core.config import Settings
from interlock_core.db import session_scope

PM = "pm.aurora@aurora-energy.example"
FIELD = "field.engineer@aurora-energy.example"


def start_run(
    sessions: sessionmaker[Session],
    settings: Settings,
    agent_slug: str = "document-agent",
    project: str = "AURORA",
    user: str = PM,
    budget_usd: float = 1.0,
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
            on_behalf_of=user,
            objective="Summarise Q1 invoices",
            budget_usd=budget_usd,
        )
        return str(run.id), token
