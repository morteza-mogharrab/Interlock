"""Registry operations shared by the API and the seed command."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from agentos_core.config import Settings
from agentos_core.models import (
    Agent,
    AgentStatus,
    AgentVersion,
    Project,
    Run,
    RunStatus,
    Tenant,
)
from agentos_core.tokens import issue_run_token


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


def get_or_create_tenant(s: Session, slug: str, name: str | None = None) -> Tenant:
    tenant = s.execute(select(Tenant).where(Tenant.slug == slug)).scalar_one_or_none()
    if tenant is None:
        tenant = Tenant(id=uuid.uuid4(), slug=slug, name=name or slug)
        s.add(tenant)
        s.flush()
    return tenant


def get_tenant(s: Session, slug: str) -> Tenant:
    tenant = s.execute(select(Tenant).where(Tenant.slug == slug)).scalar_one_or_none()
    if tenant is None:
        raise NotFound(f"tenant {slug!r} not found")
    return tenant


def get_or_create_project(s: Session, tenant: Tenant, code: str, name: str) -> Project:
    project = s.execute(
        select(Project).where(Project.tenant_id == tenant.id, Project.code == code)
    ).scalar_one_or_none()
    if project is None:
        project = Project(id=uuid.uuid4(), tenant_id=tenant.id, code=code, name=name)
        s.add(project)
        s.flush()
    return project


def get_agent(s: Session, tenant: Tenant, slug: str) -> Agent:
    agent = s.execute(
        select(Agent).where(Agent.tenant_id == tenant.id, Agent.slug == slug)
    ).scalar_one_or_none()
    if agent is None:
        raise NotFound(f"agent {slug!r} not found")
    return agent


def create_agent(
    s: Session,
    tenant: Tenant,
    *,
    slug: str,
    display_name: str,
    owner: str,
    sponsor: str,
    description: str = "",
) -> Agent:
    exists = s.execute(
        select(Agent.id).where(Agent.tenant_id == tenant.id, Agent.slug == slug)
    ).first()
    if exists:
        raise Conflict(f"agent {slug!r} already exists")
    agent = Agent(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        slug=slug,
        display_name=display_name,
        description=description,
        owner=owner,
        sponsor=sponsor,
        status=AgentStatus.active,
    )
    s.add(agent)
    s.flush()
    return agent


def add_version(
    s: Session, agent: Agent, *, model: str, allowed_tools: list[str], allowed_projects: list[str]
) -> AgentVersion:
    """Versions are immutable: changing an agent's scope always creates a new version."""
    current = s.execute(
        select(func.max(AgentVersion.version)).where(AgentVersion.agent_id == agent.id)
    ).scalar_one()
    version = AgentVersion(
        id=uuid.uuid4(),
        agent_id=agent.id,
        version=(current or 0) + 1,
        model=model,
        allowed_tools=sorted(set(allowed_tools)),
        allowed_projects=sorted(set(allowed_projects)),
    )
    s.add(version)
    s.flush()
    return version


def start_run(
    s: Session,
    settings: Settings,
    *,
    tenant: Tenant,
    agent: Agent,
    version: int | None,
    project: str,
    on_behalf_of: str,
    objective: str,
    budget_usd: float = 1.0,
) -> tuple[Run, str]:
    if agent.status is not AgentStatus.active:
        raise Conflict(f"agent is {agent.status.value}")
    q = select(AgentVersion).where(AgentVersion.agent_id == agent.id)
    q = (
        q.where(AgentVersion.version == version)
        if version
        else q.order_by(AgentVersion.version.desc()).limit(1)
    )
    av = s.execute(q).scalar_one_or_none()
    if av is None:
        raise NotFound("agent version not found")
    run = Run(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        agent_version_id=av.id,
        project_code=project,
        on_behalf_of=on_behalf_of,
        objective=objective,
        status=RunStatus.running,
        budget_usd=budget_usd,
    )
    s.add(run)
    s.flush()
    token = issue_run_token(
        settings,
        agent_id=str(agent.id),
        agent_slug=agent.slug,
        agent_version=av.version,
        tenant=tenant.slug,
        run_id=str(run.id),
        project=project,
        on_behalf_of=on_behalf_of,
    )
    return run, token


def set_agent_status(s: Session, agent: Agent, status: AgentStatus) -> None:
    agent.status = status
    s.flush()
