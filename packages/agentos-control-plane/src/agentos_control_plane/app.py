"""Control plane API (Phase 0 subset): agents, versions, runs, audit, kill switch.

Phase 0 has no authentication on this API and binds to localhost in Compose. Console SSO
via Keycloak/Entra ID arrives in Phase 1; do not expose this port.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from agentos_control_plane import service
from agentos_control_plane.schemas import (
    AgentCreate,
    AgentOut,
    AgentVersionCreate,
    AgentVersionOut,
    AuditOut,
    RunCreate,
    RunOut,
    VerifyOut,
)
from agentos_core import audit
from agentos_core.config import Settings, get_settings
from agentos_core.db import make_engine, make_session_factory
from agentos_core.models import Agent, AgentStatus, AuditEvent


def get_db(request: Request) -> Iterator[Session]:
    s: Session = request.app.state.sessions()
    try:
        yield s
        s.commit()
    except Exception:
        s.rollback()
        raise
    finally:
        s.close()


DB = Annotated[Session, Depends(get_db)]


def _agent_out(agent: Agent, tenant: str) -> AgentOut:
    return AgentOut(
        id=agent.id,
        tenant=tenant,
        slug=agent.slug,
        display_name=agent.display_name,
        owner=agent.owner,
        sponsor=agent.sponsor,
        status=agent.status.value,
        versions=[
            AgentVersionOut(
                version=v.version,
                model=v.model,
                allowed_tools=v.allowed_tools,
                allowed_projects=v.allowed_projects,
            )
            for v in agent.versions
        ],
    )


def create_app(
    settings: Settings | None = None, session_factory: sessionmaker[Session] | None = None
) -> FastAPI:
    settings = settings or get_settings()
    factory = session_factory or make_session_factory(make_engine(settings.database_url))
    app = FastAPI(title="AgentOS control plane", version="0.1.0")
    app.state.sessions = factory

    def handle(exc: Exception) -> HTTPException:
        if isinstance(exc, service.NotFound):
            return HTTPException(404, str(exc))
        if isinstance(exc, service.Conflict):
            return HTTPException(409, str(exc))
        raise exc

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/agents", response_model=AgentOut, status_code=201)
    def create_agent(body: AgentCreate, s: DB) -> AgentOut:
        try:
            tenant = service.get_tenant(s, body.tenant)
            agent = service.create_agent(
                s,
                tenant,
                slug=body.slug,
                display_name=body.display_name,
                owner=body.owner,
                sponsor=body.sponsor,
                description=body.description,
            )
        except (service.NotFound, service.Conflict) as exc:
            raise handle(exc) from exc
        s.refresh(agent)
        return _agent_out(agent, tenant.slug)

    @app.get("/v1/tenants/{tenant}/agents", response_model=list[AgentOut])
    def list_agents(tenant: str, s: DB) -> list[AgentOut]:
        try:
            t = service.get_tenant(s, tenant)
        except service.NotFound as exc:
            raise handle(exc) from exc
        agents = s.execute(select(Agent).where(Agent.tenant_id == t.id)).scalars()
        return [_agent_out(a, t.slug) for a in agents]

    @app.post(
        "/v1/tenants/{tenant}/agents/{slug}/versions",
        response_model=AgentVersionOut,
        status_code=201,
    )
    def add_version(tenant: str, slug: str, body: AgentVersionCreate, s: DB) -> AgentVersionOut:
        try:
            agent = service.get_agent(s, service.get_tenant(s, tenant), slug)
        except service.NotFound as exc:
            raise handle(exc) from exc
        v = service.add_version(
            s,
            agent,
            model=body.model,
            allowed_tools=body.allowed_tools,
            allowed_projects=body.allowed_projects,
        )
        return AgentVersionOut(
            version=v.version,
            model=v.model,
            allowed_tools=v.allowed_tools,
            allowed_projects=v.allowed_projects,
        )

    @app.post("/v1/tenants/{tenant}/agents/{slug}/suspend", status_code=204)
    def suspend(tenant: str, slug: str, s: DB) -> None:
        """Kill switch: the gateway refuses every call from this agent from now on."""
        try:
            agent = service.get_agent(s, service.get_tenant(s, tenant), slug)
        except service.NotFound as exc:
            raise handle(exc) from exc
        service.set_agent_status(s, agent, AgentStatus.suspended)

    @app.post("/v1/tenants/{tenant}/agents/{slug}/resume", status_code=204)
    def resume(tenant: str, slug: str, s: DB) -> None:
        try:
            agent = service.get_agent(s, service.get_tenant(s, tenant), slug)
        except service.NotFound as exc:
            raise handle(exc) from exc
        service.set_agent_status(s, agent, AgentStatus.active)

    @app.post("/v1/runs", response_model=RunOut, status_code=201)
    def start_run(body: RunCreate, s: DB) -> RunOut:
        try:
            tenant = service.get_tenant(s, body.tenant)
            agent = service.get_agent(s, tenant, body.agent_slug)
            run, token = service.start_run(
                s,
                settings,
                tenant=tenant,
                agent=agent,
                version=body.version,
                project=body.project,
                on_behalf_of=body.on_behalf_of,
                objective=body.objective,
                budget_usd=body.budget_usd,
            )
        except (service.NotFound, service.Conflict) as exc:
            raise handle(exc) from exc
        return RunOut(
            run_id=run.id,
            status=run.status.value,
            token=token,
            expires_in=settings.token_ttl_seconds,
        )

    @app.get("/v1/audit", response_model=list[AuditOut])
    def list_audit(
        s: DB, run_id: str | None = None, limit: Annotated[int, Query(le=500)] = 100
    ) -> list[AuditOut]:
        q = select(AuditEvent).order_by(AuditEvent.seq.desc()).limit(limit)
        if run_id:
            q = q.where(AuditEvent.run_id == run_id)
        return [
            AuditOut(
                seq=e.seq,
                occurred_at=e.occurred_at,
                agent=e.agent,
                on_behalf_of=e.on_behalf_of,
                action=e.action,
                resource=e.resource,
                decision=e.decision,
                policy_ids=e.policy_ids,
                run_id=e.run_id,
            )
            for e in s.execute(q).scalars()
        ]

    @app.get("/v1/audit/verify", response_model=VerifyOut)
    def verify(s: DB) -> VerifyOut:
        r = audit.verify_chain(s)
        return VerifyOut(ok=r.ok, checked=r.checked, first_bad_seq=r.first_bad_seq, reason=r.reason)

    return app
