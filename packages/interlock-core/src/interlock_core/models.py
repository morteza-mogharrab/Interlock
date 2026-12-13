"""Core data model. See docs/data-model.md for the reasoning behind each table.

Portable across PostgreSQL (production) and SQLite (fast unit tests). PostgreSQL-only
features such as pgvector embeddings arrive in later migrations (Phase 3).
"""

from __future__ import annotations

import enum
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

JSONType = JSON().with_variant(JSONB(), "postgresql")
# SQLite only auto-increments INTEGER PRIMARY KEY, so use BigInteger only on PostgreSQL.
BigIntPK = BigInteger().with_variant(Integer(), "sqlite")


def utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    type_annotation_map = {dict[str, Any]: JSONType, list[Any]: JSONType}


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# --- Tenancy -----------------------------------------------------------------------


class Tenant(TimestampMixin, Base):
    __tablename__ = "tenant"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    name: Mapped[str] = mapped_column(String(200))


class Project(TimestampMixin, Base):
    __tablename__ = "project"
    __table_args__ = (UniqueConstraint("tenant_id", "code"),)
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenant.id"))
    code: Mapped[str] = mapped_column(String(64))  # e.g. "AURORA"
    name: Mapped[str] = mapped_column(String(200))
    classification: Mapped[str] = mapped_column(String(32), default="internal")


class AppUser(TimestampMixin, Base):
    """A human who can start runs and approve actions. Synced from OIDC claims (ADR 0014)."""

    __tablename__ = "app_user"
    __table_args__ = (UniqueConstraint("tenant_id", "email"),)
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenant.id"))
    email: Mapped[str] = mapped_column(String(200))
    display_name: Mapped[str] = mapped_column(String(200), default="")
    roles: Mapped[list[Any]] = mapped_column(default=list)  # admin | operator | approver | viewer
    projects: Mapped[list[Any]] = mapped_column(default=list)  # project codes
    disciplines: Mapped[list[Any]] = mapped_column(default=list)  # e.g. project_controls
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class SigningKey(TimestampMixin, Base):
    """RS256 keys for run tokens when INTERLOCK_SIGNING_BACKEND=db. With the kms backend
    the private keys live in AWS KMS and this table stays empty (ADR 0022)."""

    __tablename__ = "signing_key"
    kid: Mapped[str] = mapped_column(String(64), primary_key=True)
    private_pem: Mapped[str] = mapped_column(Text)
    public_jwk: Mapped[dict[str, Any]] = mapped_column(default=dict)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


# --- Agents ------------------------------------------------------------------------


class AgentStatus(enum.StrEnum):
    active = "active"
    suspended = "suspended"  # kill switch: gateway refuses every call
    retired = "retired"


class Agent(TimestampMixin, Base):
    """A registered agent principal. Owners are accountable; sponsors approve its scope."""

    __tablename__ = "agent"
    __table_args__ = (UniqueConstraint("tenant_id", "slug"),)
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenant.id"))
    slug: Mapped[str] = mapped_column(String(64))
    display_name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    owner: Mapped[str] = mapped_column(String(200))
    sponsor: Mapped[str] = mapped_column(String(200))
    status: Mapped[AgentStatus] = mapped_column(
        Enum(AgentStatus, name="agent_status"), default=AgentStatus.active
    )
    versions: Mapped[list[AgentVersion]] = relationship(
        back_populates="agent", order_by="AgentVersion.version"
    )


class AgentVersion(TimestampMixin, Base):
    """An immutable, reviewable definition of what an agent may do."""

    __tablename__ = "agent_version"
    __table_args__ = (UniqueConstraint("agent_id", "version"),)
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent.id"))
    version: Mapped[int] = mapped_column(Integer)
    model: Mapped[str] = mapped_column(String(100), default="")
    allowed_tools: Mapped[list[Any]] = mapped_column(default=list)  # ["documents/search", ...]
    allowed_projects: Mapped[list[Any]] = mapped_column(default=list)  # ["AURORA"]
    config: Mapped[dict[str, Any]] = mapped_column(default=dict)
    agent: Mapped[Agent] = relationship(back_populates="versions")


# --- Work --------------------------------------------------------------------------


class RunStatus(enum.StrEnum):
    queued = "queued"
    running = "running"
    waiting_approval = "waiting_approval"
    succeeded = "succeeded"
    failed = "failed"
    cancelled = "cancelled"


class Run(TimestampMixin, Base):
    """One execution of an objective by an agent on behalf of a human."""

    __tablename__ = "run"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenant.id"))
    agent_version_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_version.id"))
    project_code: Mapped[str] = mapped_column(String(64))
    on_behalf_of: Mapped[str] = mapped_column(String(200))
    objective: Mapped[str] = mapped_column(Text)
    status: Mapped[RunStatus] = mapped_column(
        Enum(RunStatus, name="run_status"), default=RunStatus.running
    )
    budget_usd: Mapped[float] = mapped_column(Numeric(12, 6), default=1.0)
    spent_usd: Mapped[float] = mapped_column(Numeric(12, 6), default=0)
    # Money held for in-flight model calls (ADR 0012): spent + reserved never exceeds budget.
    reserved_usd: Mapped[float] = mapped_column(Numeric(12, 6), default=0)
    tokens_in: Mapped[int] = mapped_column(Integer, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, default=0)
    model_calls: Mapped[int] = mapped_column(Integer, default=0)
    parent_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("run.id"), nullable=True)
    # Sub-runs created by token exchange may only use a subset of the parent's tools.
    scope_tools: Mapped[list[Any] | None] = mapped_column(JSONType, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Durable runs (ADR 0006) execute as a Temporal workflow with this id.
    workflow_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    result: Mapped[dict[str, Any]] = mapped_column(default=dict)  # final answer, stop reason


class Task(TimestampMixin, Base):
    """A unit of work inside a run. Durable execution arrives with Temporal in Phase 2."""

    __tablename__ = "task"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("run.id"))
    parent_task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("task.id"), nullable=True)
    title: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(32), default="queued")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result: Mapped[dict[str, Any]] = mapped_column(default=dict)


