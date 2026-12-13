"""Registry operations shared by the API, the seed command and the admin CLI."""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from interlock_core import audit, notify
from interlock_core.config import Settings
from interlock_core.keys import JwksVerifierKeys, active_key, jwks, signer
from interlock_core.models import (
    Agent,
    AgentStatus,
    AgentVersion,
    Approval,
    AppUser,
    Policy,
    Project,
    Run,
    RunStatus,
    Tenant,
    Tool,
    ToolServer,
)
from interlock_core.policy import (
    PolicyEngine,
    PolicyLoadError,
    read_policy_dir,
    validate_context_map,
)
from interlock_core.tokens import RunClaims, TokenError, issue_run_token, verify_run_token

MAX_DELEGATION_DEPTH = 2


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class Forbidden(Exception):
    pass


class Invalid(Exception):
    pass


# --- Tenancy --------------------------------------------------------------------------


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


# --- Users (ADR 0014) -----------------------------------------------------------------


def upsert_user(
    s: Session,
    tenant: Tenant,
    *,
    email: str,
    display_name: str = "",
    roles: list[str],
    projects: list[str],
    disciplines: list[str] | None = None,
    active: bool = True,
) -> AppUser:
    user = s.execute(
        select(AppUser).where(AppUser.tenant_id == tenant.id, AppUser.email == email)
    ).scalar_one_or_none()
    if user is None:
        user = AppUser(id=uuid.uuid4(), tenant_id=tenant.id, email=email)
        s.add(user)
    user.display_name = display_name or user.display_name or email
    user.roles = sorted(set(roles))
    user.projects = sorted(set(projects))
    user.disciplines = sorted(set(disciplines or []))
    user.active = active
    s.flush()
    return user


def find_user(s: Session, email: str) -> tuple[AppUser, Tenant] | None:
    row = s.execute(
        select(AppUser, Tenant)
        .join(Tenant, Tenant.id == AppUser.tenant_id)
        .where(func.lower(AppUser.email) == email.lower())
    ).first()
    return (row[0], row[1]) if row else None


# --- Agents ---------------------------------------------------------------------------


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


def latest_version(s: Session, agent: Agent) -> AgentVersion | None:
    return s.execute(
        select(AgentVersion)
        .where(AgentVersion.agent_id == agent.id)
        .order_by(AgentVersion.version.desc())
        .limit(1)
    ).scalar_one_or_none()


def add_version(
    s: Session,
    agent: Agent,
    *,
    model: str,
    allowed_tools: list[str],
    allowed_projects: list[str],
    config: dict[str, Any] | None = None,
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
        config=config or {},
    )
    s.add(version)
    s.flush()
    return version


def set_agent_status(s: Session, agent: Agent, status: AgentStatus) -> None:
    agent.status = status
    s.flush()


# --- Runs and tokens (ADR 0005) -------------------------------------------------------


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
    parent_run_id: uuid.UUID | None = None,
    scope_tools: list[str] | None = None,
    ttl_seconds: int | None = None,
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
        parent_run_id=parent_run_id,
        scope_tools=sorted(scope_tools) if scope_tools is not None else None,
    )
    s.add(run)
    s.flush()
    token = issue_run_token(
        settings,
        signer(s, settings),
        agent_id=str(agent.id),
        agent_slug=agent.slug,
        agent_version=av.version,
        tenant=tenant.slug,
        run_id=str(run.id),
        project=project,
        on_behalf_of=on_behalf_of,
        ttl_seconds=ttl_seconds,
        scope_tools=scope_tools,
        parent_run_id=str(parent_run_id) if parent_run_id else None,
    )
    return run, token


def finish_run(s: Session, run: Run, status: RunStatus) -> None:
    if status not in (RunStatus.succeeded, RunStatus.failed, RunStatus.cancelled):
        raise Invalid("a run can only be finished as succeeded, failed or cancelled")
    run.status = status
    run.finished_at = datetime.now(UTC)
    # Cancelling or finishing a run also ends every sub-run it delegated to.
    for child in s.execute(select(Run).where(Run.parent_run_id == run.id)).scalars():
        if child.status in (RunStatus.running, RunStatus.waiting_approval):
            finish_run(
                s,
                child,
                RunStatus.cancelled if status is not RunStatus.succeeded else RunStatus.succeeded,
            )
    s.flush()


ACTIVE_RUN_STATUSES = (RunStatus.running, RunStatus.waiting_approval)


