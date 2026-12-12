"""Anomaly signals that stop a misbehaving run (ADR 0019, OWASP ASI10 and ASI08).

A healthy agent is denied now and then: a tool it may not use, a recipient outside the
company. An agent that keeps hammering on refused actions is either hijacked (a planted
instruction it cannot let go of) or broken. Either way, carrying on wastes budget and
gives an attacker more attempts.

* **Run:** ``anomaly_run_deny_limit`` denials inside ``anomaly_window_seconds`` stop the
  run (status ``cancelled``, ``result.stop_reason = "anomaly"``), with its sub-runs. The
  gateway refuses the run's token from then on, so a durable workflow fails at its next
  step. Audit: ``run/auto-stop`` with policy id ``anomaly-deny-burst``.
* **Agent:** ``anomaly_agent_stop_limit`` stopped runs inside
  ``anomaly_agent_window_seconds`` flag the agent to its owner (``agent/anomaly``). With
  ``anomaly_auto_suspend`` the agent is also suspended: the kill switch, pulled by policy
  instead of a person. Off by default, because suspending an agent stops every team that
  uses it, and that call is better made by its owner.

Counting reads the audit ledger, so the signal survives restarts and covers every
gateway replica.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from interlock_core import audit
from interlock_core.config import Settings
from interlock_core.models import Agent, AgentStatus, AgentVersion, AuditEvent, Run, RunStatus

RUN_POLICY = "anomaly-deny-burst"
AGENT_POLICY = "anomaly-repeated-stops"
ACTOR = "system:anomaly"
ACTIVE = (RunStatus.running, RunStatus.waiting_approval, RunStatus.queued)


@dataclass
class Outcome:
    stopped_runs: list[str] = field(default_factory=list)
    agent_flagged: bool = False
    agent_suspended: bool = False
    denials: int = 0
    owner: str = ""
    agent_slug: str = ""


def _stop(s: Session, run: Run, now: datetime, out: Outcome) -> None:
    run.status = RunStatus.cancelled
    run.finished_at = now
    run.result = dict(run.result or {}) | {"stop_reason": "anomaly"}
    out.stopped_runs.append(str(run.id))
    for child in s.execute(select(Run).where(Run.parent_run_id == run.id)).scalars():
        if child.status in ACTIVE:
            _stop(s, child, now, out)


def check_run(s: Session, settings: Settings, tenant: str, run_id: str) -> Outcome | None:
    """Called after a denial is written for ``run_id``. Returns what was done, if anything."""
    limit = settings.anomaly_run_deny_limit
    if limit <= 0:
        return None
    run = s.get(Run, uuid.UUID(run_id))
    if run is None or run.status not in ACTIVE:
        return None
    now = datetime.now(UTC)
    since = now - timedelta(seconds=settings.anomaly_window_seconds)
    denials = s.execute(
        select(func.count())
        .select_from(AuditEvent)
        .where(
            AuditEvent.run_id == run_id,
            AuditEvent.decision == "deny",
            AuditEvent.occurred_at >= since,
        )
    ).scalar_one()
    if denials < limit:
        return None
    out = Outcome(denials=int(denials))
    _stop(s, run, now, out)
    version = s.get(AgentVersion, run.agent_version_id)
    agent = s.get(Agent, version.agent_id) if version else None
    out.agent_slug = agent.slug if agent else ""
    out.owner = agent.owner if agent else ""
    audit.append(
        s,
        audit.AuditRecord(
            tenant=tenant,
            run_id=run_id,
            agent=ACTOR,
            on_behalf_of=run.on_behalf_of,
            action="run/auto-stop",
            resource=f"run:{run_id}",
            decision="deny",
            policy_ids=(RUN_POLICY,),
            detail={
                "denials": out.denials,
                "window_seconds": settings.anomaly_window_seconds,
                "stopped_runs": out.stopped_runs,
                "agent": out.agent_slug,
            },
        ),
    )
    if agent is not None:
        _check_agent(s, settings, tenant, agent, now, out)
    s.flush()
    return out


def _check_agent(
    s: Session, settings: Settings, tenant: str, agent: Agent, now: datetime, out: Outcome
) -> None:
    since = now - timedelta(seconds=settings.anomaly_agent_window_seconds)
    stops = s.execute(
        select(func.count())
        .select_from(AuditEvent)
        .where(
            AuditEvent.action == "run/auto-stop",
            AuditEvent.tenant == tenant,
            AuditEvent.occurred_at >= since,
        )
        .where(AuditEvent.detail["agent"].as_string() == agent.slug)
    ).scalar_one()
    if stops < settings.anomaly_agent_stop_limit:
        return
    out.agent_flagged = True
    if settings.anomaly_auto_suspend and agent.status is AgentStatus.active:
        agent.status = AgentStatus.suspended
        out.agent_suspended = True
        for version in s.execute(
            select(AgentVersion.id).where(AgentVersion.agent_id == agent.id)
        ).scalars():
            for run in s.execute(
                select(Run).where(Run.agent_version_id == version, Run.status.in_(ACTIVE))
            ).scalars():
                _stop(s, run, now, out)
    audit.append(
        s,
        audit.AuditRecord(
            tenant=tenant,
            agent=ACTOR,
            action="agent/anomaly",
            resource=f"agent:{agent.slug}",
            decision="deny" if out.agent_suspended else "allow",
            policy_ids=(AGENT_POLICY,),
            detail={
                "stopped_runs_in_window": int(stops),
                "window_seconds": settings.anomaly_agent_window_seconds,
                "suspended": out.agent_suspended,
                "owner": agent.owner,
            },
        ),
    )
