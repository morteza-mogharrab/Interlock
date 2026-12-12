# Phase 2 report: durable tasks and approval

**Gate:** a worker killed mid-run completes without duplicate side effects; an approval
survives a restart; the kill switch acts in under 5 seconds. **Result: met.** 149 tests
pass on SQLite and on PostgreSQL 16 (one PostgreSQL-only test is skipped on SQLite),
including 7 against a real Temporal server with real worker processes; `ruff`,
`mypy --strict` and the console's `tsc` build are clean.

## Gate evidence

| Gate clause | Proved by |
| --- | --- |
| Worker killed mid-run, no duplicate side effects | `test_durable.py::test_worker_crash_after_side_effect_does_not_repeat_it`: the worker process exits 137 right after the email tool wrote a draft and before Temporal recorded the step. A new worker resumes; exactly one draft exists; the audit shows the second attempt as `idempotent-replay` with the same key |
| Approval survives restart | `test_durable.py::test_approval_wait_survives_worker_restart`: the run parks on `require_approval`, the worker is killed (SIGKILL), the approver decides while no worker runs, a new worker resumes, exactly one email is sent, audit records the approver |
| Kill switch < 5 s | `test_effects.py::test_kill_switch_takes_effect_within_the_cache_window` (gateway refuses within the 0.5 s test cache window; default 2 s), `test_durable.py::test_kill_switch_cancels_a_parked_durable_run` (run cancelled and workflow cancelled within 5 s), `test_durable_api.py::test_kill_switch_cancels_active_durable_runs` (no more run tokens) |
| Approvals cannot be stretched | `test_effects.py`: grant bound to the exact arguments, to the run, single use, rejected and expired grants do nothing, an expired approval cannot be decided |
| No overspend under concurrency | `test_effects.py::test_concurrent_reservations_never_exceed_the_budget` (8 threads race for a budget that fits 3) |
| No secrets in workflow history | `test_durable_api.py::test_durable_run_starts_a_workflow_and_returns_no_token` (start input is ids and limits only), `test_durable.py::test_workflow_history_is_encrypted` (every payload in the server's history is AES-GCM ciphertext; no project names or addresses in clear) |

## What was built

| Area | Delivered | ADR |
| --- | --- | --- |
| Durable runs | `AgentRunWorkflow` (model and tool calls as activities), `interlock-worker`, encrypted payload codec, internal control-plane routes for tokens, status, completion and approval status | 0006 |
| Exactly-once effects | `tool_call_record` ledger at the gateway: replay, key reuse refused, in-flight refused, stale takeover; key forwarded to tools; email tool deduplicates by key | 0015 |
| Approvals | Argument hash, expiry, single-use consumption, reuse of a pending approval for retries; Signal to the workflow on decision; periodic fallback check; inbox shows raw arguments | 0004 |
| Budgets and limits | Reservations against `max_tokens` with a conditional update, settle to real cost; per-run and per-agent sliding-window rate limits (HTTP 429 for model calls, `deny` for tools) | 0012 |
| Kill switch | Caller cache bounded to 2 s; suspend cancels active runs and their workflows; user cancel cancels the workflow; no tokens for stopped runs | 0005 |
| Control plane | `POST /v1/runs` with `durable`, `GET /v1/runs`, richer run detail (result, workflow, pending approvals), CORS for the console | |
| Console | React + TypeScript + Vite; Keycloak PKCE or dev keys; runs, run detail with decisions, approvals inbox, audit with chain verify, agents with kill switch, policies | |
| Compose | `temporal` (dev server, UI on 8233), `worker`, `console` (nginx, unprivileged), `temporal` internal network; `make demo2`, `make restart-worker`, `make console` | 0009 |
| Agent CLI | `interlock-agent --durable` starts a durable run and follows it | |
| Migration 0003 | `tool_call_record`; run `reserved_usd`, `workflow_id`, `result`, money columns widened to Numeric(12, 6); approval `args_sha256`, `consumed_at`, `consumed_key`; downgrades cleanly | |

## Deviations from the implementation plan (and why)

- **Idempotency lives in the gateway, not in each tool.** Every side effect already
  passes through the gateway, so one ledger covers every tool, present and future. Tools
  still receive the key for their own defence in depth.
- **Approval is re-checked at execution time, not trusted from the workflow.** The
  workflow only carries the approval id; the gateway verifies run, action, argument hash,
  expiry and single use. A compromised worker cannot turn one approval into two actions.
- **The Compose Temporal server is the in-memory dev server.** It proves the worker side
  of the gate. A persistent cluster is deployment work for Phase 5.
- **Console policy editor deferred.** The console shows policies read-only; the editor
  with a simulator is more useful once Phase 3 adds delegation-of-authority thresholds.

## Known gaps (tracked)
See the end of the [threat model](threat-model.md). The main ones: rate limits per
gateway process, keys from environment variables until a secrets manager, in-memory
Temporal in Compose.

## Verification notes (honest)
- Verified here: the full test suite on SQLite and PostgreSQL 16; the durable tests
  against Temporal CLI 1.10.2's dev server with the worker as a separate OS process that
  is really killed; the `make demo2` script (without the Compose restart step) inside the
  test suite; migration 0003 up and down; `npm run build` of the console; the console in headless
  Chrome against the full stack (PM starts a durable run, it parks for approval, the
  controls lead approves in the inbox, the run page shows success and the audit chain
  verifies), signed in with dev keys.
- Not verified here: `docker compose up` itself (no Docker daemon in the build
  environment; the Compose file is validated with `docker compose config`), Keycloak sign-in from the console
  (dev keys were used), and calls to the real Anthropic API.