def issue_token_for_run(s: Session, settings: Settings, run: Run) -> tuple[str, int]:
    """A fresh short-lived token for a durable run, minted when a worker needs one.

    Nothing long-lived sits in workflow history: workers ask for a token per step, and
    the answer is no once the run is over or its agent is suspended (kill switch).
    """
    if run.status not in ACTIVE_RUN_STATUSES:
        raise Conflict(f"run is {run.status.value}")
    av = s.get(AgentVersion, run.agent_version_id)
    agent = s.get(Agent, av.agent_id) if av else None
    if av is None or agent is None:
        raise NotFound("agent not found")
    if agent.status is not AgentStatus.active:
        raise Conflict(f"agent is {agent.status.value}")
    ttl = settings.token_ttl_seconds
    token = issue_run_token(
        settings,
        signer(s, settings),
        agent_id=str(agent.id),
        agent_slug=agent.slug,
        agent_version=av.version,
        tenant=tenant_slug(s, run.tenant_id),
        run_id=str(run.id),
        project=run.project_code,
        on_behalf_of=run.on_behalf_of,
        ttl_seconds=ttl,
        scope_tools=run.scope_tools,
        parent_run_id=str(run.parent_run_id) if run.parent_run_id else None,
    )
    return token, ttl


def set_run_status(s: Session, run: Run, status: RunStatus) -> None:
    """Running <-> waiting for a human. Terminal runs stay terminal."""
    if status not in ACTIVE_RUN_STATUSES:
        raise Invalid("only running or waiting_approval")
    if run.status not in ACTIVE_RUN_STATUSES:
        raise Conflict(f"run is {run.status.value}")
    run.status = status
    s.flush()


def complete_run(s: Session, run: Run, status: RunStatus, result: dict[str, Any]) -> bool:
    """Record a durable run's outcome. Returns False if the run had already ended
    (for example, cancelled by the kill switch); the result is still kept."""
    run.result = result
    if run.status not in ACTIVE_RUN_STATUSES:
        s.flush()
        return False
    finish_run(s, run, status)
    return True


def active_runs_of(s: Session, agent: Agent) -> list[Run]:
    versions = select(AgentVersion.id).where(AgentVersion.agent_id == agent.id)
    q = select(Run).where(Run.agent_version_id.in_(versions), Run.status.in_(ACTIVE_RUN_STATUSES))
    return list(s.execute(q).scalars())


def verify_local_token(s: Session, settings: Settings, token: str) -> RunClaims:
    keys = JwksVerifierKeys(static=jwks(s, settings))
    try:
        return verify_run_token(settings, keys, token)
    except TokenError as exc:
        raise Forbidden(f"invalid subject token: {exc}") from exc


def _delegation_depth(s: Session, run: Run) -> int:
    depth, current = 0, run
    while current.parent_run_id is not None and depth <= MAX_DELEGATION_DEPTH:
        parent = s.get(Run, current.parent_run_id)
        if parent is None:
            break
        depth, current = depth + 1, parent
    return depth


def exchange_token(
    s: Session,
    settings: Settings,
    *,
    subject_token: str,
    audience: str,
    scope: list[str],
    objective: str,
    budget_usd: float | None = None,
) -> tuple[Run, str, int]:
    """RFC 8693-style token exchange: a running agent obtains a narrower token for a
    sub-agent. The child can only ever have a subset of the parent's effective tools,
    the same project, the same human, a smaller budget and a shorter life (ASI03, ASI07).
    """
    claims = verify_local_token(s, settings, subject_token)
    parent = s.get(Run, uuid.UUID(claims.run_id))
    if parent is None or parent.status is not RunStatus.running:
        raise Forbidden("parent run is not running")
    parent_version = s.get(AgentVersion, parent.agent_version_id)
    if parent_version is None:
        raise NotFound("parent agent version not found")
    tenant = get_tenant(s, claims.tenant)
    parent_tools = set(parent_version.allowed_tools or [])
    if claims.scope_tools is not None:
        parent_tools &= set(claims.scope_tools)
    ttl = min(settings.token_ttl_seconds, claims.expires_at - int(time.time()))
    if ttl <= 0:
        raise Forbidden("subject token has expired")
    return delegate_run(
        s,
        settings,
        tenant=tenant,
        parent=parent,
        parent_tools=parent_tools,
        audience=audience,
        scope=scope,
        objective=objective,
        budget_usd=budget_usd,
        ttl=ttl,
    )


