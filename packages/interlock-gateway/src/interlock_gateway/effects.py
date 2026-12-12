"""Exactly-once side effects and approval grants (ADR 0015, ADR 0004).

Durable workers retry. A worker can die after a tool call succeeded but before it
recorded that, so the retry would send the email twice. The gateway prevents that:

* **Idempotency.** A call may carry ``_meta["io.interlock/idempotency_key"]``. The first
  call with a key records ``in_progress``, forwards, then stores the response as ``done``.
  A retry with the same key and the same arguments gets the stored response, marked as a
  replay, and nothing is forwarded. Same key, different arguments: refused. A call stuck
  ``in_progress`` longer than ``idempotency_stale_seconds`` (the gateway died mid-call) is
  re-sent *with the same key*, and the tool server deduplicates on it too.
* **Approval grants.** A call that policy says needs approval may carry
  ``_meta["io.interlock/approval_id"]``. The gateway executes it only if that approval is
  for this run, this tool and these exact arguments (by hash), is approved, has not
  expired, and has not been used, unless it was used by this same idempotency key (the
  retry of the call that used it).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from interlock_core import notify
from interlock_core.db import session_scope
from interlock_core.models import Approval, Run, ToolCallRecord, utcnow
from interlock_gateway.common import GatewayState
from interlock_gateway.registry import CallerContext

IDEMPOTENCY_META_KEY = "io.interlock/idempotency_key"
APPROVAL_META_KEY = "io.interlock/approval_id"
REPLAY_META_KEY = "io.interlock/replayed"


@dataclass(frozen=True)
class IdemState:
    kind: str  # new | replay | conflict | in_flight
    response: dict[str, Any] | None = None
    record_id: uuid.UUID | None = None


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def idem_begin(
    gw: GatewayState, caller: CallerContext, key: str, tool: str, args_sha256: str
) -> IdemState:
    run_id = uuid.UUID(caller.claims.run_id)
    with session_scope(gw.sessions) as s:
        existing = s.execute(
            select(ToolCallRecord).where(
                ToolCallRecord.run_id == run_id, ToolCallRecord.idempotency_key == key
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.tool != tool or existing.args_sha256 != args_sha256:
                return IdemState("conflict")
            if existing.status == "done":
                return IdemState("replay", dict(existing.response))
            age = (utcnow() - _aware(existing.updated_at)).total_seconds()
            if age < gw.settings.idempotency_stale_seconds:
                return IdemState("in_flight")
            existing.updated_at = utcnow()  # take over the stale attempt
            return IdemState("new", record_id=existing.id)
    try:
        with session_scope(gw.sessions) as s:
            record = ToolCallRecord(
                id=uuid.uuid4(),
                run_id=run_id,
                idempotency_key=key,
                tool=tool,
                args_sha256=args_sha256,
                status="in_progress",
            )
            s.add(record)
            s.flush()
            return IdemState("new", record_id=record.id)
    except IntegrityError:
        return IdemState("in_flight")  # a concurrent call with the same key won the race


def idem_finish(gw: GatewayState, record_id: uuid.UUID, response: dict[str, Any]) -> None:
    with session_scope(gw.sessions) as s:
        record = s.get(ToolCallRecord, record_id)
        if record is not None:
            record.status = "done"
            record.response = response
            record.updated_at = utcnow()


def idem_abandon(gw: GatewayState, record_id: uuid.UUID) -> None:
    """Nothing happened (refused, or the tool returned an error): free the key for a retry."""
    with session_scope(gw.sessions) as s:
        record = s.get(ToolCallRecord, record_id)
        if record is not None and record.status != "done":
            s.delete(record)


def find_or_create_approval(
    gw: GatewayState,
    caller: CallerContext,
    tool: str,
    arguments: dict[str, Any],
    args_sha256: str,
    reason: str,
    routing: dict[str, str] | None = None,
) -> str:
    """One pending approval per (run, tool, arguments): retries do not flood the inbox.
    ``routing`` says who may decide it (delegation of authority, ADR 0016)."""
    run_id = uuid.UUID(caller.claims.run_id)
    with session_scope(gw.sessions) as s:
        existing = s.execute(
            select(Approval).where(
                Approval.run_id == run_id,
                Approval.action == tool,
                Approval.args_sha256 == args_sha256,
                Approval.status == "pending",
            )
        ).scalar_one_or_none()
        if existing is not None:
            return str(existing.id)
        approval = Approval(
            id=uuid.uuid4(),
            run_id=run_id,
            action=tool,
            request={"arguments": arguments, **(routing or {})},
            reason=reason,
            args_sha256=args_sha256,
            expires_at=utcnow() + timedelta(seconds=gw.settings.approval_ttl_seconds),
        )
        s.add(approval)
        s.flush()
        run = s.get(Run, run_id)
        to = notify.people_with_role(
            s,
            run.tenant_id if run else None,
            caller.claims.project,
            notify.approval_deciders(approval.request),
            exclude=caller.claims.on_behalf_of,
        )
        note = notify.Notification(
            kind="approval/requested",
            tenant=caller.claims.tenant,
            to=to,
            subject=f"Approval needed: {tool} on {caller.claims.project}",
            link=f"{gw.settings.console_url}/#/approvals",
            facts={
                "agent": caller.agent.slug,
                "on behalf of": caller.claims.on_behalf_of,
                "decided by": (routing or {}).get("approver_role", "approver"),
                "approval": str(approval.id),
            },
        )
        approval_id = str(approval.id)
    notify.send(gw.settings, note)
    return approval_id


def consume_grant(
    gw: GatewayState,
    caller: CallerContext,
    approval_id: str,
    tool: str,
    args_sha256: str,
    idempotency_key: str | None,
) -> tuple[bool, str, str | None]:
    """Returns (ok, reason, approver)."""
    try:
        aid = uuid.UUID(str(approval_id))
    except ValueError:
        return False, "malformed approval id", None
    with session_scope(gw.sessions) as s:
        approval = s.get(Approval, aid, with_for_update=True)
        if approval is None or str(approval.run_id) != caller.claims.run_id:
            return False, "approval not found for this run", None
        if approval.action != tool or approval.args_sha256 != args_sha256:
            return False, "approval was for a different action or different arguments", None
        if approval.status != "approved":
            return False, f"approval is {approval.status}", None
        if approval.expires_at is not None and _aware(approval.expires_at) < utcnow():
            return False, "approval has expired", None
        if approval.consumed_at is not None:
            same_retry = idempotency_key is not None and approval.consumed_key == idempotency_key
            if not same_retry:
                return False, "approval was already used", None
        else:
            approval.consumed_at = utcnow()
            approval.consumed_key = idempotency_key
        return True, "approved", approval.approver
