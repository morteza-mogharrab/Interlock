"""Control plane API: sign-in, agents, runs and token exchange, policies, tools,
approvals, users and audit.

Every route except ``/healthz`` and ``/.well-known/jwks.json`` needs a signed-in human
(see :mod:`interlock_control_plane.auth`), except token exchange, which is authenticated
by the parent run's token. Human actions that change what agents can do are written to
the same hash-chained audit ledger as agent actions.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import uuid
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from interlock_control_plane import service
from interlock_control_plane.auth import CurrentPrincipal, OidcVerifier, Principal, require
from interlock_control_plane.deps import get_db
from interlock_control_plane.schemas import (
    AgentCreate,
    AgentOut,
    AgentVersionCreate,
    AgentVersionOut,
    ApprovalDecide,
    ApprovalOut,
    AuditOut,
    InternalApproval,
    InternalComplete,
    InternalDelegate,
    InternalDelegated,
    InternalFollowUp,
    InternalStatus,
    InternalToken,
    ManifestApproveIn,
    MemoryCreate,
    MemoryOut,
    MemoryReview,
    PolicyIn,
    PolicyOut,
    ProjectIn,
    ProjectOut,
    RunCreate,
    RunFinish,
    RunOut,
    RunStatusOut,
    SimulatedDecision,
    SimulateOut,
    SimulateRequest,
    TokenExchangeIn,
    TokenExchangeOut,
    ToolOut,
    ToolServerIn,
    ToolServerOut,
    UserIn,
    UserOut,
    VerifyOut,
)
from interlock_core import __version__, audit, memory, notify
from interlock_core import temporal as durable
from interlock_core.config import Settings, get_settings
from interlock_core.db import make_engine, make_session_factory
from interlock_core.keys import jwks
from interlock_core.models import (
    Agent,
    AgentStatus,
    AgentVersion,
    Approval,
    AppUser,
    AuditEvent,
    MemoryItem,
    Project,
    Run,
    RunStatus,
    Tool,
    ToolServer,
)
from interlock_core.policy import (
    AgentFacts,
    PolicyEngine,
    PolicyLoadError,
    ToolFacts,
    UserFacts,
    read_policy_dir,
)

DB = Annotated[Session, Depends(get_db)]
Admin = Annotated[Principal, Depends(require("admin"))]
Operator = Annotated[Principal, Depends(require("operator"))]
Approver = Annotated[Principal, Depends(require("approver"))]

TOKEN_EXCHANGE_GRANT = "urn:ietf:params:oauth:grant-type:token-exchange"
DEFAULT_MODEL = "claude-opus-5-5"
WORKER_ACTOR = "service:worker"

log = logging.getLogger("interlock.control_plane")


def require_worker(request: Request, authorization: Annotated[str | None, Header()] = None) -> None:
    """Internal routes are for Temporal workers, authenticated by a service key."""
    expected: str = request.app.state.settings.worker_api_key
    presented = (authorization or "").removeprefix("Bearer ").strip()
    if not expected or not hmac.compare_digest(presented.encode(), expected.encode()):
        raise HTTPException(401, "worker credential required")


Worker = Annotated[None, Depends(require_worker)]


def _version_out(v: AgentVersion) -> AgentVersionOut:
    config = v.config or {}
    return AgentVersionOut(
        version=v.version,
        model=v.model,
        allowed_tools=v.allowed_tools,
        allowed_projects=v.allowed_projects,
        models=list(config.get("models", [])),
        may_delegate_to=list(config.get("may_delegate_to", [])),
    )


def _agent_out(agent: Agent, tenant: str) -> AgentOut:
    return AgentOut(
        id=agent.id,
        tenant=tenant,
        slug=agent.slug,
        display_name=agent.display_name,
        owner=agent.owner,
        sponsor=agent.sponsor,
        status=agent.status.value,
        versions=[_version_out(v) for v in agent.versions],
    )


def _err(exc: Exception) -> HTTPException:
    mapping = {
        service.NotFound: 404,
        service.Conflict: 409,
        service.Forbidden: 403,
        service.Invalid: 400,
    }
    for cls, status in mapping.items():
        if isinstance(exc, cls):
            return HTTPException(status, str(exc))
    raise exc


def _same_tenant(principal: Principal, tenant: str) -> None:
    if principal.tenant.slug != tenant:
        raise HTTPException(403, "other tenants are not visible to you")


def create_app(
    settings: Settings | None = None,
    session_factory: sessionmaker[Session] | None = None,
    temporal_client: Any | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    factory = session_factory or make_session_factory(make_engine(settings.database_url))
    app = FastAPI(title="Interlock control plane", version=__version__)
    app.state.sessions = factory
    app.state.settings = settings
    app.state.oidc = OidcVerifier(settings)
    app.state.temporal = temporal_client
    temporal_lock = asyncio.Lock()
    errors = (service.NotFound, service.Conflict, service.Forbidden, service.Invalid)
    origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
    if origins:
        # The console is a separate origin. Bearer tokens only: no cookies, no credentials.
        app.add_middleware(
            CORSMiddleware,
            allow_origins=origins,
            allow_methods=["GET", "POST", "PUT"],
            allow_headers=["Authorization", "Content-Type"],
        )

    async def temporal() -> Any:
        """The Temporal client, connected on first use (durable runs only)."""
        if app.state.temporal is None:
            async with temporal_lock:
                if app.state.temporal is None:
                    try:
                        app.state.temporal = await durable.connect(settings)
                    except Exception as exc:
                        raise HTTPException(503, f"durable runs unavailable: {exc}") from exc
        return app.state.temporal

    async def cancel_workflows(workflow_ids: list[str]) -> None:
        if not workflow_ids:
            return
        client = await temporal()
        for wid in workflow_ids:
            try:
                await client.get_workflow_handle(wid).cancel()
            except Exception as exc:  # already finished, or Temporal briefly down
                log.warning("could not cancel workflow %s: %s", wid, exc)

    # --- Public -----------------------------------------------------------------------

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/.well-known/jwks.json")
    def well_known_jwks(s: DB) -> dict[str, Any]:
        """Public keys for run tokens. The gateway verifies against this document."""
        service.get_or_create_signing_key(s)
        return jwks(s, settings)

    @app.get("/v1/me", response_model=UserOut)
    def me(principal: CurrentPrincipal) -> UserOut:
        return _user_out(principal.user, principal.tenant.slug)

    # --- Agents -----------------------------------------------------------------------

    @app.post("/v1/agents", response_model=AgentOut, status_code=201)
    def create_agent(body: AgentCreate, s: DB, principal: Admin) -> AgentOut:
        _same_tenant(principal, body.tenant)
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
        except errors as exc:
            raise _err(exc) from exc
        service.audit_human(
            s,
            tenant=tenant.slug,
            actor=principal.email,
            action="agent/create",
            resource=f"agent:{agent.slug}",
        )
        s.refresh(agent)
        return _agent_out(agent, tenant.slug)

    @app.get("/v1/tenants/{tenant}/agents", response_model=list[AgentOut])
    def list_agents(tenant: str, s: DB, principal: CurrentPrincipal) -> list[AgentOut]:
        _same_tenant(principal, tenant)
        agents = s.execute(select(Agent).where(Agent.tenant_id == principal.tenant.id)).scalars()
        return [_agent_out(a, tenant) for a in agents]

    @app.post(
        "/v1/tenants/{tenant}/agents/{slug}/versions",
        response_model=AgentVersionOut,
        status_code=201,
    )
    def add_version(
        tenant: str, slug: str, body: AgentVersionCreate, s: DB, principal: Admin
    ) -> AgentVersionOut:
        _same_tenant(principal, tenant)
        try:
            agent = service.get_agent(s, principal.tenant, slug)
        except errors as exc:
            raise _err(exc) from exc
        config: dict[str, Any] = {}
        if body.models:
            config["models"] = sorted(set(body.models))
        if body.may_delegate_to:
            config["may_delegate_to"] = sorted(set(body.may_delegate_to))
        v = service.add_version(
            s,
            agent,
            model=body.model,
            allowed_tools=body.allowed_tools,
            allowed_projects=body.allowed_projects,
            config=config,
        )
        service.audit_human(
            s,
            tenant=tenant,
            actor=principal.email,
            action="agent/version",
            resource=f"agent:{slug}",
            detail={"version": v.version, "tools": v.allowed_tools},
        )
        return _version_out(v)

    @app.post("/v1/tenants/{tenant}/agents/{slug}/suspend", status_code=204)
    async def suspend(tenant: str, slug: str, s: DB, principal: Admin) -> None:
        """Kill switch: the gateway refuses every call from this agent within seconds,
        its active runs are cancelled, and their durable workflows are stopped."""
        _set_status(s, principal, tenant, slug, AgentStatus.suspended)
        agent = service.get_agent(s, principal.tenant, slug)
        runs = service.active_runs_of(s, agent)
        workflow_ids = [r.workflow_id for r in runs if r.workflow_id]
        for run in runs:
            service.finish_run(s, run, RunStatus.cancelled)
        if runs:
            service.audit_human(
                s,
                tenant=tenant,
                actor=principal.email,
                action="run/cancel",
                resource=f"agent:{slug}",
                detail={"reason": "agent suspended", "runs": [str(r.id) for r in runs]},
            )
        s.commit()
        await cancel_workflows(workflow_ids)

    @app.post("/v1/tenants/{tenant}/agents/{slug}/resume", status_code=204)
    def resume(tenant: str, slug: str, s: DB, principal: Admin) -> None:
        _set_status(s, principal, tenant, slug, AgentStatus.active)

    def _set_status(
        s: Session, principal: Principal, tenant: str, slug: str, status: AgentStatus
    ) -> None:
        _same_tenant(principal, tenant)
        try:
            agent = service.get_agent(s, principal.tenant, slug)
        except errors as exc:
            raise _err(exc) from exc
        service.set_agent_status(s, agent, status)
        service.audit_human(
            s,
            tenant=tenant,
            actor=principal.email,
            action=f"agent/{status.value}",
            resource=f"agent:{slug}",
        )

    # --- Runs and tokens --------------------------------------------------------------

    @app.post("/v1/runs", response_model=RunOut, status_code=201)
    async def start_run(body: RunCreate, s: DB, principal: Operator) -> RunOut:
        if body.tenant and body.tenant != principal.tenant.slug:
            raise HTTPException(403, "other tenants are not visible to you")
        if body.on_behalf_of and body.on_behalf_of.lower() != principal.email.lower():
            raise HTTPException(403, "runs always act on behalf of the signed-in user")
        if body.project not in principal.projects:
            raise HTTPException(403, f"{principal.email} is not a member of {body.project}")
        try:
            agent = service.get_agent(s, principal.tenant, body.agent_slug)
            run, token = service.start_run(
                s,
                settings,
                tenant=principal.tenant,
                agent=agent,
                version=body.version,
                project=body.project,
                on_behalf_of=principal.email,
                objective=body.objective,
                budget_usd=body.budget_usd,
            )
        except errors as exc:
            raise _err(exc) from exc
        service.audit_human(
            s,
            tenant=principal.tenant.slug,
            actor=principal.email,
            action="run/start",
            resource=f"agent:{agent.slug}",
            run_id=str(run.id),
            detail={
                "project": body.project,
                "budget_usd": body.budget_usd,
                "durable": body.durable,
            },
        )
        if not body.durable:
            return RunOut(
                run_id=run.id,
                status=run.status.value,
                token=token,
                expires_in=settings.token_ttl_seconds,
            )

        version = s.get(AgentVersion, run.agent_version_id)
        workflow_name = (
            durable.ASSESSMENT_WORKFLOW_NAME
            if version and (version.config or {}).get("workflow") == "status_assessment"
            else durable.WORKFLOW_NAME
        )
        run.workflow_id = durable.workflow_id(str(run.id))
        run_input = {
            "run_id": str(run.id),
            "project": run.project_code,
            "objective": run.objective,
            "model": body.model or (version.model if version and version.model else DEFAULT_MODEL),
            "effort": body.effort,
            "max_turns": body.max_turns,
            "max_tokens": 4096,
            "approval_timeout_seconds": settings.approval_ttl_seconds,
            "tool_timeout_seconds": settings.durable_tool_timeout_seconds,
            "approval_remind_seconds": settings.approval_remind_seconds,
            "approval_escalate_seconds": settings.approval_escalate_seconds,
        }
        # The worker will look the run up by id, so it must be committed first.
        s.commit()
        try:
            client = await temporal()
            await client.start_workflow(
                workflow_name,
                run_input,
                id=run.workflow_id,
                task_queue=settings.temporal_task_queue,
            )
        except Exception as exc:
            service.finish_run(s, run, RunStatus.failed)
            run.result = {"text": "Could not start the durable run.", "stop_reason": "error"}
            s.commit()
            if isinstance(exc, HTTPException):
                raise
            raise HTTPException(503, f"could not start durable run: {exc}") from exc
        return RunOut(run_id=run.id, status=run.status.value, workflow_id=run.workflow_id)

    @app.get("/v1/runs", response_model=list[RunStatusOut])
    def list_runs(
        s: DB,
        principal: CurrentPrincipal,
        limit: Annotated[int, Query(le=200)] = 50,
        status: str | None = None,
    ) -> list[RunStatusOut]:
        q = (
            select(Run)
            .where(Run.tenant_id == principal.tenant.id)
            .order_by(Run.created_at.desc())
            .limit(limit)
        )
        if "admin" not in principal.roles:
            q = q.where(Run.project_code.in_(principal.projects or [""]))
        if status:
            q = q.where(Run.status == RunStatus(status))
        return [_run_status(s, r) for r in s.execute(q).scalars()]

    @app.get("/v1/runs/{run_id}", response_model=RunStatusOut)
    def get_run(run_id: uuid.UUID, s: DB, principal: CurrentPrincipal) -> RunStatusOut:
        return _run_status(s, _visible_run(s, principal, run_id))

    @app.post("/v1/runs/{run_id}/finish", status_code=204)
    async def finish_run(run_id: uuid.UUID, body: RunFinish, s: DB, principal: Operator) -> None:
        run = _visible_run(s, principal, run_id)
        if run.on_behalf_of.lower() != principal.email.lower() and "admin" not in principal.roles:
            raise HTTPException(403, "only the run's user or an admin can finish it")
        try:
            service.finish_run(s, run, RunStatus(body.status))
        except errors as exc:
            raise _err(exc) from exc
        service.audit_human(
            s,
            tenant=principal.tenant.slug,
            actor=principal.email,
            action="run/finish",
            resource=f"run:{run.id}",
            run_id=str(run.id),
            detail={"status": body.status},
        )
        if run.workflow_id and body.status == "cancelled":
            s.commit()
            await cancel_workflows([run.workflow_id])

    def _visible_run(s: Session, principal: Principal, run_id: uuid.UUID) -> Run:
        run = s.get(Run, run_id)
        if run is None or run.tenant_id != principal.tenant.id:
            raise HTTPException(404, "run not found")
        if run.project_code not in principal.projects and "admin" not in principal.roles:
            raise HTTPException(404, "run not found")
        return run

    @app.post("/v1/token/exchange", response_model=TokenExchangeOut)
    def token_exchange(body: TokenExchangeIn, s: DB) -> TokenExchangeOut:
        """Sub-agent delegation (RFC 8693 shape). Authenticated by the parent's run token."""
        if body.grant_type != TOKEN_EXCHANGE_GRANT:
            raise HTTPException(400, "unsupported_grant_type")
        scope = body.scope.split()
        try:
            run, token, ttl = service.exchange_token(
                s,
                settings,
                subject_token=body.subject_token,
                audience=body.audience,
                scope=scope,
                objective=body.objective,
                budget_usd=body.budget_usd,
            )
        except errors as exc:
            raise _err(exc) from exc
        parent = s.get(Run, run.parent_run_id) if run.parent_run_id else None
        tenant_slug = service.tenant_slug(s, run.tenant_id)
        service.audit_human(
            s,
            tenant=tenant_slug,
            actor=run.on_behalf_of,
            action="token/exchange",
            resource=f"agent:{body.audience}",
            run_id=str(run.id),
            detail={
                "parent_run_id": str(parent.id) if parent else None,
                "scope_tools": run.scope_tools,
                "budget_usd": str(run.budget_usd),
            },
        )
        return TokenExchangeOut(
            access_token=token,
            expires_in=ttl,
            run_id=run.id,
            scope=" ".join(run.scope_tools or []),
        )

    # --- Internal: Temporal workers ---------------------------------------------------

    def _run_or_404(s: Session, run_id: uuid.UUID) -> Run:
        run = s.get(Run, run_id)
        if run is None or run.workflow_id is None:
            raise HTTPException(404, "durable run not found")
        return run

    @app.post("/v1/internal/runs/{run_id}/token", response_model=InternalToken)
    def internal_token(run_id: uuid.UUID, s: DB, _: Worker) -> InternalToken:
        run = _run_or_404(s, run_id)
        try:
            token, ttl = service.issue_token_for_run(s, settings, run)
        except errors as exc:
            raise _err(exc) from exc
        return InternalToken(token=token, expires_in=ttl)

    @app.post("/v1/internal/runs/{run_id}/status", status_code=204)
    def internal_status(run_id: uuid.UUID, body: InternalStatus, s: DB, _: Worker) -> None:
        run = _run_or_404(s, run_id)
        try:
            service.set_run_status(s, run, RunStatus(body.status))
        except service.Conflict:
            return  # the run already ended (e.g. cancelled); the workflow finds out next step
        except errors as exc:
            raise _err(exc) from exc

    @app.post("/v1/internal/runs/{run_id}/complete", status_code=204)
    def internal_complete(run_id: uuid.UUID, body: InternalComplete, s: DB, _: Worker) -> None:
        run = _run_or_404(s, run_id)
        ended_now = service.complete_run(s, run, RunStatus(body.status), body.result)
        service.audit_human(
            s,
            tenant=service.tenant_slug(s, run.tenant_id),
            actor=WORKER_ACTOR,
            action="run/complete",
            resource=f"run:{run.id}",
            run_id=str(run.id),
            detail={
                "status": run.status.value,
                "reported": body.status,
                "stop_reason": str(body.result.get("stop_reason", "")),
                "result_sha256": audit.sha256_json(body.result),
                "already_ended": not ended_now,
            },
        )

    @app.post("/v1/internal/runs/{run_id}/children", response_model=InternalDelegated)
    def internal_delegate(
        run_id: uuid.UUID, body: InternalDelegate, s: DB, _: Worker
    ) -> InternalDelegated:
        """A durable coordinator delegates to a specialist (same rules as token exchange)."""
        parent = _run_or_404(s, run_id)
        version = s.get(AgentVersion, parent.agent_version_id)
        tenant_slug = service.tenant_slug(s, parent.tenant_id)
        try:
            child, _token, _ttl = service.delegate_run(
                s,
                settings,
                tenant=service.get_tenant(s, tenant_slug),
                parent=parent,
                parent_tools=set(version.allowed_tools or []) if version else set(),
                audience=body.agent,
                scope=body.scope,
                objective=body.objective,
                budget_usd=body.budget_usd,
                ttl=settings.token_ttl_seconds,
            )
        except errors as exc:
            raise _err(exc) from exc
        child.workflow_id = durable.workflow_id(str(child.id))
        service.audit_human(
            s,
            tenant=tenant_slug,
            actor=WORKER_ACTOR,
            action="run/delegate",
            resource=f"agent:{body.agent}",
            run_id=str(child.id),
            detail={
                "parent_run_id": str(parent.id),
                "scope_tools": child.scope_tools,
                "budget_usd": str(child.budget_usd),
            },
        )
        return InternalDelegated(
            run_id=child.id,
            workflow_id=child.workflow_id,
            scope_tools=list(child.scope_tools or []),
            budget_usd=float(child.budget_usd),
        )

    @app.post("/v1/internal/approvals/{approval_id}/follow-up")
    def internal_follow_up(
        approval_id: uuid.UUID, body: InternalFollowUp, s: DB, _: Worker
    ) -> dict[str, Any]:
        """Approval reminders and escalation (ADR 0016), driven by the run's workflow."""
        a = s.get(Approval, approval_id)
        if a is None:
            raise HTTPException(404, "approval not found")
        change = service.follow_up_approval(s, a, body.step)
        if change is None or change.get("already"):
            return {"status": a.status, "changed": False}
        run = s.get(Run, a.run_id)
        service.audit_human(
            s,
            tenant=service.tenant_slug(s, run.tenant_id) if run else "",
            actor=WORKER_ACTOR,
            action=f"approval/{body.step}",
            resource=a.action,
            run_id=str(a.run_id),
            detail={"approval_id": str(a.id), **change},
        )
        if run is not None:
            to = notify.people_with_role(
                s,
                run.tenant_id,
                run.project_code,
                service.approval_deciders(a),
                exclude=run.on_behalf_of,
            )
            what = "Reminder" if body.step == "remind" else "Escalated"
            notify.send(
                settings,
                notify.Notification(
                    kind=f"approval/{body.step}",
                    tenant=service.tenant_slug(s, run.tenant_id),
                    to=to,
                    subject=f"{what}: approval still waiting for {a.action} on {run.project_code}",
                    link=f"{settings.console_url}/#/approvals",
                    facts={"approval": str(a.id), **change},
                ),
            )
        return {"status": a.status, "changed": True, **change}

    @app.get("/v1/internal/approvals/{approval_id}", response_model=InternalApproval)
    def internal_approval(approval_id: uuid.UUID, s: DB, _: Worker) -> InternalApproval:
        a = s.get(Approval, approval_id)
        if a is None:
            raise HTTPException(404, "approval not found")
        status = a.status
        if status == "pending" and a.expires_at is not None:
            expires = a.expires_at if a.expires_at.tzinfo else a.expires_at.replace(tzinfo=UTC)
            if expires <= datetime.now(UTC):
                a.status = status = "expired"
        return InternalApproval(id=a.id, status=status)

    # --- Memory (ADR 0011) -------------------------------------------------------------

    def _memory_out(m: MemoryItem) -> MemoryOut:
        return MemoryOut(
            id=m.id,
            scope=m.scope,
            scope_key=m.scope_key,
            project=m.scope_key.rsplit("@", 1)[-1],
            content=m.content,
            source_ref=m.source_ref,
            source_run_id=m.source_run_id,
            author=m.author,
            state=m.state,
            flags=list(m.flags or []),
            reviewed_by=m.reviewed_by,
            reviewed_at=m.reviewed_at,
            created_at=m.created_at,
        )

    def _memory_visible(principal: Principal, m: MemoryItem) -> bool:
        project = m.scope_key.rsplit("@", 1)[-1]
        return project in principal.projects or "admin" in principal.roles

    @app.get("/v1/memories", response_model=list[MemoryOut])
    def list_memories(
        s: DB, principal: CurrentPrincipal, state: str = "quarantined"
    ) -> list[MemoryOut]:
        rows = s.execute(
            select(MemoryItem)
            .where(MemoryItem.tenant_id == principal.tenant.id, MemoryItem.state == state)
            .order_by(MemoryItem.created_at.desc())
            .limit(200)
        ).scalars()
        return [_memory_out(m) for m in rows if _memory_visible(principal, m)]

    @app.post("/v1/memories", response_model=MemoryOut, status_code=201)
    def add_memory(body: MemoryCreate, s: DB, principal: Approver) -> MemoryOut:
        """A person on the project records a fact directly. It is active at once."""
        if body.project not in principal.projects:
            raise HTTPException(403, f"you are not on {body.project}")
        item, _ = memory.propose(
            s,
            tenant_id=principal.tenant.id,
            project=body.project,
            agent_slug="",
            author=f"user:{principal.email}",
            content=body.content,
            source_ref=body.source_ref,
            source_run_id=None,
            company_domain=settings.company_domain,
        )
        if item.state == "quarantined":
            memory.review(s, item, reviewer=principal.email, confirm=True)
        service.audit_human(
            s,
            tenant=principal.tenant.slug,
            actor=principal.email,
            action="memory/add",
            resource=f"memory:{item.id}",
            detail={"project": body.project, "content_sha256": item.content_sha256},
        )
        return _memory_out(item)

    @app.post("/v1/memories/{memory_id}/review", response_model=MemoryOut)
    def review_memory(
        memory_id: uuid.UUID, body: MemoryReview, s: DB, principal: Approver
    ) -> MemoryOut:
        """Confirm or reject a memory an agent proposed. Only confirmed memories are
        recalled. The person whose run proposed it cannot confirm it."""
        m = s.get(MemoryItem, memory_id)
        if m is None or m.tenant_id != principal.tenant.id:
            raise HTTPException(404, "memory not found")
        project = m.scope_key.rsplit("@", 1)[-1]
        if project not in principal.projects:
            raise HTTPException(403, f"you are not on {project}")
        if body.confirm and m.source_run_id is not None:
            source = s.get(Run, m.source_run_id)
            if source is not None and source.on_behalf_of.lower() == principal.email.lower():
                raise HTTPException(
                    403, "separation of duties: a memory from your own run needs another reviewer"
                )
        try:
            memory.review(s, m, reviewer=principal.email, confirm=body.confirm)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        service.audit_human(
            s,
            tenant=principal.tenant.slug,
            actor=principal.email,
            action="memory/review",
            resource=f"memory:{m.id}",
            decision="allow" if body.confirm else "deny",
            run_id=str(m.source_run_id) if m.source_run_id else None,
            detail={
                "state": m.state,
                "flags": list(m.flags or []),
                "content_sha256": m.content_sha256,
            },
        )
        return _memory_out(m)

    # --- Policy simulator ---------------------------------------------------------------

    @app.post("/v1/policies/simulate", response_model=SimulateOut)
    def simulate(body: SimulateRequest, s: DB, principal: Approver) -> SimulateOut:
        """What would Interlock decide for this call, now and with these policy edits?
        Nothing is saved. Use it before ``PUT /v1/policies/{name}``."""
        try:
            agent = service.get_agent(s, principal.tenant, body.agent_slug)
        except errors as exc:
            raise _err(exc) from exc
        version = service.latest_version(s, agent)
        user = s.execute(
            select(AppUser).where(
                AppUser.tenant_id == principal.tenant.id, AppUser.email == body.user_email
            )
        ).scalar_one_or_none()
        if version is None or user is None:
            raise HTTPException(404, "agent version or user not found")
        try:
            tool_row = service.get_tool(s, body.tool)
            tool = ToolFacts(body.tool, tool_row.risk, dict(tool_row.context_map or {}))
        except service.NotFound:
            tool = ToolFacts(body.tool)
        agent_facts = AgentFacts(
            slug=agent.slug,
            status=agent.status.value,
            version=version.version,
            allowed_tools=frozenset(version.allowed_tools or []),
            allowed_projects=frozenset(version.allowed_projects or []),
            models=frozenset((version.config or {}).get("models", [])),
        )
        user_facts = UserFacts(
            email=user.email,
            roles=frozenset(user.roles or []),
            projects=frozenset(user.projects or []),
            disciplines=frozenset(user.disciplines or []),
            active=user.active,
        )
        context = {
            "project": body.project,
            "on_behalf_of": user.email,
            "run_id": "simulation",
            "delegated": body.delegated,
        } | PolicyEngine.derive_context(tool, body.arguments)
        schema, _ = read_policy_dir(settings.policy_dir)
        sources = {p.name: (p.kind, p.cedar) for p in service.active_policies(s, principal.tenant)}
        proposed_sources = dict(sources)
        for name, change in body.changes.items():
            if change.cedar.strip():
                proposed_sources[name] = (change.kind, change.cedar)
            else:
                proposed_sources.pop(name, None)
        try:
            current_engine = PolicyEngine.from_sources(schema, sources)
            proposed_engine = PolicyEngine.from_sources(schema, proposed_sources)
        except PolicyLoadError as exc:
            raise HTTPException(400, str(exc)) from exc

        def run(engine: PolicyEngine) -> SimulatedDecision:
            d = engine.decide_tool(agent_facts, user_facts, "invoke_tool", tool, context)
            role = (
                engine.approval_routing(d.policy_ids)["approver_role"]
                if d.effect.value == "require_approval"
                else None
            )
            return SimulatedDecision(
                decision=d.effect.value, policy_ids=list(d.policy_ids), approver_role=role
            )

        current, proposed = run(current_engine), run(proposed_engine)
        return SimulateOut(
            context={k: v for k, v in context.items() if k != "user"},
            current=current,
            proposed=proposed,
            changed=current != proposed,
        )

    # --- Users ------------------------------------------------------------------------

    @app.get("/v1/users", response_model=list[UserOut])
    def list_users(s: DB, principal: Admin) -> list[UserOut]:
        users = s.execute(
            select(AppUser).where(AppUser.tenant_id == principal.tenant.id).order_by(AppUser.email)
        ).scalars()
        return [_user_out(u, principal.tenant.slug) for u in users]

    @app.put("/v1/users", response_model=UserOut)
    def put_user(body: UserIn, s: DB, principal: Admin) -> UserOut:
        user = service.upsert_user(
            s,
            principal.tenant,
            email=body.email,
            display_name=body.display_name,
            roles=body.roles,
            projects=body.projects,
            disciplines=body.disciplines,
            active=body.active,
        )
        service.audit_human(
            s,
            tenant=principal.tenant.slug,
            actor=principal.email,
            action="user/update",
            resource=f"user:{body.email}",
            detail={"roles": user.roles, "projects": user.projects, "active": user.active},
        )
        return _user_out(user, principal.tenant.slug)

    # --- Policies ---------------------------------------------------------------------

    @app.get("/v1/policies", response_model=list[PolicyOut])
    def list_policies(s: DB, principal: CurrentPrincipal) -> list[PolicyOut]:
        return [_policy_out(p) for p in service.active_policies(s, principal.tenant)]

    @app.put("/v1/policies/{name:path}", response_model=PolicyOut)
    def put_policy(name: str, body: PolicyIn, s: DB, principal: Admin) -> PolicyOut:
        """Validated as a whole set against the schema; gateways pick it up within seconds."""
        try:
            policy = service.put_policy(
                s,
                principal.tenant,
                settings,
                name=name,
                kind=body.kind,
                cedar=body.cedar,
                author=principal.email,
            )
        except errors as exc:
            raise _err(exc) from exc
        service.audit_human(
            s,
            tenant=principal.tenant.slug,
            actor=principal.email,
            action="policy/update",
            resource=f"policy:{name}",
            detail={
                "version": policy.version,
                "active": policy.active,
                "cedar_sha256": audit.sha256_json(body.cedar),
            },
        )
        return _policy_out(policy)

    # --- Tools ------------------------------------------------------------------------

    # --- Projects and tool servers: the v1.0 workload API -----------------------------

    @app.get("/v1/projects", response_model=list[ProjectOut])
    def list_projects(s: DB, principal: CurrentPrincipal) -> list[ProjectOut]:
        visible = service.list_projects(s, principal.tenant)
        if "admin" not in principal.roles:
            visible = [p for p in visible if p.code in principal.projects]
        return [_project_out(p, principal.tenant.slug) for p in visible]

    @app.post("/v1/projects", response_model=ProjectOut)
    def put_project(body: ProjectIn, s: DB, principal: Admin) -> ProjectOut:
        project = service.get_or_create_project(s, principal.tenant, body.code, body.name)
        project.name = body.name
        project.classification = body.classification
        service.audit_human(
            s,
            tenant=principal.tenant.slug,
            actor=principal.email,
            action="project/upsert",
            resource=f"project:{body.code}",
            detail={"classification": body.classification},
        )
        return _project_out(project, principal.tenant.slug)

    @app.put("/v1/tool-servers/{name}", response_model=ToolServerOut)
    def put_tool_server(name: str, body: ToolServerIn, s: DB, principal: Admin) -> ToolServerOut:
        try:
            server, reset = service.register_tool_server(
                s,
                name,
                body.url,
                {t: spec.model_dump() for t, spec in body.tools.items()},
                enabled=body.enabled,
                reserved=service.RESERVED_SERVERS,
            )
        except errors as exc:
            raise _err(exc) from exc
        service.audit_human(
            s,
            tenant=principal.tenant.slug,
            actor=principal.email,
            action="tool-server/register",
            resource=f"tool-server:{name}",
            detail={
                "url": body.url,
                "tools": sorted(body.tools),
                "manifests_reset": reset,
            },
        )
        tools = s.execute(select(Tool).where(Tool.server_id == server.id).order_by(Tool.name))
        return ToolServerOut(
            name=server.name,
            url=server.url,
            enabled=server.enabled,
            tools=[_tool_out(t, server) for t in tools.scalars()],
            manifests_reset=reset,
        )

    @app.get("/v1/tools", response_model=list[ToolOut])
    def list_tools(s: DB, principal: CurrentPrincipal) -> list[ToolOut]:
        rows = s.execute(
            select(Tool, ToolServer)
            .join(ToolServer, ToolServer.id == Tool.server_id)
            .order_by(ToolServer.name, Tool.name)
        ).all()
        return [_tool_out(t, srv) for t, srv in rows]

    @app.post("/v1/tools/{server}/{tool}/approve-manifest", response_model=ToolOut)
    def approve_manifest(
        server: str, tool: str, body: ManifestApproveIn, s: DB, principal: Admin
    ) -> ToolOut:
        try:
            row = service.approve_manifest(s, f"{server}/{tool}", body.sha256)
        except errors as exc:
            raise _err(exc) from exc
        service.audit_human(
            s,
            tenant=principal.tenant.slug,
            actor=principal.email,
            action="tool/manifest-approve",
            resource=f"{server}/{tool}",
            detail={"approved_sha256": row.approved_sha256},
        )
        return _tool_out(row, row.server)

    # --- Approvals --------------------------------------------------------------------

    @app.get("/v1/approvals", response_model=list[ApprovalOut])
    def list_approvals(s: DB, principal: Approver, status: str = "pending") -> list[ApprovalOut]:
        rows = s.execute(
            select(Approval, Run)
            .join(Run, Run.id == Approval.run_id)
            .where(Run.tenant_id == principal.tenant.id, Approval.status == status)
            .order_by(Approval.created_at)
        ).all()
        return [
            _approval_out(a, r, s, principal)
            for a, r in rows
            if r.project_code in principal.projects or "admin" in principal.roles
        ]

    @app.post("/v1/approvals/{approval_id}/decide", response_model=ApprovalOut)
    async def decide(
        approval_id: uuid.UUID, body: ApprovalDecide, s: DB, principal: Approver
    ) -> ApprovalOut:
        try:
            approval, run = service.decide_approval(
                s, approval_id, approver=principal.user, approve=body.approve
            )
        except errors as exc:
            raise _err(exc) from exc
        service.audit_human(
            s,
            tenant=principal.tenant.slug,
            actor=principal.email,
            action="approval/decide",
            resource=approval.action,
            run_id=str(run.id),
            decision="allow" if body.approve else "deny",
            detail={
                "approval_id": str(approval.id),
                "status": approval.status,
                "args_sha256": approval.args_sha256,
            },
        )
        out = _approval_out(approval, run, s, principal)
        if run.workflow_id:
            # Commit first: the workflow re-issues the call as soon as it hears, and the
            # gateway must see the decision. A lost signal is caught by the workflow's
            # own check every minute.
            s.commit()
            try:
                client = await temporal()
                await client.get_workflow_handle(run.workflow_id).signal(
                    durable.APPROVAL_SIGNAL,
                    {
                        "approval_id": str(approval.id),
                        "approved": approval.status == "approved",
                        "approver": principal.email,
                    },
                )
            except Exception as exc:
                log.warning("approval signal to %s failed: %s", run.workflow_id, exc)
        return out

    # --- Audit ------------------------------------------------------------------------

    @app.get("/v1/notifications")
    def list_notifications(principal: CurrentPrincipal, limit: int = 50) -> list[dict[str, Any]]:
        """Notifications sent to you (admins: everyone in the tenant), newest first. Reads
        the outbox; with webhook delivery the chat channel is the record instead."""
        notes = [
            n
            for n in notify.read_outbox(settings)
            if n.get("tenant") == principal.tenant.slug
            and ("admin" in principal.roles or principal.email in n.get("to", []))
        ]
        return list(reversed(notes))[: max(1, min(limit, 200))]

    @app.get("/v1/audit", response_model=list[AuditOut])
    def list_audit(
        s: DB,
        principal: CurrentPrincipal,
        run_id: str | None = None,
        limit: Annotated[int, Query(le=500)] = 100,
    ) -> list[AuditOut]:
        q = (
            select(AuditEvent)
            .where(AuditEvent.tenant == principal.tenant.slug)
            .order_by(AuditEvent.seq.desc())
            .limit(limit)
        )
        if run_id:
            q = q.where(AuditEvent.run_id == run_id)
        return [
            AuditOut(
                seq=e.seq,
                id=e.id,
                occurred_at=e.occurred_at,
                agent=e.agent,
                on_behalf_of=e.on_behalf_of,
                action=e.action,
                resource=e.resource,
                decision=e.decision,
                policy_ids=e.policy_ids,
                run_id=e.run_id,
                detail=e.detail or {},
            )
            for e in s.execute(q).scalars()
        ]

    @app.get("/v1/audit/verify", response_model=VerifyOut)
    def verify(s: DB, principal: CurrentPrincipal) -> VerifyOut:
        r = audit.verify_chain(s)
        return VerifyOut(ok=r.ok, checked=r.checked, first_bad_seq=r.first_bad_seq, reason=r.reason)

    return app


