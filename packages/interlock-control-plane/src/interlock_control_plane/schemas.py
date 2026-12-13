from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class AgentCreate(BaseModel):
    tenant: str = Field(examples=["aurora-energy"])
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{1,62}$", examples=["document-agent"])
    display_name: str
    description: str = ""
    owner: str
    sponsor: str


class AgentVersionCreate(BaseModel):
    model: str = ""
    allowed_tools: list[str] = Field(default_factory=list, examples=[["documents/read_document"]])
    allowed_projects: list[str] = Field(default_factory=list, examples=[["AURORA"]])
    models: list[str] = Field(default_factory=list, examples=[["claude-opus-5-5"]])
    may_delegate_to: list[str] = Field(default_factory=list)


class AgentVersionOut(BaseModel):
    version: int
    model: str
    allowed_tools: list[str]
    allowed_projects: list[str]
    models: list[str] = Field(default_factory=list)
    may_delegate_to: list[str] = Field(default_factory=list)


class AgentOut(BaseModel):
    id: uuid.UUID
    tenant: str
    slug: str
    display_name: str
    owner: str
    sponsor: str
    status: str
    versions: list[AgentVersionOut]


class RunCreate(BaseModel):
    agent_slug: str
    tenant: str | None = None  # the signed-in user's tenant if omitted
    version: int | None = None  # latest if omitted
    project: str
    # Always the signed-in user. Accepted only so older clients keep working; must match.
    on_behalf_of: str | None = None
    objective: str
    budget_usd: float = Field(default=1.0, gt=0, le=100)
    # Durable runs execute on Temporal workers (ADR 0006); no token is returned to the
    # caller because the worker fetches its own, per step.
    durable: bool = False
    model: str | None = Field(default=None, examples=["claude-opus-5-5"])
    effort: str = Field(default="high", pattern="^(low|medium|high|xhigh|max)$")
    max_turns: int = Field(default=12, ge=1, le=50)


class RunOut(BaseModel):
    run_id: uuid.UUID
    status: str
    token: str | None = None
    expires_in: int = 0
    workflow_id: str | None = None


class RunStatusOut(BaseModel):
    run_id: uuid.UUID
    agent: str
    agent_version: int
    project: str
    on_behalf_of: str
    status: str
    budget_usd: float
    spent_usd: float
    tokens_in: int
    tokens_out: int
    model_calls: int
    parent_run_id: uuid.UUID | None
    scope_tools: list[str] | None
    objective: str = ""
    workflow_id: str | None = None
    result: dict[str, Any] = Field(default_factory=dict)
    pending_approvals: list[uuid.UUID] = Field(default_factory=list)
    children: list[uuid.UUID] = Field(default_factory=list)
    created_at: datetime | None = None
    finished_at: datetime | None = None


class RunFinish(BaseModel):
    status: str = Field(pattern="^(succeeded|failed|cancelled)$")


class TokenExchangeIn(BaseModel):
    """RFC 8693 field names; the subject token is the parent's run token."""

    grant_type: str = "urn:ietf:params:oauth:grant-type:token-exchange"
    subject_token: str
    subject_token_type: str = "urn:interlock:params:oauth:token-type:run"
    audience: str = Field(description="slug of the sub-agent to delegate to")
    scope: str = Field(default="", description="space-separated tools, e.g. 'sql/query'")
    objective: str = "delegated task"
    budget_usd: float | None = Field(default=None, gt=0)


class TokenExchangeOut(BaseModel):
    access_token: str
    issued_token_type: str = "urn:interlock:params:oauth:token-type:run"
    token_type: str = "Bearer"
    expires_in: int
    run_id: uuid.UUID
    scope: str


class UserIn(BaseModel):
    email: str
    display_name: str = ""
    roles: list[str]
    projects: list[str]
    disciplines: list[str] = Field(default_factory=list)
    active: bool = True


class UserOut(UserIn):
    tenant: str


class PolicyIn(BaseModel):
    kind: str = Field(default="guard", pattern="^(guard|approval)$")
    cedar: str = Field(description="Cedar text; empty retires the policy")


class PolicyOut(BaseModel):
    name: str
    version: int
    kind: str
    cedar: str
    author: str
    active: bool


class ToolOut(BaseModel):
    name: str
    server: str
    url: str
    risk: str
    enabled: bool
    approved_sha256: str | None
    observed_sha256: str | None
    pin_status: str  # pinned | drift | unapproved | unobserved


