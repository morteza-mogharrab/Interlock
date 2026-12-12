"""Tamper-evident audit ledger.

Each row stores ``hash = sha256(prev_hash || canonical_json(row))``. Changing, deleting or
reordering any row breaks every hash after it, which ``verify_chain`` detects. Rows are
written inside a transaction-scoped advisory lock on PostgreSQL so concurrent gateway
workers cannot fork the chain; on SQLite (dev and tests) the transaction takes the
database write lock before reading the chain head. See ADR 0007.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from interlock_core.models import AuditEvent, utcnow

GENESIS_HASH = "0" * 64
_ADVISORY_LOCK_KEY = 2_799_000_001  # arbitrary, stable across services

HASHED_FIELDS = (
    "id",
    "occurred_at",
    "tenant",
    "run_id",
    "agent",
    "agent_version",
    "on_behalf_of",
    "action",
    "resource",
    "decision",
    "policy_ids",
    "args_sha256",
    "result_sha256",
    "detail",
    "trace_id",
)


def sha256_json(value: Any) -> str:
    """Stable hash of any JSON-serialisable value (used for arguments and results)."""
    return hashlib.sha256(canonical_json(value).encode()).hexdigest()


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str, ensure_ascii=False)


def _normalise(name: str, value: Any) -> Any:
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime):
        if value.tzinfo is None:  # SQLite drops tzinfo; we always store UTC
            value = value.replace(tzinfo=UTC)
        return value.astimezone(UTC).isoformat(timespec="microseconds")
    return value


def _row_payload(event: AuditEvent) -> dict[str, Any]:
    return {name: _normalise(name, getattr(event, name)) for name in HASHED_FIELDS}


def compute_hash(prev_hash: str, event: AuditEvent) -> str:
    return hashlib.sha256((prev_hash + canonical_json(_row_payload(event))).encode()).hexdigest()


@dataclass(frozen=True)
class AuditRecord:
    tenant: str
    agent: str
    action: str
    resource: str
    decision: str
    run_id: str | None = None
    agent_version: int | None = None
    on_behalf_of: str | None = None
    policy_ids: tuple[str, ...] = ()
    args_sha256: str | None = None
    result_sha256: str | None = None
    detail: dict[str, Any] | None = None
    trace_id: str | None = None


def append(session: Session, record: AuditRecord) -> AuditEvent:
    """Append one event to the chain. The caller commits the session."""
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        session.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _ADVISORY_LOCK_KEY})
    elif dialect == "sqlite":
        # A zero-row INSERT opens a write transaction (SQLite's RESERVED lock) without
        # changing anything, so two writers cannot both read the same chain head. Parallel
        # specialist runs (Phase 3) made this race visible in tests.
        session.execute(text("INSERT INTO audit_event SELECT * FROM audit_event WHERE 1 = 0"))
    last = session.execute(
        select(AuditEvent.hash).order_by(AuditEvent.seq.desc()).limit(1)
    ).scalar_one_or_none()
    prev_hash = last or GENESIS_HASH
    event = AuditEvent(
        id=uuid.uuid4(),
        occurred_at=utcnow(),
        tenant=record.tenant,
        run_id=record.run_id,
        agent=record.agent,
        agent_version=record.agent_version,
        on_behalf_of=record.on_behalf_of,
        action=record.action,
        resource=record.resource,
        decision=record.decision,
        policy_ids=list(record.policy_ids),
        args_sha256=record.args_sha256,
        result_sha256=record.result_sha256,
        detail=record.detail or {},
        trace_id=record.trace_id,
        prev_hash=prev_hash,
    )
    event.hash = compute_hash(prev_hash, event)
    session.add(event)
    session.flush()
    return event


@dataclass(frozen=True)
class VerifyResult:
    ok: bool
    checked: int
    first_bad_seq: int | None = None
    reason: str | None = None


def verify_events(events: Iterable[AuditEvent]) -> VerifyResult:
    prev = GENESIS_HASH
    count = 0
    for event in events:
        count += 1
        if event.prev_hash != prev:
            return VerifyResult(False, count, event.seq, "prev_hash does not match previous row")
        expected = compute_hash(prev, event)
        if event.hash != expected:
            return VerifyResult(False, count, event.seq, "row content does not match its hash")
        prev = event.hash
    return VerifyResult(True, count)


def verify_chain(session: Session) -> VerifyResult:
    events = session.execute(select(AuditEvent).order_by(AuditEvent.seq)).scalars()
    return verify_events(events)
