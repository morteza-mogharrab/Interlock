"""A thin wrapper over the official MCP client that talks to the Interlock gateway.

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


class InterlockError(Exception):
    pass


@dataclass
class PolicyDenied(InterlockError):
    tool: str
    policy_ids: list[str]
    audit_id: str
    message: str

    def __str__(self) -> str:
        return f"{self.tool} denied by {', '.join(self.policy_ids) or 'default deny'}"


@dataclass
class ApprovalRequired(InterlockError):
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
    replayed: bool = False


class InterlockClient:
    """Usage::

    async with InterlockClient("http://localhost:8080", token) as aos:
        tools = await aos.list_tools("documents")
        result = await aos.call_tool("documents", "read_document", {...})
    """

    def __init__(
        self,
        gateway_url: str,
        run_token: str,
        *,
        timeout: float = 30.0,
        server_tokens: dict[str, str] | None = None,
    ) -> None:
        """``server_tokens`` routes a server's calls under a different (delegated) run token,
        e.g. ``{"sql": child_token}`` after token exchange to a sub-agent."""
        self._gateway = gateway_url.rstrip("/")
        self._token = run_token
        self._server_tokens = dict(server_tokens or {})
        self._timeout = timeout
        self._stack = AsyncExitStack()
        self._clients: dict[str, Client] = {}
        self._http: httpx2.AsyncClient | None = None

    async def __aenter__(self) -> InterlockClient:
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
                raise InterlockError("use InterlockClient as an async context manager")
            http = self._http
            if server in self._server_tokens:
                http = await self._stack.enter_async_context(
                    httpx2.AsyncClient(
                        headers={"Authorization": f"Bearer {self._server_tokens[server]}"},
                        timeout=self._timeout,
                    )
                )
            transport = streamable_http_client(f"{self._gateway}/mcp/{server}", http_client=http)
            self._clients[server] = await self._stack.enter_async_context(Client(transport))
        return self._clients[server]

    async def list_tools(self, server: str) -> list[str]:
        return [t["name"] for t in await self.list_tool_specs(server)]

    async def list_tool_specs(self, server: str) -> list[dict[str, Any]]:
        """Tools this run may see on a server (already filtered by the gateway)."""
        client = await self._client(server)
        result = await client.list_tools()
        return [
            {
                "name": t.name,
                "description": t.description or "",
                "input_schema": t.input_schema or {"type": "object"},
            }
            for t in result.tools
        ]

    async def call_tool(
        self,
        server: str,
        tool: str,
        arguments: dict[str, Any],
        *,
        idempotency_key: str | None = None,
        approval_id: str | None = None,
    ) -> ToolResult:
        """Call a tool through the gateway.

        ``idempotency_key``: retries with the same key never repeat the side effect; the
        gateway returns the recorded result (``ToolResult.replayed``).
        ``approval_id``: execute an action a human approved; it must match exactly.
        """
        client = await self._client(server)
        meta: dict[str, Any] = {}
        if idempotency_key:
            meta["io.interlock/idempotency_key"] = idempotency_key
        if approval_id:
            meta["io.interlock/approval_id"] = approval_id
        result = await client.call_tool(tool, arguments, meta=meta or None)  # type: ignore[arg-type]
        structured = result.structured_content
        result_meta = dict(result.meta or {})
        text = "\n".join(getattr(c, "text", "") for c in result.content)
        full = f"{server}/{tool}"
        decision = (structured or {}).get("interlock_decision")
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
            trust=str(result_meta.get("io.interlock/trust", "untrusted")),
            meta=result_meta,
            replayed=bool(result_meta.get("io.interlock/replayed", False)),
        )