class ProjectIn(BaseModel):
    code: str = Field(pattern=r"^[A-Z][A-Z0-9-]{1,63}$", examples=["HARBOUR"])
    name: str
    classification: str = Field(default="internal", pattern="^(public|internal|confidential)$")


class ProjectOut(ProjectIn):
    tenant: str


class ToolSpec(BaseModel):
    risk: str = Field(default="read", pattern="^(read|write|external|compute)$")
    context: dict[str, dict[str, str]] = Field(
        default_factory=dict,
        description="Cedar context slots filled from arguments: {slot: {from_arg, transform}}",
        examples=[{"target_project": {"from_arg": "project", "transform": "upper"}}],
    )


class ToolServerIn(BaseModel):
    url: str = Field(pattern=r"^https?://", examples=["http://inventory:9300/mcp"])
    tools: dict[str, ToolSpec] = Field(
        description="Every tool the server may expose; anything else stays denied"
    )
    enabled: bool = True


class ToolServerOut(BaseModel):
    name: str
    url: str
    enabled: bool
    tools: list[ToolOut]
    manifests_reset: bool


class ManifestApproveIn(BaseModel):
    sha256: str | None = Field(default=None, description="defaults to the observed hash")


class ApprovalOut(BaseModel):
    id: uuid.UUID
    run_id: uuid.UUID
    project: str
    on_behalf_of: str
    action: str
    reason: str
    status: str
    approver: str | None
    created_at: datetime
    # What the agent wants to do, in full, so the approver decides on the real thing.
    arguments: dict[str, Any] = Field(default_factory=dict)
    args_sha256: str | None = None
    expires_at: datetime | None = None
    agent: str = ""
    # Delegation of authority (ADR 0016)
    approver_role: str = "approver"
    escalate_to: str = "admin"
    escalated: bool = False
    reminders: int = 0
    can_decide: bool = False


class ApprovalDecide(BaseModel):
    approve: bool


class AuditOut(BaseModel):
    seq: int
    id: uuid.UUID
    detail: dict[str, Any] = Field(default_factory=dict)
    occurred_at: datetime
    agent: str
    on_behalf_of: str | None
    action: str
    resource: str
    decision: str
    policy_ids: list[str]
    run_id: str | None


class VerifyOut(BaseModel):
    ok: bool
    checked: int
    first_bad_seq: int | None = None
    reason: str | None = None


class InternalToken(BaseModel):
    token: str
    expires_in: int


class InternalStatus(BaseModel):
    status: str = Field(pattern="^(running|waiting_approval)$")


class InternalComplete(BaseModel):
    status: str = Field(pattern="^(succeeded|failed|cancelled)$")
    result: dict[str, Any] = Field(default_factory=dict)


class InternalApproval(BaseModel):
    id: uuid.UUID
    status: str


class InternalDelegate(BaseModel):
    agent: str
    scope: list[str] = Field(default_factory=list)
    objective: str
    budget_usd: float | None = Field(default=None, gt=0)


class InternalDelegated(BaseModel):
    run_id: uuid.UUID
    workflow_id: str
    scope_tools: list[str]
    budget_usd: float


class InternalFollowUp(BaseModel):
    step: str = Field(pattern="^(remind|escalate)$")


class MemoryOut(BaseModel):
    id: uuid.UUID
    scope: str
    scope_key: str
    project: str
    content: str
    source_ref: str
    source_run_id: uuid.UUID | None
    author: str
    state: str
    flags: list[str]
    reviewed_by: str | None
    reviewed_at: datetime | None
    created_at: datetime


class MemoryReview(BaseModel):
    confirm: bool


class MemoryCreate(BaseModel):
    project: str
    content: str = Field(min_length=1, max_length=2000)
    source_ref: str = Field(default="", max_length=500)


class SimulateRequest(BaseModel):
    """Evaluate one tool call under the current policies and under proposed changes."""

    changes: dict[str, PolicyIn] = Field(
        default_factory=dict, description="policy name -> new text (empty text retires it)"
    )
    agent_slug: str
    user_email: str
    project: str
    tool: str = Field(examples=["changes/submit_change_order"])
    arguments: dict[str, Any] = Field(default_factory=dict)
    delegated: bool = False


class SimulatedDecision(BaseModel):
    decision: str
    policy_ids: list[str]
    approver_role: str | None = None


class SimulateOut(BaseModel):
    context: dict[str, Any]
    current: SimulatedDecision
    proposed: SimulatedDecision
    changed: bool
