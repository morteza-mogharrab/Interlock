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

from mcp.server.mcpserver import MCPServer

from interlock_tools.serving import build_app, serve

server = MCPServer("email", instructions="Draft or send email. Sending may require approval.")


def _outbox() -> Path:
    path = Path(os.getenv("INTERLOCK_OUTBOX", ".outbox"))
    path.mkdir(parents=True, exist_ok=True)
    return path


def _write(kind: str, to: str, subject: str, body: str) -> dict[str, Any]:
    record = {
        "id": str(uuid.uuid4()),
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
def draft_email(to: str, subject: str, body: str) -> dict[str, Any]:
    """Save an email draft for a human to review. Nothing is sent."""
    return _write("draft", to, subject, body)


@server.tool()
def send_email(to: str, subject: str, body: str) -> dict[str, Any]:
    """Send an email (simulated: appended to the outbox)."""
    return _write("sent", to, subject, body)


app = build_app(server)


def main() -> None:
    serve(app, default_port=9102)


if __name__ == "__main__":
    main()
