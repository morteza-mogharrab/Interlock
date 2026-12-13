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
import dataclasses
import json
import os
import time
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

from temporalio import activity, workflow
from temporalio.common import RetryPolicy
from temporalio.exceptions import ActivityError, ApplicationError, ChildWorkflowError

with workflow.unsafe.imports_passed_through():
    import anthropic
    import httpx

    from interlock_agents.analyst import FALLBACK_BETA, FALLBACK_MODELS
    from interlock_agents.prompts import system_prompt
    from interlock_sdk import ApprovalRequired, InterlockClient, PolicyDenied

APPROVAL_SIGNAL = "approval_decided"
SERVERS = ("documents", "sql", "email", "memory", "changes", "code")
_READ_DOCS = ["documents/search_documents", "documents/read_document"]
_SQL = ["sql/list_tables", "sql/query"]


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
    approval_remind_seconds: int = 4 * 3600
    approval_escalate_seconds: int = 12 * 3600
    role: str = "analyst"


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
    children: list[dict[str, str]] = field(default_factory=list)


@dataclass
class Specialist:
    agent: str
    role: str
    scope: list[str]
    objective: str
    budget_usd: float = 0.25


# The status assessment's team (ADR 0017). Each specialist runs as its own child run and
# child workflow, with a token narrowed to `scope` by the control plane.
SPECIALISTS = (
    Specialist(
        "cost-analyst",
        "cost",
        list(_SQL),
        "Assess the cost position: commitments against budget by cost code, the codes "
        "most at risk, and invoices or changes that move the forecast.",
    ),
    Specialist(
        "schedule-analyst",
        "schedule",
        [*_SQL, *_READ_DOCS],
        "Assess the schedule position: milestones forecast later than baseline, which are "
        "critical, and why.",
    ),
    Specialist(
        "document-agent",
        "documents",
        [*_READ_DOCS, "memory/remember"],
        "Review open RFIs, management-of-change records, minutes and vendor documents for "
        "open issues and pending changes.",
    ),
)


# --- Workflows -------------------------------------------------------------------------

_MODEL_RETRY = RetryPolicy(maximum_attempts=4, non_retryable_error_types=["InterlockDenied"])
_TOOL_RETRY = RetryPolicy(maximum_attempts=6, initial_interval=timedelta(seconds=1))
_SHORT = timedelta(seconds=30)


