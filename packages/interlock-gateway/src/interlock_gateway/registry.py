"""What the gateway knows about callers, tools and policies, loaded from the registry.

The run token proves identity; the registry adds what may have changed since the token
was issued (kill switch, retired versions, cancelled runs, a user who left the project).
Caller lookups go to the database on every call. The tool catalogue and policy sets are
cached and refreshed every few seconds, so a change made in the control plane reaches
every gateway replica without a restart (ADR 0013, ADR 0002). A call is never decided
with a copy older than its run token: whatever was registered before a run started is
always in force for it.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from interlock_core.db import session_scope
from interlock_core.models import (
    Agent,
    AgentVersion,
    AppUser,
    Policy,
    Run,
    RunStatus,
    Tenant,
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
from interlock_core.tokens import RunClaims

log = logging.getLogger("interlock.gateway.registry")


class RegistryError(Exception):
    """The caller is authenticated but not allowed to act right now."""


@dataclass(frozen=True)
class CallerContext:
    claims: RunClaims
    agent: AgentFacts
    user: UserFacts
    budget_usd: Decimal
    spent_usd: Decimal

    @property
    def delegated(self) -> bool:
        return self.claims.parent_run_id is not None


def load_caller(session: Session, claims: RunClaims) -> CallerContext:
    try:
        agent_id = uuid.UUID(claims.agent_id)
        run_id = uuid.UUID(claims.run_id)
    except ValueError as exc:
        raise RegistryError("malformed identifiers in token") from exc

    row = session.execute(
        select(Agent, AgentVersion, Tenant)
        .join(AgentVersion, AgentVersion.agent_id == Agent.id)
        .join(Tenant, Tenant.id == Agent.tenant_id)
        .where(Agent.id == agent_id, AgentVersion.version == claims.agent_version)
    ).first()
    if row is None:
        raise RegistryError("unknown agent or agent version")
    agent, version, tenant = row
    if tenant.slug != claims.tenant:
        raise RegistryError("token tenant does not match the agent's tenant")

    run = session.get(Run, run_id)
    if run is None or run.agent_version_id != version.id:
        raise RegistryError("run does not belong to this agent version")
    if run.status not in (RunStatus.running, RunStatus.waiting_approval):
        raise RegistryError(f"run is {run.status.value}")
    if run.project_code != claims.project or run.on_behalf_of != claims.on_behalf_of:
        raise RegistryError("token does not match the run it names")
    if str(run.parent_run_id or "") != (claims.parent_run_id or ""):
        raise RegistryError("token delegation chain does not match the run")

    tools = frozenset(version.allowed_tools or [])
    # A delegated token can only narrow what the agent version allows, never widen it.
    if claims.scope_tools is not None:
        tools &= claims.scope_tools
    if run.scope_tools is not None:
        tools &= frozenset(run.scope_tools)
    config = version.config or {}
    models = frozenset(config.get("models") or ([version.model] if version.model else []))

    user_row = session.execute(
        select(AppUser).where(AppUser.tenant_id == tenant.id, AppUser.email == claims.on_behalf_of)
    ).scalar_one_or_none()
    if user_row is None:
        # Unknown humans get no projects and are inactive: every policy that checks the
        # user then denies. Fail closed rather than refuse here, so the denial is audited.
        user = UserFacts(email=claims.on_behalf_of, active=False)
    else:
        user = UserFacts(
            email=user_row.email,
            roles=frozenset(user_row.roles or []),
            projects=frozenset(user_row.projects or []),
            disciplines=frozenset(user_row.disciplines or []),
            active=bool(user_row.active),
        )

    facts = AgentFacts(
        slug=agent.slug,
        status=agent.status.value,
        version=version.version,
        allowed_tools=tools,
        allowed_projects=frozenset(version.allowed_projects or []),
        models=models,
    )
    return CallerContext(
        claims=claims,
        agent=facts,
        user=user,
        budget_usd=Decimal(str(run.budget_usd)),
        spent_usd=Decimal(str(run.spent_usd or 0)),
    )


# --- Tool catalogue -------------------------------------------------------------------


@dataclass(frozen=True)
class ToolRecord:
    facts: ToolFacts
    enabled: bool
    approved_sha256: str | None


@dataclass
class Catalog:
    servers: dict[str, str] = field(default_factory=dict)  # name -> url (enabled only)
    tools: dict[str, ToolRecord] = field(default_factory=dict)  # "server/tool" -> record


def load_catalog(session: Session) -> Catalog:
    cat = Catalog()
    for server in session.execute(select(ToolServer)).scalars():
        if not server.enabled:
            continue
        cat.servers[server.name] = server.url
        for tool in server.tools:
            name = f"{server.name}/{tool.name}"
            cat.tools[name] = ToolRecord(
                facts=ToolFacts(name=name, risk=tool.risk, context_map=dict(tool.context_map)),
                enabled=tool.enabled,
                approved_sha256=tool.approved_sha256,
            )
    return cat


class CatalogCache:
    """The tool catalogue, reloaded every ``refresh_seconds``, and sooner when a caller's
    run token is newer than the copy held: whatever was registered before a token was
    issued is visible to every call made with it (see ``fresh_for``)."""

    def __init__(self, sessions: sessionmaker[Session], refresh_seconds: float) -> None:
        self._sessions = sessions
        self._refresh = refresh_seconds
        self._catalog: Catalog | None = None
        self._loaded = 0.0
        self._loaded_wall = 0.0
        self._lock = threading.Lock()

    def get(self, fresh_after: float = 0.0) -> Catalog:
        """The catalogue, loaded no earlier than ``fresh_after`` (a Unix time)."""
        with self._lock:
            if (
                self._catalog is None
                or time.monotonic() - self._loaded > self._refresh
                or self._loaded_wall < fresh_after
            ):
                with session_scope(self._sessions) as s:
                    self._catalog = load_catalog(s)
                self._loaded = time.monotonic()
                self._loaded_wall = time.time()
            return self._catalog

    def invalidate(self) -> None:
        with self._lock:
            self._catalog = None


def fresh_for(issued_at: int) -> float:
    """The load time a cache must reach before deciding a call made with a token issued at
    ``issued_at``. The claim is in whole seconds, so anything loaded during that second
    may predate the token and is reloaded too."""
    return float(issued_at + 1) if issued_at else 0.0


# --- Policy sets ----------------------------------------------------------------------


class PolicyStore:
    """Per-tenant Cedar engines built from the ``policy`` table, hot-reloaded.

    The schema always comes from the policy directory (it changes with code). If a tenant
    has no policies in the database yet, the files in the policy directory are used. If a
    new policy set fails to load, the last good engine stays in force and the error is
    logged: a bad edit can never open the gate, and never takes the gateway down.
    """

    def __init__(
        self, sessions: sessionmaker[Session], policy_dir: str, reload_seconds: float
    ) -> None:
        self._sessions = sessions
        self._reload = reload_seconds
        self.schema, file_policies = read_policy_dir(policy_dir)
        self._file_engine = PolicyEngine.from_sources(self.schema, file_policies)
        self._engines: dict[str, tuple[str, PolicyEngine]] = {}
        self._checked: dict[str, float] = {}
        self._checked_wall: dict[str, float] = {}
        self._lock = threading.Lock()

    def engine_for(self, tenant: str, fresh_after: float = 0.0) -> PolicyEngine:
        """The tenant's engine, checked against the database no earlier than
        ``fresh_after`` (a Unix time; see ``fresh_for``)."""
        with self._lock:
            now = time.monotonic()
            cached = self._engines.get(tenant)
            if (
                cached
                and now - self._checked.get(tenant, 0.0) < self._reload
                and self._checked_wall.get(tenant, 0.0) >= fresh_after
            ):
                return cached[1]
            self._checked[tenant] = now
            self._checked_wall[tenant] = time.time()
            with session_scope(self._sessions) as s:
                rows = s.execute(
                    select(Policy.name, Policy.version, Policy.kind, Policy.cedar)
                    .join(Tenant, Tenant.id == Policy.tenant_id)
                    .where(Tenant.slug == tenant, Policy.active.is_(True))
                    .order_by(Policy.name)
                ).all()
            if not rows:
                return self._file_engine
            fingerprint = hashlib.sha256(
                "|".join(f"{r.name}@{r.version}" for r in rows).encode()
            ).hexdigest()
            if cached and cached[0] == fingerprint:
                return cached[1]
            try:
                engine = PolicyEngine.from_sources(
                    self.schema, {r.name: (r.kind, r.cedar) for r in rows}
                )
            except PolicyLoadError as exc:
                log.error("policy reload for %s failed, keeping last good set: %s", tenant, exc)
                return cached[1] if cached else self._file_engine
            log.info("loaded %d policies for tenant %s (%s)", len(rows), tenant, fingerprint[:12])
            self._engines[tenant] = (fingerprint, engine)
            return engine

    def fingerprint(self, tenant: str) -> str | None:
        cached = self._engines.get(tenant)
        return cached[0] if cached else None