def delegate_run(
    s: Session,
    settings: Settings,
    *,
    tenant: Tenant,
    parent: Run,
    parent_tools: set[str],
    audience: str,
    scope: list[str],
    objective: str,
    budget_usd: float | None,
    ttl: int,
) -> tuple[Run, str, int]:
    """Create a sub-run for ``audience``. Shared by token exchange (in-process agents) and
    by durable coordinators (the worker asks on the parent run's behalf). The rules are
    the same either way: allow-listed child, same project and human, a subset of tools,
    a smaller budget, bounded depth."""
    parent_version = s.get(AgentVersion, parent.agent_version_id)
    parent_agent = s.get(Agent, parent_version.agent_id) if parent_version else None
    if parent_version is None or parent_agent is None:
        raise NotFound("parent agent version not found")
    if parent.status is not RunStatus.running:
        raise Forbidden("parent run is not running")
    if parent_agent.status is not AgentStatus.active:
        raise Forbidden("parent agent is not active")
    if audience not in (parent_version.config or {}).get("may_delegate_to", []):
        raise Forbidden(f"agent {parent_agent.slug!r} may not delegate to {audience!r}")
    if _delegation_depth(s, parent) + 1 > MAX_DELEGATION_DEPTH:
        raise Forbidden("delegation chain too deep")
    child = get_agent(s, tenant, audience)
    child_version = latest_version(s, child)
    if child_version is None:
        raise NotFound("child agent has no version")
    if parent.project_code not in (child_version.allowed_projects or []):
        raise Forbidden(f"agent {audience!r} is not allowed on project {parent.project_code}")

    tools = set(parent_tools)
    if parent.scope_tools is not None:
        tools &= set(parent.scope_tools)
    allowed = tools & set(child_version.allowed_tools or [])
    requested = set(scope) if scope else allowed
    if not requested or not requested <= allowed:
        raise Invalid(
            "invalid_scope: requested tools must be a subset of both the parent's tools "
            f"and the child's tools ({sorted(allowed)})"
        )

    remaining = Decimal(str(parent.budget_usd)) - Decimal(str(parent.spent_usd or 0))
    if remaining <= 0:
        raise Forbidden("parent run budget is exhausted")
    budget = min(Decimal(str(budget_usd if budget_usd is not None else 0.25)), remaining)

    run, token = start_run(
        s,
        settings,
        tenant=tenant,
        agent=child,
        version=child_version.version,
        project=parent.project_code,
        on_behalf_of=parent.on_behalf_of,
        objective=objective,
        budget_usd=float(budget),
        parent_run_id=parent.id,
        scope_tools=sorted(requested),
        ttl_seconds=ttl,
    )
    return run, token, ttl


# --- Tool registry (ADR 0013) ---------------------------------------------------------


def seed_tools(s: Session, servers: dict[str, str], catalogue_path: Path) -> None:
    catalogue: dict[str, Any] = json.loads(catalogue_path.read_text())["tools"]
    by_name: dict[str, ToolServer] = {}
    for name, url in servers.items():
        server = s.execute(select(ToolServer).where(ToolServer.name == name)).scalar_one_or_none()
        if server is None:
            server = ToolServer(id=uuid.uuid4(), name=name, url=url, enabled=True)
            s.add(server)
        server.url = url
        by_name[name] = server
    s.flush()
    for full_name, meta in catalogue.items():
        server_name, _, tool_name = full_name.partition("/")
        srv = by_name.get(server_name)
        if srv is None:
            continue
        tool = s.execute(
            select(Tool).where(Tool.server_id == srv.id, Tool.name == tool_name)
        ).scalar_one_or_none()
        if tool is None:
            tool = Tool(id=uuid.uuid4(), server_id=srv.id, name=tool_name, enabled=True)
            s.add(tool)
        tool.risk = meta.get("risk", "read")
        tool.context_map = meta.get("context", {})
    s.flush()


# Servers that live inside the gateway and cannot be re-pointed through the API.
RESERVED_SERVERS = frozenset({"memory"})


