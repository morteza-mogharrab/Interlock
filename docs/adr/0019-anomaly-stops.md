# 0019. Anomaly signals stop a misbehaving run

- Status: accepted
- Date: 2026-12-12 (Phase 4)

## Context
Policy refuses each bad action, but a hijacked agent gets unlimited attempts: it can
rephrase, retry and probe until something slips through, spending budget all the while
(ASI10 rogue agents, ASI08 cascading failures). Rate limits bound the speed, not the
intent. A person watching the console would stop such a run; nobody watches every run.

## Decision
- **Per run:** after `anomaly_run_deny_limit` (6) denials within
  `anomaly_window_seconds` (10 minutes), the gateway stops the run in the same
  transaction that recorded the last denial: status `cancelled`,
  `result.stop_reason = "anomaly"`, sub-runs cancelled too, audit `run/auto-stop` by
  `system:anomaly` with policy id `anomaly-deny-burst`. The run's token is refused from
  the next call (within the caller-cache window); a durable workflow fails at its next
  step because no new token is issued for a finished run.
- **Per agent:** `anomaly_agent_stop_limit` (3) stopped runs within
  `anomaly_agent_window_seconds` (24 h) write `agent/anomaly` and notify the agent's
  owner. With `anomaly_auto_suspend` the agent is also suspended (the kill switch,
  pulled by policy). Off by default: suspending an agent stops every team that uses it,
  and its owner should make that call.
- **Counts come from the audit ledger**, not process memory, so the signal is the same
  across gateway replicas and restarts.
- The owner is notified (`run/auto-stop`, `agent/anomaly`) with no arguments in the
  message.

## Consequences
The stop takes effect on the next call. The gateway that recorded the stop evicts its
cached callers for the stopped runs (and the agent, if suspended) as soon as the stop
commits, so the caller cache cannot let one more call through. Other gateway processes
see the stop within `caller_cache_seconds`, the same bound as the kill switch.

A run that legitimately hits many denials (a badly configured agent) is stopped too.
That is the intended trade: it surfaces the misconfiguration instead of letting it burn
budget. Thresholds are settings. The signal is denial counts only; spend velocity and
unusual tool sequences are candidates for Phase 5.