# --- Tools and policy --------------------------------------------------------------


class ToolServer(TimestampMixin, Base):
    __tablename__ = "tool_server"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(64), unique=True)  # "documents"
    url: Mapped[str] = mapped_column(String(500))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    tools: Mapped[list[Tool]] = relationship(back_populates="server")


class Tool(TimestampMixin, Base):
    __tablename__ = "tool"
    __table_args__ = (UniqueConstraint("server_id", "name"),)
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    server_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tool_server.id"))
    name: Mapped[str] = mapped_column(String(128))
    risk: Mapped[str] = mapped_column(String(16), default="read")  # read | write | external
    # How the gateway turns arguments into typed Cedar context (ADR 0002).
    context_map: Mapped[dict[str, Any]] = mapped_column(default=dict)
    # Supply-chain pinning (ADR 0013): hash of name + description + input schema.
    approved_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    observed_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    server: Mapped[ToolServer] = relationship(back_populates="tools")


class Policy(TimestampMixin, Base):
    """Versioned Cedar policy text. Phase 0 loads policies from files; Phase 1 from here."""

    __tablename__ = "policy"
    __table_args__ = (UniqueConstraint("tenant_id", "name", "version"),)
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenant.id"))
    name: Mapped[str] = mapped_column(String(128))
    version: Mapped[int] = mapped_column(Integer, default=1)
    kind: Mapped[str] = mapped_column(String(16), default="guard")  # guard | approval
    cedar: Mapped[str] = mapped_column(Text)
    author: Mapped[str] = mapped_column(String(200))
    active: Mapped[bool] = mapped_column(Boolean, default=True)  # one active version per name


class Approval(TimestampMixin, Base):
    __tablename__ = "approval"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("run.id"))
    action: Mapped[str] = mapped_column(String(200))
    request: Mapped[dict[str, Any]] = mapped_column(default=dict)
    reason: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="pending")
    approver: Mapped[str | None] = mapped_column(String(200), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # An approval authorises these exact arguments, once (ADR 0004).
    args_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    consumed_key: Mapped[str | None] = mapped_column(String(200), nullable=True)


class ToolCallRecord(TimestampMixin, Base):
    """Idempotency ledger for tool calls (ADR 0015). A retried call with the same key gets
    the recorded result instead of a second side effect."""

    __tablename__ = "tool_call_record"
    __table_args__ = (UniqueConstraint("run_id", "idempotency_key"),)
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("run.id"))
    idempotency_key: Mapped[str] = mapped_column(String(200))
    tool: Mapped[str] = mapped_column(String(200))
    args_sha256: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), default="in_progress")  # | done
    response: Mapped[dict[str, Any]] = mapped_column(default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class MemoryItem(TimestampMixin, Base):
    """Scoped memory with provenance and quarantine (ADR 0011)."""

    __tablename__ = "memory_item"
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tenant.id"))
    scope: Mapped[str] = mapped_column(String(16))  # run | agent | project | tenant
    scope_key: Mapped[str] = mapped_column(String(200))
    content: Mapped[str] = mapped_column(Text)
    source_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("run.id"), nullable=True)
    source_ref: Mapped[str] = mapped_column(String(500), default="")
    trust: Mapped[str] = mapped_column(String(16), default="untrusted")
    state: Mapped[str] = mapped_column(String(16), default="quarantined")  # ASI06
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Phase 3 (ADR 0011): who wrote it, who confirmed it, why it looks risky, and a local
    # embedding for recall. state: quarantined | active | rejected
    author: Mapped[str] = mapped_column(String(200), default="")
    reviewed_by: Mapped[str | None] = mapped_column(String(200), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    flags: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    embedding: Mapped[list[Any]] = mapped_column(JSONType, default=list)
    content_sha256: Mapped[str] = mapped_column(String(64), default="")


# --- Audit -------------------------------------------------------------------------


class AuditEvent(Base):
    """Append-only, hash-chained record of every mediated action. See ADR 0007."""

    __tablename__ = "audit_event"
    seq: Mapped[int] = mapped_column(BigIntPK, primary_key=True, autoincrement=True)
    id: Mapped[uuid.UUID] = mapped_column(unique=True, default=uuid.uuid4)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    tenant: Mapped[str] = mapped_column(String(64))
    run_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    agent: Mapped[str] = mapped_column(String(200))
    agent_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    on_behalf_of: Mapped[str | None] = mapped_column(String(200), nullable=True)
    action: Mapped[str] = mapped_column(String(64))  # tools/call, tools/list, ...
    resource: Mapped[str] = mapped_column(String(300))
    decision: Mapped[str] = mapped_column(String(32))  # allow | deny | require_approval
    policy_ids: Mapped[list[Any]] = mapped_column(default=list)
    args_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    result_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[dict[str, Any]] = mapped_column(default=dict)
    trace_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)


class RateLimitWindow(Base):
    """Shared rate-limit counters, one row per key and minute (ADR 0022).

    Used when INTERLOCK_RATE_LIMIT_BACKEND=db so every gateway replica counts against the
    same limit. Rows older than two minutes are pruned by the gateway."""

    __tablename__ = "rate_limit_window"
    key: Mapped[str] = mapped_column(String(200), primary_key=True)
    window_start: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)