def _user_out(u: AppUser, tenant: str) -> UserOut:
    return UserOut(
        tenant=tenant,
        email=u.email,
        display_name=u.display_name,
        roles=list(u.roles or []),
        projects=list(u.projects or []),
        disciplines=list(u.disciplines or []),
        active=u.active,
    )


def _policy_out(p: Any) -> PolicyOut:
    return PolicyOut(
        name=p.name,
        version=p.version,
        kind=p.kind,
        cedar=p.cedar,
        author=p.author,
        active=p.active,
    )


def _project_out(p: Project, tenant: str) -> ProjectOut:
    return ProjectOut(code=p.code, name=p.name, classification=p.classification, tenant=tenant)


def _tool_out(t: Tool, srv: ToolServer) -> ToolOut:
    if t.observed_sha256 is None:
        status = "unobserved"
    elif t.approved_sha256 is None:
        status = "unapproved"
    elif t.approved_sha256 == t.observed_sha256:
        status = "pinned"
    else:
        status = "drift"
    return ToolOut(
        name=f"{srv.name}/{t.name}",
        server=srv.name,
        url=srv.url,
        risk=t.risk,
        enabled=t.enabled and srv.enabled,
        approved_sha256=t.approved_sha256,
        observed_sha256=t.observed_sha256,
        pin_status=status,
    )


