"""A thin wrapper over the official MCP client that talks to the AgentOS gateway.

Agents never hold tool credentials. They hold one short-lived run token and send every
tool call to ``{gateway}/mcp/{server}``. The gateway decides; this SDK turns its
structured refusals into Python exceptions so agent code can handle them explicitly.
"""

from __future__ import annotations

from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any

import httpx2
from mcp.client.client import Client
from mcp.client.streamable_http import streamable_http_client


class AgentOSError(Exception):
    pass


@dataclass
class PolicyDenied(AgentOSError):
    tool: str
    policy_ids: list[str]
    audit_id: str
    message: str

    def __str__(self) -> str:
        return f"{self.tool} denied by {', '.join(self.policy_ids) or 'default deny'}"


@dataclass
class ApprovalRequired(AgentOSError):
    tool: str
    approval_id: str
    policy_ids: list[str]
    audit_id: str

    def __str__(self) -> str:
        return f"{self.tool} needs approval (request {self.approval_id})"


@dataclass
class ToolResult:
    tool: str
    text: str
    structured: dict[str, Any] | None
    is_error: bool
    trust: str = "untrusted"
    meta: dict[str, Any] = field(default_factory=dict)


class AgentOSClient:
    """Usage::

    async with AgentOSClient("http://localhost:8080", token) as aos:
        tools = await aos.list_tools("documents")
        result = await aos.call_tool("documents", "read_document", {...})
    """

    def __init__(self, gateway_url: str, run_token: str, *, timeout: float = 30.0) -> None:
        self._gateway = gateway_url.rstrip("/")
        self._token = run_token
        self._timeout = timeout
        self._stack = AsyncExitStack()
        self._clients: dict[str, Client] = {}
        self._http: httpx2.AsyncClient | None = None

    async def __aenter__(self) -> AgentOSClient:
        self._http = await self._stack.enter_async_context(
            httpx2.AsyncClient(
                headers={"Authorization": f"Bearer {self._token}"},
                timeout=self._timeout,
            )
        )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        await self._stack.aclose()
        self._clients.clear()

    async def _client(self, server: str) -> Client:
        if server not in self._clients:
            if self._http is None:
                raise AgentOSError("use AgentOSClient as an async context manager")
            transport = streamable_http_client(
                f"{self._gateway}/mcp/{server}", http_client=self._http
            )
            self._clients[server] = await self._stack.enter_async_context(Client(transport))
        return self._clients[server]

    async def list_tools(self, server: str) -> list[str]:
        client = await self._client(server)
        result = await client.list_tools()
        return [t.name for t in result.tools]

    async def call_tool(self, server: str, tool: str, arguments: dict[str, Any]) -> ToolResult:
        client = await self._client(server)
        result = await client.call_tool(tool, arguments)
        structured = result.structured_content
        meta = dict(result.meta or {})
        text = "\n".join(getattr(c, "text", "") for c in result.content)
        full = f"{server}/{tool}"
        decision = (structured or {}).get("agentos_decision")
        if result.is_error and decision == "deny":
            raise PolicyDenied(full, list(structured["policy_ids"]), structured["audit_id"], text)
        if result.is_error and decision == "require_approval":
            raise ApprovalRequired(
                full,
                structured["approval_id"],
                list(structured["policy_ids"]),
                structured["audit_id"],
            )
        return ToolResult(
            tool=full,
            text=text,
            structured=structured,
            is_error=bool(result.is_error),
            trust=str(meta.get("io.agentos/trust", "untrusted")),
            meta=meta,
        )
