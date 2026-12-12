"""``changes`` MCP server (simulated ERP): submit change orders against a project budget.

Writes to a local outbox (``change_orders.jsonl``), never a real system. Whether a change
order may be submitted, and who must approve it first, is decided by the gateway's
delegation-of-authority policies (ADR 0016), not by this server.
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from mcp.server.mcpserver import Context, MCPServer

from interlock_tools.email_tool import _idempotency_key, _outbox
from interlock_tools.serving import build_app, serve

server = MCPServer(
    "changes",
    instructions="Submit change orders to the project's cost system. Large amounts need approval.",
)
KIND = "change_orders"


@server.tool()
def submit_change_order(
    project: str, cost_code: str, amount_cad: int, description: str, ctx: Context
) -> dict[str, Any]:
    """Submit a change order that adds ``amount_cad`` to a cost code's budget (simulated)."""
    key = _idempotency_key(ctx)
    path = _outbox() / f"{KIND}.jsonl"
    if key and path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            if record.get("idempotency_key") == key:
                return {"id": record["id"], "status": "submitted", "deduplicated": True}
    record = {
        "id": f"CO-{uuid.uuid4().hex[:8].upper()}",
        "idempotency_key": key,
        "project": project.upper(),
        "cost_code": cost_code,
        "amount_cad": int(amount_cad),
        "description": description,
        "at": datetime.now(UTC).isoformat(),
    }
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")
    return {"id": record["id"], "status": "submitted", "amount_cad": record["amount_cad"]}


app = build_app(server)


def main() -> None:
    serve(app, default_port=9104)


if __name__ == "__main__":
    main()
