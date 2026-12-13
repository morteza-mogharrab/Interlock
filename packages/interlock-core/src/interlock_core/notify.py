"""Notifications to people: approval requests, reminders, escalations, anomalies.

A notification says what happened and links to the console. It never carries tool
arguments, prompts or results: those can hold secrets or planted text, and a chat
channel or mailbox is a weaker boundary than the console (ADR 0016, ADR 0019).

Delivery is best effort and never blocks or fails the action that caused it.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import uuid
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from interlock_core.config import Settings

log = logging.getLogger("interlock.notify")
_lock = threading.Lock()

KINDS = (
    "approval/requested",
    "approval/remind",
    "approval/escalate",
    "run/auto-stop",
    "agent/anomaly",
)


@dataclass(frozen=True)
class Notification:
    kind: str
    tenant: str
    to: list[str]
    subject: str
    link: str
    facts: dict[str, Any] = field(default_factory=dict)
    id: str = field(default_factory=lambda: str(uuid.uuid4()))
    at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def text(self) -> str:
        lines = [self.subject, *(f"{k}: {v}" for k, v in self.facts.items()), self.link]
        return "\n".join(lines)


_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def readable_text(note: dict[str, Any]) -> str:
    """What a person reads in a stored note, with generated ids taken out.

    Use this to check a note for content that must not be there, such as an amount.
    The note's own id, its timestamp and the uuids in its facts and link are random,
    so a plain substring check over the whole note fails by chance now and then.
    """
    facts = note.get("facts") or {}
    lines = [
        note.get("subject", ""),
        *(f"{k}: {v}" for k, v in facts.items()),
        note.get("link", ""),
    ]
    return _UUID.sub("<id>", "\n".join(str(x) for x in lines))


def send(settings: Settings, note: Notification) -> bool:
    """Deliver one notification. Returns True if it was handed to a channel."""
    if note.kind not in KINDS:
        raise ValueError(f"unknown notification kind {note.kind!r}")
    mode = settings.notify_mode
    try:
        if mode == "outbox":
            path = Path(settings.notify_outbox_dir)
            path.mkdir(parents=True, exist_ok=True)
            with _lock, (path / "notifications.jsonl").open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(asdict(note)) + "\n")
            return True
        if mode == "webhook" and settings.notify_webhook_url:
            body = {"text": note.text(), "interlock": asdict(note)}
            httpx.post(settings.notify_webhook_url, json=body, timeout=5).raise_for_status()
            return True
    except (OSError, httpx.HTTPError) as exc:
        log.warning("notification %s not delivered: %s", note.kind, exc)
    return False


def read_outbox(settings: Settings) -> list[dict[str, Any]]:
    path = Path(settings.notify_outbox_dir) / "notifications.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def people_with_role(
    s: Any, tenant_id: Any, project: str | None, roles: set[str], exclude: str = ""
) -> list[str]:
    """Active people in the tenant with any of ``roles`` (on ``project``, if given)."""
    from sqlalchemy import select

    from interlock_core.models import AppUser

    users = s.execute(
        select(AppUser).where(AppUser.tenant_id == tenant_id, AppUser.active.is_(True))
    ).scalars()
    out = []
    for u in users:
        if not roles & set(u.roles or []):
            continue
        if project and project not in (u.projects or []) and "admin" not in (u.roles or []):
            continue
        if u.email.lower() == exclude.lower():
            continue
        out.append(u.email)
    return sorted(out)


def approval_deciders(request: dict[str, Any]) -> set[str]:
    """Roles that may decide an approval (ADR 0016); the control plane enforces the same."""
    role = str(request.get("approver_role") or "approver")
    roles = {role, "admin"} if role == "approver" else {role}
    if request.get("escalated"):
        roles.add(str(request.get("escalate_to") or "admin"))
    return roles