class _AgentLoop:
    """The model/tool loop shared by every durable agent workflow."""

    def __init__(self) -> None:
        self._decisions: dict[str, ApprovalDecision] = {}
        self._state = RunState()

    async def _loop(self, inp: RunInput, objective: str) -> dict[str, Any]:
        # Discovery opens a session on every tool server, so it is not held to the
        # timeout of one tool call: a short tool timeout made it fail under load.
        tools: list[dict[str, Any]] = await workflow.execute_activity(
            "discover_tools",
            args=[inp.run_id],
            start_to_close_timeout=max(timedelta(seconds=inp.tool_timeout_seconds), _SHORT),
            retry_policy=_TOOL_RETRY,
        )
        request: dict[str, Any] = {
            "model": inp.model,
            "max_tokens": inp.max_tokens,
            "system": system_prompt(inp.role, inp.project),
            "tools": tools,
            "output_config": {"effort": inp.effort},
        }
        if inp.model in FALLBACK_MODELS:
            request["betas"] = [FALLBACK_BETA]
            request["fallbacks"] = "default"
        messages: list[dict[str, Any]] = [{"role": "user", "content": objective}]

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

    async def _complete(self, inp: RunInput, result: dict[str, Any]) -> dict[str, Any]:
        status = "succeeded" if result.get("stop_reason") == "end_turn" else "failed"
        result["tool_calls"] = self._state.tool_calls
        await workflow.execute_activity(
            "complete_run",
            args=[inp.run_id, status, result],
            start_to_close_timeout=_SHORT,
            retry_policy=RetryPolicy(maximum_attempts=20),
        )
        return result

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
        """Park until a human decides. Remind the approvers, then escalate (ADR 0016)."""
        self._state.phase, self._state.waiting_for = "waiting_approval", approval_id
        await workflow.execute_activity(
            "set_run_status", args=[inp.run_id, "waiting_approval"], start_to_close_timeout=_SHORT
        )
        started = workflow.now()
        deadline = started + timedelta(seconds=inp.approval_timeout_seconds)
        remind_at = started + timedelta(seconds=inp.approval_remind_seconds)
        escalate_at = started + timedelta(seconds=inp.approval_escalate_seconds)
        reminded = escalated = False
        while approval_id not in self._decisions and workflow.now() < deadline:
            now = workflow.now()
            upcoming = [deadline, now + timedelta(seconds=60)]
            if not reminded:
                upcoming.append(remind_at)
            if not escalated:
                upcoming.append(escalate_at)
            wait = max(min(upcoming) - now, timedelta(seconds=1))
            try:
                await workflow.wait_condition(lambda: approval_id in self._decisions, timeout=wait)
                break
            except TimeoutError:
                pass
            now = workflow.now()
            if not reminded and now >= remind_at:
                reminded = True
                await workflow.execute_activity(
                    "follow_up_approval",
                    args=[approval_id, "remind"],
                    start_to_close_timeout=_SHORT,
                )
            if not escalated and now >= escalate_at:
                escalated = True
                await workflow.execute_activity(
                    "follow_up_approval",
                    args=[approval_id, "escalate"],
                    start_to_close_timeout=_SHORT,
                )
            # Belt and braces: ask the control plane in case a signal was lost.
            status: str = await workflow.execute_activity(
                "approval_status", args=[approval_id], start_to_close_timeout=_SHORT
            )
            if status in ("approved", "rejected", "expired"):
                self._decisions[approval_id] = ApprovalDecision(approval_id, status == "approved")
        await workflow.execute_activity(
            "set_run_status", args=[inp.run_id, "running"], start_to_close_timeout=_SHORT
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


@workflow.defn(name="AgentRunWorkflow")
class AgentRunWorkflow(_AgentLoop):
    @workflow.signal(name=APPROVAL_SIGNAL)
    def approval_decided(self, decision: ApprovalDecision) -> None:
        self._decisions[decision.approval_id] = decision

    @workflow.query
    def state(self) -> RunState:
        return self._state

    @workflow.run
    async def run(self, inp: RunInput) -> dict[str, Any]:
        try:
            result = await self._loop(inp, inp.objective)
        except ApplicationError as exc:
            result = {"text": f"Stopped: {exc.message}", "stop_reason": "interlock_denied"}
        return await self._complete(inp, result)


@workflow.defn(name="StatusAssessmentWorkflow")
class StatusAssessmentWorkflow(_AgentLoop):
    """A coordinator delegates to specialists, then writes one assessment (ADR 0017).

    Each specialist is a child run (created by the control plane under the delegation
    rules: allow-listed agent, subset of tools, same project and human, smaller budget)
    executed as a child workflow. If the coordinator is cancelled, its children are too.
    """

    @workflow.signal(name=APPROVAL_SIGNAL)
    def approval_decided(self, decision: ApprovalDecision) -> None:
        self._decisions[decision.approval_id] = decision

    @workflow.query
    def state(self) -> RunState:
        return self._state

    async def _specialist(self, inp: RunInput, spec: Specialist) -> dict[str, Any]:
        try:
            child: dict[str, Any] = await workflow.execute_activity(
                "delegate",
                args=[inp.run_id, spec.agent, spec.scope, spec.objective, spec.budget_usd],
                start_to_close_timeout=_SHORT,
                retry_policy=RetryPolicy(
                    maximum_attempts=5, non_retryable_error_types=["InterlockDenied"]
                ),
            )
        except ActivityError as exc:
            return {
                "agent": spec.agent,
                "role": spec.role,
                "status": "refused",
                "text": f"Delegation refused: {exc.cause or exc}",
            }
        self._state.children.append({"agent": spec.agent, "run_id": child["run_id"]})
        child_input = RunInput(
            run_id=child["run_id"],
            project=inp.project,
            objective=spec.objective,
            model=inp.model,
            effort=inp.effort,
            max_turns=inp.max_turns,
            max_tokens=inp.max_tokens,
            approval_timeout_seconds=inp.approval_timeout_seconds,
            tool_timeout_seconds=inp.tool_timeout_seconds,
            approval_remind_seconds=inp.approval_remind_seconds,
            approval_escalate_seconds=inp.approval_escalate_seconds,
            role=spec.role,
        )
        try:
            result: dict[str, Any] = await workflow.execute_child_workflow(
                "AgentRunWorkflow", child_input, id=child["workflow_id"]
            )
        except ChildWorkflowError as exc:
            result = {"text": f"Specialist failed: {exc.cause or exc}", "stop_reason": "error"}
        return {
            "agent": spec.agent,
            "role": spec.role,
            "run_id": child["run_id"],
            "status": "succeeded" if result.get("stop_reason") == "end_turn" else "failed",
            "text": str(result.get("text", "")),
        }

    @workflow.run
    async def run(self, inp: RunInput) -> dict[str, Any]:
        self._state.phase = "delegating"
        reports = await asyncio.gather(*(self._specialist(inp, s) for s in SPECIALISTS))
        sections = "\n\n".join(
            f"### {r['role'].title()} report ({r['agent']}, {r['status']})\n{r['text']}"
            for r in reports
        )
        objective = f"{inp.objective}\n\nSpecialist reports:\n\n{sections}"
        coordinator = dataclasses.replace(inp, role="coordinator")
        try:
            result = await self._loop(coordinator, objective)
        except ApplicationError as exc:
            result = {"text": f"Stopped: {exc.message}", "stop_reason": "interlock_denied"}
        result["specialists"] = list(reports)
        return await self._complete(inp, result)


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
        """Tools this run may see, from every server at once (one MCP session each)."""
        token = await self._token(run_id)

        async def one(server: str) -> list[dict[str, Any]]:
            try:
                async with InterlockClient(self.gateway, token) as client:
                    specs = await client.list_tool_specs(server)
            except Exception as exc:  # not registered here, or not visible to this run
                activity.logger.info("no tools from %s: %s", server, exc)
                return []
            return [
                {
                    "name": f"{server}__{spec['name']}",
                    "description": spec["description"][:1024],
                    "input_schema": spec["input_schema"],
                }
                for spec in specs
            ]

        found = await asyncio.gather(*(one(server) for server in SERVERS))
        return [tool for tools in found for tool in tools]  # SERVERS order, as before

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

    @activity.defn(name="delegate")
    async def delegate(
        self, run_id: str, agent: str, scope: list[str], objective: str, budget_usd: float
    ) -> dict[str, Any]:
        body = {"agent": agent, "scope": scope, "objective": objective, "budget_usd": budget_usd}
        async with httpx.AsyncClient(timeout=10) as http:
            r = await http.post(
                f"{self.cp}/v1/internal/runs/{run_id}/children", json=body, headers=self._headers
            )
        if r.status_code in (400, 403, 404, 409):
            raise ApplicationError(
                f"delegation to {agent} refused: {r.text}",
                type="InterlockDenied",
                non_retryable=True,
            )
        r.raise_for_status()
        return dict(r.json())

    @activity.defn(name="follow_up_approval")
    async def follow_up_approval(self, approval_id: str, step: str) -> dict[str, Any]:
        r = await self._post(f"/v1/internal/approvals/{approval_id}/follow-up", {"step": step})
        return dict(r.json())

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
            self.delegate,
            self.follow_up_approval,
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
