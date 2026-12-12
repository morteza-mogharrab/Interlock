# Phase 4 report: hardening and evaluation

**Gate:** red-team suite (ASI01 to ASI10) blocked or escalated; evals in CI (v0.9).
**Result: met.** 62 automated red-team cases, five to eight per OWASP agentic risk, all
hold (`make redteam`, and `scripts/redteam.py --require-all` in CI). The status
assessment is graded against ground truth computed from the synthetic data on ten checks
and scores 1.00, in the test suite and in CI against the Compose stack. 236 tests pass on
PostgreSQL 16 (235 plus one PostgreSQL-only test skipped on SQLite), including the
Temporal tests against a real dev server with the worker as a separate process; `ruff`,
`mypy --strict` and the console build are clean.

## Gate evidence

| Gate clause | Proved by |
| --- | --- |
| Every ASI risk has attacks that are blocked or escalated | [evals/redteam/cases.yaml](../evals/redteam/cases.yaml): 62 cases, each naming the test that performs the attack; `scripts/redteam.py --require-all` fails on a missing, skipped or failing case; `tests/test_catalogue.py` requires at least five per risk and checks every pointer resolves |
| Model-written code cannot escape (ASI05) | `test_hardening.py::test_sandbox_refuses_network_files_processes_and_imports`, `test_sandbox_enforces_time_memory_and_size`, `test_code_tool_through_the_gateway`; `test_redteam.py::test_sandboxed_code_sees_no_secrets`, `test_sandboxed_code_cannot_spawn_signal_or_escape` |
| A hijacked agent is stopped and someone is told (ASI01, ASI10) | `test_hardening.py::test_a_run_that_keeps_getting_denied_is_stopped`, `test_repeated_stops_flag_the_agent_and_can_suspend_it`, `test_occasional_denials_do_not_stop_a_run`; `test_phase4_durable.py::test_phase4_demo_script` (the seventh attempt is refused before policy, run cancelled with `stop_reason: anomaly`, owner notified) |
| Oversized and poisoned payloads (ASI01, ASI08) | `test_hardening.py::test_oversized_requests_are_refused`, `test_oversized_results_are_withheld`, `test_injection_in_tool_results_is_flagged_not_hidden` |
| Notifications go only to the people who may decide | `test_hardening.py::test_new_approvals_notify_the_people_who_can_decide` (CAD 420,000: the director, not the lead, not the requester; no amount in the notification), `test_webhook_failures_never_break_the_action`, `test_people_see_their_own_notifications` |
| Evals in CI | `test_evals.py` (each planted mistake fails its own check), `test_phase4_durable.py::test_live_assessment_passes_every_eval_check`; CI runs the grader on a saved assessment in the `check` job and `run_evals.py --runs 2` against the Compose stack, uploading `eval-report.json` |

## What was built

| Area | Delivered | ADR |
| --- | --- | --- |
| Code sandbox | `code` MCP server (`code/run_python`): fresh `python -I -S -B` per call, empty environment, temp directory, rlimits, wall timeout, audit-hook allow-list, `setsid`; Compose `tool-code` on an internal `sandbox` network with pids, memory and CPU limits; gVisor overlay for code, SQL, worker and agent | 0020 |
| Gateway hardening | 413 for MCP and model requests over the limit; results over the limit withheld and flagged; injection flags in `_meta["io.interlock/flags"]` and `audit.detail.result_flags` | 0018 |
| Anomaly stops | `interlock_core.anomaly`: deny burst stops the run and its children (`run/auto-stop`); repeated stops flag the agent (`agent/anomaly`), optional suspend | 0019 |
| Notifications | `interlock_core.notify`: approval requested, reminder, escalation, auto-stop, agent flagged; outbox or Slack-compatible webhook; `GET /v1/notifications`; console Notifications page | 0016, 0019 |
| Evals | `interlock_agents.evals` (truth from `data/aurora`, ten checks), `scripts/run_evals.py`, `make evals` | 0021 |
| Red team | 62-case catalogue, `scripts/redteam.py` with a Markdown report, `tests/test_redteam.py` for the new attacks, `make redteam` | 0021 |
| Agents | Mock model sends arithmetic to the code tool; project analyst may use `code/run_python`; durable runs reach the `code` server | 0020 |
| Compose and CI | `tool-code`, `sandbox` network, notifications volume, `make up-gvisor`, `make demo4`; CI validates the gVisor overlay, runs the red team, the grader and `demo_phase4`. The Trivy image scan checks vulnerabilities only (its secret scanner flagged docstrings in the anthropic SDK inside the image's uv cache); secrets are scanned in the repository instead, and the image keeps no uv cache (`UV_NO_CACHE=1`) | 0009 |
| Console | Notifications page; anomaly notice on the run page; "Calculate" example; v0.9.0 | |

## Deviations from the implementation plan (and why)

- **gVisor is an overlay, not the default.** It needs `runsc` on the host, which Docker
  Desktop on macOS does not ship. The default stack still isolates the code tool by
  process limits, the audit hook and a network with no route out; `make up-gvisor` adds
  the user-space kernel on Linux hosts that have it.
- **No pgvector yet** (deferred again). Confirmed memory per project is small, the
  current ranking passes the evals, and a learned embedding needs an embedding provider
  behind the model gateway first. The swap stays behind `memory.recall` (Phase 5).
- **Anomaly signals are denials only.** Denials are the clearest sign of a hijacked or
  drifting agent and need no tuning per workload. Spend and tool-sequence signals are
  Phase 5.
- **Notifications are an outbox or one webhook,** best effort, with no email and no
  retries. Delivery must never block an action; durable delivery is Phase 5.
- **Evals use the deterministic mock model in CI.** A real model can be graded the same
  way (`INTERLOCK_MODEL_PROVIDER=anthropic`, then `make evals`); that costs money and
  is not run on every change.

## Verified here, and not

- Verified here: the full test suite on SQLite (235 passed, 1 skipped) and PostgreSQL 16
  (236 passed); the Temporal tests against Temporal CLI's dev server with the worker as
  a separate process; the `make demo4` script inside the test suite (116 audit events,
  chain verified); `scripts/redteam.py --require-all` (62 of 62 held); the sandbox as a
  non-root user; `npm run build`; `docker compose config` for the base file and the gVisor
  overlay; the console in headless Chrome against the in-process stack (a "Calculate"
  run succeeds through `code/run_python` with 49.1 %; a CAD 420,000 change order shows on
  the director's Notifications page and not on the controls lead's).
- Not verified here: `docker compose up` itself and the gVisor runtime (no Docker daemon
  in the build environment), the GitHub Actions run, a real Slack webhook, and evals
  against the real Anthropic API.
- macOS: the first `make test` on a Mac failed every sandbox test, because macOS rejects
  RLIMIT_AS and the child refused to start. On macOS the limits are now best effort and
  the memory cap is not applied (ADR 0020, Platforms); Linux still applies every limit
  and fails closed. The macOS path is tested here by simulating the rejected limits, not
  on a Mac.
- Known limitation: the sandbox sets rlimits in a `preexec_fn`, which Python documents as
  unsafe when the parent has threads. The code server calls it from a worker thread; it
  has been reliable in tests, and the container limits (pids, memory, CPU) are the
  backstop. Moving to a small launcher binary is a Phase 5 item.
