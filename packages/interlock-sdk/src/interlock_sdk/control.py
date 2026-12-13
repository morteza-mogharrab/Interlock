"""A small client for the control plane, for agents that start their own runs.

The person (or service) who wants work done signs in; this client uses their bearer
token to start a run and gets back a short-lived run token for the agent. The agent then
talks only to the gateway through :class:`interlock_sdk.InterlockClient`.
"""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from types import TracebackType
from typing import Any

import httpx2


class ControlPlaneError(Exception):
    pass


@dataclass
class StartedRun:
    run_id: str
    token: str


class ControlPlane:
    """Usage::

    async with ControlPlane("http://localhost:8000", person_token) as cp:
        run = await cp.start_run("stores-agent", "HARBOUR", "Reserve spares for work order 88")
        async with InterlockClient(gateway, run.token) as tools:
            ...
        await cp.finish(run.run_id)
    """

    def __init__(self, url: str, token: str, *, timeout: float = 30.0) -> None:
        self._url = url.rstrip("/")
        self._token = token
        self._timeout = timeout
        self._http: httpx2.AsyncClient | None = None

    async def __aenter__(self) -> ControlPlane:
        self._http = httpx2.AsyncClient(
            base_url=self._url,
            headers={"Authorization": f"Bearer {self._token}"},
            timeout=self._timeout,
        )
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._http is not None:
            await self._http.aclose()

    async def _call(self, method: str, path: str, **kw: Any) -> Any:
        if self._http is None:
            raise ControlPlaneError("use ControlPlane as an async context manager")
        r = await self._http.request(method, path, **kw)
        if r.status_code >= 400:
            raise ControlPlaneError(f"{method} {path}: HTTP {r.status_code}: {r.text[:300]}")
        return r.json() if r.content else None

    async def start_run(
        self, agent_slug: str, project: str, objective: str, *, budget_usd: float = 1.0
    ) -> StartedRun:
        body = {
            "agent_slug": agent_slug,
            "project": project,
            "objective": objective,
            "budget_usd": budget_usd,
        }
        out = await self._call("POST", "/v1/runs", json=body)
        return StartedRun(run_id=str(out["run_id"]), token=str(out["token"]))

    async def run(self, run_id: str) -> dict[str, Any]:
        return dict(await self._call("GET", f"/v1/runs/{run_id}"))

    async def wait_for_decision(
        self, run_id: str, approval_id: str, *, timeout: float = 600.0, poll: float = 1.0
    ) -> None:
        """Wait until a person has decided an approval this run asked for. Retry the call
        with ``approval_id`` afterwards: the gateway runs it only if it was approved."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state = await self.run(run_id)
            if approval_id not in {str(a) for a in state.get("pending_approvals", [])}:
                return
            await asyncio.sleep(poll)
        raise ControlPlaneError(f"approval {approval_id} was not decided within {timeout:g} s")

    async def finish(self, run_id: str, status: str = "succeeded") -> None:
        await self._call("POST", f"/v1/runs/{run_id}/finish", json={"status": status})
