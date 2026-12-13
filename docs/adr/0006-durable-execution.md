# 0006. Durable execution with Temporal

- Status: accepted (implemented in Phase 2)
- Date: 2026-12-12 (Phase 0, revised in Phase 2)

## Context
Runs must survive crashes and wait days for approvers without repeating side effects.
Temporal is the common choice in 2026 and integrates with the major agent SDKs.

## Decision
A durable run is one Temporal workflow (`AgentRunWorkflow`, id `run-<run_id>`). Every
model call and every tool call is an activity, so the conversation so far lives in the
workflow's history; a replacement worker replays it and continues from the last
completed step.

- **Idempotency.** Each tool activity carries the key `<workflow_id>:<tool_use_id>`. The
  tool_use id comes from model output recorded in history, so a retry after a crash
  carries the same key and the gateway replays the recorded result (ADR 0015).
- **Approvals.** On `require_approval` the workflow sets the run to `waiting_approval`
  and waits for an `approval_decided` Signal from the control plane, for as long as the
  approval is valid. It also asks the control plane every minute, in case a signal was
  lost. On approval it re-issues the exact call with the approval id; the gateway runs
  it only if the arguments match (ADR 0004). Rejection or expiry becomes a tool result
  the model sees ("a human rejected this action; it was not performed").
- **No secrets in history.** The start input is run id, project, objective, model,
  effort and limits. Activities fetch a fresh short-lived run token from
  `POST /v1/internal/runs/{id}/token` with the worker's service key, per step. Once the
  run ends or its agent is suspended, the answer is 409 and the activity fails
  non-retryably.
- **Encrypted history.** With `INTERLOCK_TEMPORAL_PAYLOAD_KEY` set, the control plane and
  workers encrypt every payload with AES-256-GCM (`interlock_core.temporal.AesGcmCodec`)
  before it leaves the process. The Temporal server stores ciphertext only.
- **Kill switch and cancel.** Suspending an agent marks its active runs cancelled and
  cancels their workflows; cancelling a run cancels its workflow. Even a step already in
  flight fails at its next token request or at the gateway's kill-switch check.
- **System of record.** The `run` table (status, cost, result) and `audit_event` stay the
  queryable record; Temporal is the execution engine. The worker reports status and the
  final result through internal control-plane routes; the result is hashed in audit.

## Consequences
- The Compose stack gains a Temporal dev server (in-memory; Temporal UI on
  `localhost:8233`), an `interlock-worker` service on the `agents` and `temporal`
  networks, and a `temporal` internal network.
- Workers hold exactly one secret, their control-plane service key. They never see
  provider keys or tool credentials.
- Workflow code must stay deterministic: model and tool calls only as activities, time
  from `workflow.now()`. Workflow modules pass HTTP and SDK libraries through the
  sandbox explicitly (`interlock_agents.worker.RESTRICTIONS`).
- Non-durable runs (the CLI's in-process loop) still work for development and tests.
- Production needs a real Temporal cluster or Temporal Cloud with mTLS (Phase 5).