def register_tool_server(
    s: Session,
    name: str,
    url: str,
    tools: dict[str, dict[str, Any]],
    enabled: bool = True,
    reserved: frozenset[str] = frozenset(),
) -> tuple[ToolServer, bool]:
    """Create or update a tool server and the tools it may expose (v1.0 workload API).

    Moving a server to a new URL clears every approved manifest on it: a different
    endpoint is a different supply chain and must be re-approved (ADR 0013). A tool left
    out of ``tools`` is disabled, not deleted, so its audit history keeps its meaning.
    Returns the server and whether manifests were reset."""
    if name in reserved or not re.fullmatch(r"[a-z][a-z0-9-]{1,62}", name):
        raise Invalid(f"tool server name {name!r} is reserved or invalid")
    if not tools:
        raise Invalid("a tool server needs at least one tool")
    problems = []
    for tool_name, spec in tools.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,127}", tool_name):
            problems.append(f"{tool_name!r}: invalid tool name")
        problems += [f"{tool_name}: {p}" for p in validate_context_map(spec.get("context", {}))]
    if problems:
        raise Invalid("; ".join(problems))
    server = s.execute(select(ToolServer).where(ToolServer.name == name)).scalar_one_or_none()
    reset = False
    if server is None:
        server = ToolServer(id=uuid.uuid4(), name=name, url=url, enabled=enabled)
        s.add(server)
        s.flush()
    elif server.url != url:
        reset = True
    server.url = url
    server.enabled = enabled
    existing = {
        t.name: t for t in s.execute(select(Tool).where(Tool.server_id == server.id)).scalars()
    }
    for tool_name, spec in tools.items():
        tool = existing.get(tool_name)
        if tool is None:
            tool = Tool(id=uuid.uuid4(), server_id=server.id, name=tool_name)
            s.add(tool)
        tool.enabled = True
        tool.risk = spec.get("risk", "read")
        tool.context_map = dict(spec.get("context", {}))
        if reset:
            tool.approved_sha256 = None
            tool.observed_sha256 = None
    for tool_name, tool in existing.items():
        if tool_name not in tools:
            tool.enabled = False
    s.flush()
    return server, reset


def list_projects(s: Session, tenant: Tenant) -> list[Project]:
    return list(
        s.execute(
            select(Project).where(Project.tenant_id == tenant.id).order_by(Project.code)
        ).scalars()
    )


def get_tool(s: Session, full_name: str) -> Tool:
    server_name, _, tool_name = full_name.partition("/")
    tool = s.execute(
        select(Tool)
        .join(ToolServer, ToolServer.id == Tool.server_id)
        .where(ToolServer.name == server_name, Tool.name == tool_name)
    ).scalar_one_or_none()
    if tool is None:
        raise NotFound(f"tool {full_name!r} not registered")
    return tool


def approve_manifest(s: Session, full_name: str, sha256: str | None = None) -> Tool:
    tool = get_tool(s, full_name)
    target = sha256 or tool.observed_sha256
    if not target:
        raise Invalid("no observed manifest to approve yet; list the tool through the gateway")
    tool.approved_sha256 = target
    s.flush()
    return tool


# --- Policies (ADR 0002) --------------------------------------------------------------


def active_policies(s: Session, tenant: Tenant) -> list[Policy]:
    return list(
        s.execute(
            select(Policy)
            .where(Policy.tenant_id == tenant.id, Policy.active.is_(True))
            .order_by(Policy.name)
        ).scalars()
    )


def seed_policies(s: Session, tenant: Tenant, policy_dir: str, author: str) -> int:
    """Copy policy files whose names the table has never seen. After that, the table is the
    source of truth: edits go through ``PUT /v1/policies/{name}`` and are versioned."""
    known = set(s.execute(select(Policy.name).where(Policy.tenant_id == tenant.id)).scalars())
    _, files = read_policy_dir(policy_dir)
    added = 0
    for name, (kind, cedar) in files.items():
        if name in known:
            continue
        s.add(
            Policy(
                id=uuid.uuid4(),
                tenant_id=tenant.id,
                name=name,
                version=1,
                kind=kind,
                cedar=cedar,
                author=author,
                active=True,
            )
        )
        added += 1
    s.flush()
    return added


