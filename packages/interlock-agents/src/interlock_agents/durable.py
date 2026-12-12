"""Durable agent runs on Temporal (ADR 0006).

The project analyst's loop, as a Temporal workflow. Every model call and every tool call
is an activity, so the conversation so far is in the workflow's history. If the worker
dies, another worker replays the history and carries on from the last completed step:
completed tool calls are not repeated, and a step that was in flight is retried with the
same idempotency key, so the gateway returns its recorded result instead of acting twice
(ADR 0015).

When policy says a tool call needs a human, the workflow parks durably: it waits for an
``approval_decided`` signal from the control plane (and checks the approval itself every
minute, in case a signal was missed), for as long as the approval is valid. Workers and
the control plane can restart in the meantime. On approval it re-issues the exact call
with the approval id; the gateway executes it only if the arguments match what the human
approved.

Secrets never enter workflow history: activities fetch a fresh short-lived run token
from the control plane with the worker's service credential each time they need one.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ApplicationError

with workflow.unsafe.imports_passed_through():
    import anthropic
    import httpx

    from interlock_agents.analyst import FALLBACK_BETA, FALLBACK_MODELS, SYSTEM_PROMPT
    from interlock_sdk import ApprovalRequired, InterlockClient, PolicyDenied

APPROVAL_SIGNAL = "approval_decided"
SERVERS = ("documents", "sql", "email")


@dataclass
class RunInput:
    run_id: str
    project: str
    objective: str
    model: str = "claude-opus-5-5"
    effort: str = "high"
    max_turns: int = 12
    max_tokens: int = 4096
    approval_timeout_seconds: int = 86_400
    tool_timeout_seconds: int = 60


@dataclass
class ApprovalDecision:
    approval_id: str
    approved: bool
    approver: str = ""


@dataclass
class ToolCallInput:
    run_id: str
    name: str
    arguments: dict[str, Any]
    idempotency_key: str
    approval_id: str | None = None


@dataclass
class ToolCallOutput:
    status: str  # ok | error | denied | approval
    content: str
    approval_id: str | None = None
    replayed: bool = False


@dataclass
class RunState:
    turn: int = 0
    phase: str = "starting"
    waiting_for: str | None = None
    tool_calls: list[dict[str, str]] = field(default_factory=list)


# --- Workflow --------------------------------------------------------------------------

_MODEL_RETRY = RetryPolicy(maximum_attempts=4, non_retryable_error_types=["InterlockDenied"])
_TOOL_RETRY = RetryPolicy(maximum_attempts=6, initial_interval=timedelta(seconds=1))


@workflow.defn(name="AgentRunWorkflow")
class AgentRunWorkflow:
    def __init__(self) -> None:
        self._decisions: dict[str, ApprovalDecision] = {}
        self._state = RunState()

    @workflow.signal(name=APPROVAL_SIGNAL)
    def approval_decided(self, decision: ApprovalDecision) -> None:
        self._decisions[decision.approval_id] = decision

    @workflow.query
    def state(self) -> RunState:
        return self._state

    @workflow.run
    async def run(self, inp: RunInput) -> dict[str, Any]:
        try:
            result = await self._run(inp)
        except asyncio.CancelledError:
            # Kill switch or user cancel. The control plane already marked the run.
            raise
        except ApplicationError as exc:
            result = {"text": f"Stopped: {exc.message}", "stop_reason": "interlock_denied"}
        status = "succeeded" if result["stop_reason"] == "end_turn" else "failed"
        result["tool_calls"] = self._state.tool_calls
        await workflow.execute_activity(
            "complete_run",
            args=[inp.run_id, status, result],
            start_to_close_timeout=timedelta(seconds=30),
            retry_policy=RetryPolicy(maximum_attempts=20),
        )
        return result

    async def _run(self, inp: RunInput) -> dict[str, Any]:
        tools: list[dict[str, Any]] = await workflow.execute_activity(
            "discover_tools",
            args=[inp.run_id],
            start_to_close_timeout=timedelta(seconds=inp.tool_timeout_seconds),
            retry_policy=_TOOL_RETRY,
        )
        request: dict[str, Any] = {
            "model": inp.model,
            "max_tokens": inp.max_tokens,
            "system": SYSTEM_PROMPT.format(project=inp.project),
            "tools": tools,
            "output_config": {"effort": inp.effort},
        }
        if inp.model in FALLBACK_MODELS:
            request["betas"] = [FALLBACK_BETA]
            request["fallbacks"] = "default"
        messages: list[dict[str, Any]] = [{"role": "user", "content": inp.objective}]

        for turn in range(1, inp.max_turns + 1):
            self._state.turn, self._state.phase = turn, "thinking"
            response: dict[str, Any] = await workflow.execute_activity(
                "call_model",
                args=[inp.run_id, request | {"messages": messages}],
                start_to_close_timeout=timedelta(minutes=10),
                retry_policy=_MODEL_RETRY,
            )
            content = response.get("content") or []
            messages.append({"role": "assistant", "content": content})
            stop = response.get("stop_reason")
            if stop == "tool_use":
                results = []
                for block in content:
                    if block.get("type") != "tool_use":
                        continue
                    out = await self._tool(inp, block)
                    results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block["id"],
                            "content": out.content,
                            "is_error": out.status != "ok",
                        }
                    )
                messages.append({"role": "user", "content": results})
                continue
            if stop == "pause_turn":
                continue
            text = "\n".join(b.get("text", "") for b in content if b.get("type") == "text")
            return {"text": text.strip(), "stop_reason": str(stop), "turns": turn}
        return {"text": "Stopped: turn limit reached.", "stop_reason": "max_turns"}

    async def _call(self, inp: RunInput, call: ToolCallInput) -> ToolCallOutput:
        out: ToolCallOutput = await workflow.execute_activity(
            "call_tool",
            call,
            result_type=ToolCallOutput,
            start_to_close_timeout=timedelta(seconds=inp.tool_timeout_seconds),
            retry_policy=_TOOL_RETRY,
        )
        return out

    async def _tool(self, inp: RunInput, block: dict[str, Any]) -> ToolCallOutput:
        self._state.phase = f"tool {block['name']}"
        key = f"{workflow.info().workflow_id}:{block['id']}"
        call = ToolCallInput(inp.run_id, block["name"], dict(block.get("input") or {}), key)
        out = await self._call(inp, call)
        if out.status == "approval" and out.approval_id:
            out = await self._await_approval(inp, call, out.approval_id)
        self._state.tool_calls.append({"name": call.name, "status": out.status})
        return out

    async def _await_approval(
        self, inp: RunInput, call: ToolCallInput, approval_id: str
    ) -> ToolCallOutput:
        self._state.phase, self._state.waiting_for = "waiting_approval", approval_id
        await workflow.execute_activity(
            "set_run_status",
            args=[inp.run_id, "waiting_approval"],
            start_to_close_timeout=timedelta(seconds=30),
        )
        deadline = workflow.now() + timedelta(seconds=inp.approval_timeout_seconds)
        while approval_id not in self._decisions and workflow.now() < deadline:
            try:
                await workflow.wait_condition(
                    lambda: approval_id in self._decisions, timeout=timedelta(seconds=60)
                )
            except TimeoutError:
                # Belt and braces: ask the control plane in case a signal was lost.
                status: str = await workflow.execute_activity(
                    "approval_status",
                    args=[approval_id],
                    start_to_close_timeout=timedelta(seconds=30),
                )
                if status in ("approved", "rejected", "expired"):
                    self._decisions[approval_id] = ApprovalDecision(
                        approval_id, status == "approved"
                    )
        await workflow.execute_activity(
            "set_run_status",
            args=[inp.run_id, "running"],
            start_to_close_timeout=timedelta(seconds=30),
        )
        self._state.waiting_for = None
        decision = self._decisions.get(approval_id)
        if decision is None or not decision.approved:
            verdict = "expired" if decision is None else "rejected"
            return ToolCallOutput(
                "denied",
                json.dumps(
                    {
                        "status": verdict,
                        "approval_id": approval_id,
                        "message": f"A human {verdict} this action; it was not performed.",
                    }
                ),
            )
        call.approval_id = approval_id
        return await self._call(inp, call)


# --- Activities ------------------------------------------------------------------------


class Activities:
    """Activities hold the worker's only secret: its service key for the control plane."""

    def __init__(self, control_plane_url: str, gateway_url: str, worker_key: str) -> None:
        self.cp = control_plane_url.rstrip("/")
        self.gateway = gateway_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {worker_key}"}
        self._tokens: dict[str, tuple[float, str]] = {}

    async def _token(self, run_id: str) -> str:
        cached = self._tokens.get(run_id)
        if cached and cached[0] > time.time() + 60:
            return cached[1]
        async with httpx.AsyncClient(timeout=10) as http:
            r = await http.post(f"{self.cp}/v1/internal/runs/{run_id}/token", headers=self._headers)
        if r.status_code in (403, 404, 409):
            raise ApplicationError(
                f"run {run_id} cannot act: {r.text}", type="InterlockDenied", non_retryable=True
            )
        r.raise_for_status()
        data = r.json()
        self._tokens[run_id] = (time.time() + int(data["expires_in"]), data["token"])
        return str(data["token"])

    async def _post(self, path: str, body: dict[str, Any]) -> httpx.Response:
        async with httpx.AsyncClient(timeout=10) as http:
            r = await http.post(f"{self.cp}{path}", json=body, headers=self._headers)
        r.raise_for_status()
        return r

    @activity.defn(name="discover_tools")
    async def discover_tools(self, run_id: str) -> list[dict[str, Any]]:
        token = await self._token(run_id)
        tools: list[dict[str, Any]] = []
        async with InterlockClient(self.gateway, token) as client:
            for server in SERVERS:
                for spec in await client.list_tool_specs(server):
                    tools.append(
                        {
                            "name": f"{server}__{spec['name']}",
                            "description": spec["description"][:1024],
                            "input_schema": spec["input_schema"],
                        }
                    )
        return tools

    @activity.defn(name="call_model")
    async def call_model(self, run_id: str, request: dict[str, Any]) -> dict[str, Any]:
        token = await self._token(run_id)
        llm = anthropic.AsyncAnthropic(
            base_url=f"{self.gateway}/model", api_key=token, max_retries=0
        )
        try:
            message = await llm.beta.messages.create(**request)
        except anthropic.PermissionDeniedError as exc:
            raise ApplicationError(
                str(exc.message), type="InterlockDenied", non_retryable=True
            ) from exc
        finally:
            await llm.close()
        result: dict[str, Any] = message.model_dump(mode="json", exclude_none=True)
        return result

    @activity.defn(name="call_tool")
    async def call_tool(self, call: ToolCallInput) -> ToolCallOutput:
        token = await self._token(call.run_id)
        server, _, tool = call.name.partition("__")
        async with InterlockClient(self.gateway, token) as client:
            try:
                result = await client.call_tool(
                    server,
                    tool,
                    call.arguments,
                    idempotency_key=call.idempotency_key,
                    approval_id=call.approval_id,
                )
            except PolicyDenied as exc:
                body = {
                    "interlock_decision": "deny",
                    "policy_ids": exc.policy_ids,
                    "message": exc.message,
                }
                return ToolCallOutput("denied", json.dumps(body))
            except ApprovalRequired as exc:
                body = {
                    "interlock_decision": "require_approval",
                    "approval_id": exc.approval_id,
                    "message": "Waiting for a human to approve this action.",
                }
                return ToolCallOutput("approval", json.dumps(body), approval_id=exc.approval_id)
        _crash_hook(call.name)
        content = json.dumps(result.structured) if result.structured is not None else result.text
        return ToolCallOutput(
            "error" if result.is_error else "ok", content, replayed=result.replayed
        )

    @activity.defn(name="set_run_status")
    async def set_run_status(self, run_id: str, status: str) -> None:
        await self._post(f"/v1/internal/runs/{run_id}/status", {"status": status})

    @activity.defn(name="approval_status")
    async def approval_status(self, approval_id: str) -> str:
        async with httpx.AsyncClient(timeout=10) as http:
            r = await http.get(
                f"{self.cp}/v1/internal/approvals/{approval_id}", headers=self._headers
            )
        r.raise_for_status()
        return str(r.json()["status"])

    @activity.defn(name="complete_run")
    async def complete_run(self, run_id: str, status: str, result: dict[str, Any]) -> None:
        await self._post(
            f"/v1/internal/runs/{run_id}/complete", {"status": status, "result": result}
        )

    def all(self) -> list[Any]:
        return [
            self.discover_tools,
            self.call_model,
            self.call_tool,
            self.set_run_status,
            self.approval_status,
            self.complete_run,
        ]


def _crash_hook(tool_name: str) -> None:
    """Test-only fault injection: die like `kill -9` right after a side effect succeeded
    and before Temporal hears about it, the worst possible moment. Off unless both
    INTERLOCK_TEST_CRASH_AFTER_TOOL and INTERLOCK_TEST_CRASH_MARKER are set."""
    target = os.getenv("INTERLOCK_TEST_CRASH_AFTER_TOOL")
    marker = os.getenv("INTERLOCK_TEST_CRASH_MARKER")
    if target and marker and tool_name == target and not Path(marker).exists():
        Path(marker).write_text("crashed once\n")
        os._exit(137)