def _run_status(s: Session, run: Run) -> RunStatusOut:
    version = s.get(AgentVersion, run.agent_version_id)
    agent = s.get(Agent, version.agent_id) if version else None
    pending = s.execute(
        select(Approval.id).where(Approval.run_id == run.id, Approval.status == "pending")
    ).scalars()
    children = s.execute(
        select(Run.id).where(Run.parent_run_id == run.id).order_by(Run.created_at)
    ).scalars()
    return RunStatusOut(
        run_id=run.id,
        agent=agent.slug if agent else "?",
        agent_version=version.version if version else 0,
        project=run.project_code,
        on_behalf_of=run.on_behalf_of,
        status=run.status.value,
        budget_usd=float(run.budget_usd),
        spent_usd=float(run.spent_usd or 0),
        tokens_in=run.tokens_in or 0,
        tokens_out=run.tokens_out or 0,
        model_calls=run.model_calls or 0,
        parent_run_id=run.parent_run_id,
        scope_tools=run.scope_tools,
        objective=run.objective,
        workflow_id=run.workflow_id,
        result=run.result or {},
        pending_approvals=list(pending),
        children=list(children),
        created_at=run.created_at,
        finished_at=run.finished_at,
    )


def _approval_out(
    a: Approval, r: Run, s: Session | None = None, principal: Principal | None = None
) -> ApprovalOut:
    agent_slug = ""
    if s is not None:
        version = s.get(AgentVersion, r.agent_version_id)
        agent = s.get(Agent, version.agent_id) if version else None
        agent_slug = agent.slug if agent else ""
    return ApprovalOut(
        id=a.id,
        run_id=r.id,
        project=r.project_code,
        on_behalf_of=r.on_behalf_of,
        action=a.action,
        reason=a.reason,
        status=a.status,
        approver=a.approver,
        created_at=a.created_at,
        arguments=dict((a.request or {}).get("arguments") or {}),
        args_sha256=a.args_sha256,
        expires_at=a.expires_at,
        agent=agent_slug,
        approver_role=str((a.request or {}).get("approver_role") or "approver"),
        escalate_to=str((a.request or {}).get("escalate_to") or "admin"),
        escalated=bool((a.request or {}).get("escalated")),
        reminders=int((a.request or {}).get("reminders") or 0),
        can_decide=principal is not None
        and a.status == "pending"
        and bool(service.approval_deciders(a) & set(principal.roles))
        and principal.email.lower() != r.on_behalf_of.lower(),
    )
