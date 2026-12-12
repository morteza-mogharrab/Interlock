"""Looks up the facts the gateway needs about an agent and its run.

The run token proves identity; the registry adds what may have changed since the token
was issued (kill switch, retired versions, cancelled runs). Lookups go to the database
on every call in Phase 0; a short TTL cache arrives with load testing in Phase 4.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from agentos_core.models import Agent, AgentVersion, Run, RunStatus
from agentos_core.tokens import RunClaims
from agentos_gateway.policy import AgentFacts


class RegistryError(Exception):
    """The caller is authenticated but not allowed to act right now."""


@dataclass(frozen=True)
class CallerContext:
    claims: RunClaims
    agent: AgentFacts


def load_caller(session: Session, claims: RunClaims) -> CallerContext:
    try:
        agent_id = uuid.UUID(claims.agent_id)
        run_id = uuid.UUID(claims.run_id)
    except ValueError as exc:
        raise RegistryError("malformed identifiers in token") from exc

    row = session.execute(
        select(Agent, AgentVersion)
        .join(AgentVersion, AgentVersion.agent_id == Agent.id)
        .where(Agent.id == agent_id, AgentVersion.version == claims.agent_version)
    ).first()
    if row is None:
        raise RegistryError("unknown agent or agent version")
    agent, version = row

    run = session.get(Run, run_id)
    if run is None or run.agent_version_id != version.id:
        raise RegistryError("run does not belong to this agent version")
    if run.status not in (RunStatus.running, RunStatus.waiting_approval):
        raise RegistryError(f"run is {run.status.value}")
    if run.project_code != claims.project or run.on_behalf_of != claims.on_behalf_of:
        raise RegistryError("token does not match the run it names")

    facts = AgentFacts(
        slug=agent.slug,
        status=agent.status.value,
        version=version.version,
        allowed_tools=frozenset(version.allowed_tools or []),
        allowed_projects=frozenset(version.allowed_projects or []),
    )
    return CallerContext(claims=claims, agent=facts)
