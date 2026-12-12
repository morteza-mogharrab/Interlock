"""Shared HTTP wiring for the reference tool servers."""

from __future__ import annotations

import os

import uvicorn
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette


def build_app(server: MCPServer) -> Starlette:
    """Stateless Streamable HTTP with JSON responses (MCP 2026-07-28).

    DNS-rebinding protection stays on. In Compose, set ``INTERLOCK_ALLOWED_HOSTS`` to the
    service names the gateway uses, for example ``documents:9101``.
    """
    hosts = os.getenv("INTERLOCK_ALLOWED_HOSTS", "localhost:*,127.0.0.1:*")
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[h.strip() for h in hosts.split(",") if h.strip()],
    )
    return server.streamable_http_app(
        json_response=True, stateless_http=True, transport_security=security
    )


def serve(app: Starlette, default_port: int) -> None:
    uvicorn.run(
        app,
        host=os.getenv("INTERLOCK_HOST", "127.0.0.1"),
        port=int(os.getenv("INTERLOCK_PORT", str(default_port))),
    )
