from __future__ import annotations

import uuid
from datetime import datetime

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


class AgentVersionOut(BaseModel):
    version: int
    model: str
    allowed_tools: list[str]
    allowed_projects: list[str]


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
    tenant: str
    version: int | None = None  # latest if omitted
    project: str
    on_behalf_of: str
    objective: str
    budget_usd: float = 1.0


class RunOut(BaseModel):
    run_id: uuid.UUID
    status: str
    token: str
    expires_in: int


class AuditOut(BaseModel):
    seq: int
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
