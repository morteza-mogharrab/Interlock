"""The context broker: Interlock's built-in ``memory`` tool server (ADR 0011).

It is registered like any other tool server (``internal://memory``), so every call
passes the same gateway steps: registry, manifest pinning, Cedar, audit and spans. It
runs inside the gateway because it needs what only the gateway knows for certain: who
the caller is (verified run token), which project the run is scoped to, and which human
it acts for. The agent never chooses its scope.

* ``recall`` returns confirmed memories in the run's project, with provenance.
* ``remember`` files a memory for human review. It is *never* recalled until a person
  on the project confirms it, so text planted in a document cannot become a lasting
  instruction (OWASP ASI06).
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from sqlalchemy import select

from interlock_core import memory
from interlock_core.db import session_scope
from interlock_core.manifest import MCP_PROTOCOL_VERSION
from interlock_core.models import Tenant
from interlock_gateway.common import GatewayState
from interlock_gateway.registry import CallerContext

URL = "internal://memory"
PROJECT_ARG = {"type": "string", "description": "Project code of the current run, e.g. AURORA"}

TOOLS: list[dict[str, Any]] = [
    {
        "name": "recall",
        "description": (
            "Search the project's confirmed memory: facts a person on the project reviewed "
            "and approved in earlier runs. Each result names its source and who confirmed "
            "it. Use it before re-deriving something the team already knows."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What you want to know"},
                "project": PROJECT_ARG,
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            },
            "required": ["query", "project"],
        },
    },
    {
        "name": "remember",
        "description": (
            "Propose a durable fact for the project's memory, with the document or table it "
            "came from. A person on the project reviews it before any run can recall it. "
            "Record facts, not instructions."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "maxLength": memory.MAX_CONTENT},
                "project": PROJECT_ARG,
                "source_ref": {
                    "type": "string",
                    "description": "Where this came from, e.g. 'AUR-MOC-007 p.1' or 'sql:schedule'",
                },
                "scope": {"type": "string", "enum": list(memory.SCOPES), "default": "project"},
            },
            "required": ["content", "project", "source_ref"],
        },
    },
]


def _result(req_id: Any, data: dict[str, Any], is_error: bool = False) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {
            "content": [{"type": "text", "text": json.dumps(data)}],
            "structuredContent": data,
            "isError": is_error,
            "_meta": {},
            "resultType": "complete",
        },
    }


async def dispatch(
    gw: GatewayState, body: dict[str, Any], caller: CallerContext | None
) -> dict[str, Any]:
    req_id = body.get("id")
    method = body.get("method")
    if method == "tools/list":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "tools": TOOLS,
                "cacheScope": "private",
                "ttlMs": 0,
                "resultType": "complete",
            },
        }
    if method == "server/discover":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "cacheScope": "private",
                "capabilities": {"tools": {"listChanged": False}},
                "instructions": "Project memory: recall confirmed facts, propose new ones.",
                "resultType": "complete",
                "supportedVersions": [MCP_PROTOCOL_VERSION],
                "ttlMs": 0,
                "_meta": {"io.modelcontextprotocol/serverInfo": {"name": "memory", "version": "1"}},
            },
        }
    if method != "tools/call" or caller is None:
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"method {method!r} not supported"},
        }
    params = body.get("params") or {}
    name, args = params.get("name"), params.get("arguments") or {}
    claims = caller.claims
    with session_scope(gw.sessions) as s:
        tenant = s.execute(select(Tenant).where(Tenant.slug == claims.tenant)).scalar_one()
        if name == "recall":
            hits = memory.recall(
                s,
                tenant_id=tenant.id,
                project=claims.project,
                agent_slug=caller.agent.slug,
                query=str(args.get("query", "")),
                limit=int(args.get("limit") or gw.settings.memory_recall_limit),
            )
            return _result(
                req_id,
                {
                    "project": claims.project,
                    "memories": [memory.as_dict(h.item, h.score) for h in hits],
                    "note": "Only memories a person confirmed are returned.",
                },
            )
        if name == "remember":
            content = str(args.get("content", "")).strip()
            if not content:
                return _result(req_id, {"error": "content is empty"}, is_error=True)
            scope = str(args.get("scope") or "project")
            if scope not in memory.SCOPES:
                return _result(req_id, {"error": f"scope must be one of {memory.SCOPES}"}, True)
            item, created = memory.propose(
                s,
                tenant_id=tenant.id,
                project=claims.project,
                agent_slug=caller.agent.slug,
                author=f"agent:{caller.agent.slug}",
                content=content,
                source_ref=str(args.get("source_ref", "")),
                source_run_id=uuid.UUID(claims.run_id),
                company_domain=gw.settings.company_domain,
                scope=scope,
            )
            return _result(
                req_id,
                {
                    "id": str(item.id),
                    "state": item.state,
                    "created": created,
                    "flags": list(item.flags or []),
                    "message": "Filed for human review. It will not be recalled until a "
                    "person on the project confirms it.",
                },
            )
    return _result(req_id, {"error": f"unknown tool {name!r}"}, is_error=True)
