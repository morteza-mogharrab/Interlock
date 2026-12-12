"""``email`` MCP server (simulated): drafts and sends go to a local outbox, never the internet.

The gateway, not this server, decides who may send and to whom. Keeping the tool dumb is
the point: authorization lives in one place (ADR 0001).
"""

from __future__ import annotations

import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import Context, MCPServer

from interlock_tools.serving import build_app, serve

server = MCPServer("email", instructions="Draft or send email. Sending may require approval.")


def _outbox() -> Path:
    path = Path(os.getenv("INTERLOCK_OUTBOX", ".outbox"))
    path.mkdir(parents=True, exist_ok=True)
    return path


IDEMPOTENCY_META_KEY = "io.interlock/idempotency_key"


def _idempotency_key(ctx: Context | None) -> str | None:
    """The gateway forwards the caller's idempotency key in ``_meta`` (ADR 0015)."""
    if ctx is None:
        return None
    try:
        meta = ctx.request_context.meta
    except (AttributeError, ValueError, LookupError):
        return None
    if meta is None:
        return None
    raw = meta.get(IDEMPOTENCY_META_KEY) if isinstance(meta, dict) else None
    if raw is None:
        extra = getattr(meta, "model_extra", None) or {}
        raw = extra.get(IDEMPOTENCY_META_KEY)
    return str(raw) if raw else None


def _already_written(kind: str, key: str) -> dict[str, Any] | None:
    path = _outbox() / f"{kind}.jsonl"
    if not path.exists():
        return None
    for line in path.read_text(encoding="utf-8").splitlines():
        record = json.loads(line)
        if record.get("idempotency_key") == key:
            return {"id": record["id"], "status": kind, "deduplicated": True}
    return None


def _write(kind: str, to: str, subject: str, body: str, key: str | None = None) -> dict[str, Any]:
    # Defence in depth: even if a call is re-sent, one key means one email.
    if key and (previous := _already_written(kind, key)):
        return previous
    record = {
        "id": str(uuid.uuid4()),
        "idempotency_key": key,
        "kind": kind,
        "to": to,
        "subject": subject,
        "body": body,
        "at": datetime.now(UTC).isoformat(),
    }
    with (_outbox() / f"{kind}.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
    return {"id": record["id"], "status": kind}


@server.tool()
def draft_email(to: str, subject: str, body: str, ctx: Context) -> dict[str, Any]:
    """Save an email draft for a human to review. Nothing is sent."""
    return _write("draft", to, subject, body, _idempotency_key(ctx))


@server.tool()
def send_email(to: str, subject: str, body: str, ctx: Context) -> dict[str, Any]:
    """Send an email (simulated: appended to the outbox)."""
    return _write("sent", to, subject, body, _idempotency_key(ctx))


app = build_app(server)


def main() -> None:
    serve(app, default_port=9102)


if __name__ == "__main__":
    main()
