"""Temporal worker for durable agent runs.

    interlock-worker            # reads INTERLOCK_* settings from the environment

The worker holds one secret, its service key for the control plane
(INTERLOCK_WORKER_API_KEY). It never sees provider keys or tool credentials: every
model and tool call goes through the gateway with a short-lived run token that the
control plane mints per run.
"""

from __future__ import annotations

import asyncio
import logging
import os
import signal

from temporalio.client import Client
from temporalio.worker import Worker
from temporalio.worker.workflow_sandbox import SandboxedWorkflowRunner, SandboxRestrictions

from interlock_agents.durable import Activities, AgentRunWorkflow, StatusAssessmentWorkflow
from interlock_core.config import Settings
from interlock_core.temporal import connect

log = logging.getLogger("interlock.worker")

# The workflow module also defines activities, which import HTTP and SDK libraries. The
# workflow code never calls them; passing them through keeps the sandbox from
# re-importing them per workflow run.
RESTRICTIONS = SandboxRestrictions.default.with_passthrough_modules(
    "anthropic",
    "httpx",
    "httpx2",
    "httpcore",
    "mcp",
    "interlock_sdk",
    "interlock_agents.analyst",
    "interlock_agents.prompts",
)


def build_worker(client: Client, settings: Settings) -> Worker:
    activities = Activities(
        control_plane_url=os.getenv("INTERLOCK_CP_URL", "http://control-plane:8000"),
        gateway_url=os.getenv("INTERLOCK_GATEWAY_URL", "http://gateway:8080"),
        worker_key=settings.worker_api_key,
    )
    return Worker(
        client,
        task_queue=settings.temporal_task_queue,
        workflows=[AgentRunWorkflow, StatusAssessmentWorkflow],
        activities=activities.all(),
        workflow_runner=SandboxedWorkflowRunner(restrictions=RESTRICTIONS),
    )


async def run_worker(settings: Settings | None = None) -> None:
    settings = settings or Settings()
    if not settings.temporal_address:
        raise SystemExit("INTERLOCK_TEMPORAL_ADDRESS is not set")
    if not settings.worker_api_key:
        raise SystemExit("INTERLOCK_WORKER_API_KEY is not set")
    client = await connect(settings)
    worker = build_worker(client, settings)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)
    log.info("worker polling %s on %s", settings.temporal_task_queue, settings.temporal_address)
    async with worker:
        await stop.wait()


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    asyncio.run(run_worker())


if __name__ == "__main__":
    main()