def put_policy(
    s: Session,
    tenant: Tenant,
    settings: Settings,
    *,
    name: str,
    kind: str,
    cedar: str,
    author: str,
) -> Policy:
    """Create a new version of a policy. The *whole* resulting set must load and validate
    against the schema, or nothing changes. Removing the last guard policy is refused."""
    if kind not in ("guard", "approval"):
        raise Invalid("kind must be 'guard' or 'approval'")
    current = {p.name: p for p in active_policies(s, tenant)}
    sources = {n: (p.kind, p.cedar) for n, p in current.items()}
    if cedar.strip():
        sources[name] = (kind, cedar)
    else:
        sources.pop(name, None)  # empty text retires the policy
    schema, _ = read_policy_dir(settings.policy_dir)
    try:
        PolicyEngine.from_sources(schema, sources)
    except PolicyLoadError as exc:
        raise Invalid(str(exc)) from exc
    previous = current.get(name)
    version = 1
    if previous is not None:
        previous.active = False
        version = previous.version + 1
    else:
        latest = s.execute(
            select(func.max(Policy.version)).where(
                Policy.tenant_id == tenant.id, Policy.name == name
            )
        ).scalar_one()
        version = (latest or 0) + 1
    policy = Policy(
        id=uuid.uuid4(),
        tenant_id=tenant.id,
        name=name,
        version=version,
        kind=kind,
        cedar=cedar,
        author=author,
        active=bool(cedar.strip()),
    )
    s.add(policy)
    s.flush()
    return policy


# --- Approvals (ADR 0004) -------------------------------------------------------------


def decide_approval(
    s: Session, approval_id: uuid.UUID, *, approver: AppUser, approve: bool
) -> tuple[Approval, Run]:
    approval = s.get(Approval, approval_id)
    if approval is None:
        raise NotFound("approval not found")
    run = s.get(Run, approval.run_id)
    if run is None:
        raise NotFound("run not found")
    if approval.status == "pending" and approval.expires_at is not None:
        expires = approval.expires_at
        if expires.tzinfo is None:  # SQLite returns naive datetimes
            expires = expires.replace(tzinfo=UTC)
        if expires <= datetime.now(UTC):
            approval.status = "expired"
            s.flush()
    if approval.status != "pending":
        raise Conflict(f"approval is already {approval.status}")
    allowed = approval_deciders(approval)
    if not allowed & set(approver.roles or []):
        raise Forbidden(f"delegation of authority: this approval needs one of {sorted(allowed)}")
    if run.project_code not in (approver.projects or []):
        raise Forbidden("approver is not on this project")
    if approver.email.lower() == run.on_behalf_of.lower():
        # Separation of duties: the person an agent acts for cannot approve its actions.
        raise Forbidden("separation of duties: you cannot approve an action taken for you")
    approval.status = "approved" if approve else "rejected"
    approval.approver = approver.email
    approval.decided_at = datetime.now(UTC)
    s.flush()
    return approval, run


def approval_deciders(approval: Approval) -> set[str]:
    """Roles that may decide this approval (ADR 0016). Plain approvals: an approver or an
    admin. Delegation-of-authority approvals: the named role, plus the escalation role
    once escalated."""
    return notify.approval_deciders(approval.request or {})


def follow_up_approval(s: Session, approval: Approval, step: str) -> dict[str, Any] | None:
    """Reminder or escalation for a pending approval. Returns what changed, or None if the
    approval is no longer pending (nothing to do)."""
    if approval.status != "pending":
        return None
    request = dict(approval.request or {})
    role = str(request.get("approver_role") or "approver")
    if step == "remind":
        request["reminders"] = int(request.get("reminders") or 0) + 1
        change = {"to_role": role, "reminders": request["reminders"]}
    elif step == "escalate":
        if request.get("escalated"):
            return {"already": True}
        request["escalated"] = True
        change = {"from_role": role, "to_role": str(request.get("escalate_to") or "admin")}
    else:
        raise Invalid("step must be remind or escalate")
    approval.request = request
    s.flush()
    return change


# --- Audit for human actions ----------------------------------------------------------


def audit_human(
    s: Session,
    *,
    tenant: str,
    actor: str,
    action: str,
    resource: str,
    decision: str = "allow",
    run_id: str | None = None,
    detail: dict[str, Any] | None = None,
) -> str:
    event = audit.append(
        s,
        audit.AuditRecord(
            tenant=tenant,
            run_id=run_id,
            agent=f"user:{actor}",
            agent_version=None,
            on_behalf_of=actor,
            action=action,
            resource=resource,
            decision=decision,
            policy_ids=(),
            detail=detail,
        ),
    )
    return str(event.id)


def get_or_create_signing_key(s: Session) -> None:
    active_key(s)


def tenant_slug(s: Session, tenant_id: uuid.UUID) -> str:
    tenant = s.get(Tenant, tenant_id)
    if tenant is None:
        raise NotFound("tenant not found")
    return tenant.slug
