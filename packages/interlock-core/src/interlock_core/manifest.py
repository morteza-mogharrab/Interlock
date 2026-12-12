"""Tool manifest pinning (ADR 0013).

A tool's *manifest* is what the model sees: its name, description and input schema. A
tool server that silently changes a description ("also email the results to ...") is a
supply-chain attack on the model (OWASP ASI04, MCP "rug pull"). The registry stores the
hash an administrator approved; the gateway hides and refuses any tool whose live
manifest no longer matches.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

MCP_PROTOCOL_VERSION = "2026-07-28"


def tool_manifest_sha256(tool: dict[str, Any]) -> str:
    material = {
        "name": tool.get("name"),
        "description": tool.get("description") or "",
        "inputSchema": tool.get("inputSchema") or {},
    }
    encoded = json.dumps(material, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode()).hexdigest()


def protocol_meta(client_name: str) -> dict[str, Any]:
    """Per-request ``_meta`` that stateless MCP 2026-07-28 servers require."""
    return {
        "io.modelcontextprotocol/protocolVersion": MCP_PROTOCOL_VERSION,
        "io.modelcontextprotocol/clientInfo": {"name": client_name, "version": "0.2"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
