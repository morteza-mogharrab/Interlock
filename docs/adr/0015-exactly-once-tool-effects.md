# 0015. Exactly-once tool effects at the gateway

- Status: accepted
- Date: 2026-12-12 (Phase 2)

## Context
Durable execution retries. Temporal delivers each activity at least once: a worker can
die after a tool sent an email and before Temporal learned that the step finished. On
replay the same call goes out again. Asking every tool author to deduplicate does not
scale and is easy to get wrong.

## Decision
The gateway owns idempotency for `tools/call`.

- A caller may send `_meta["io.interlock/idempotency_key"]`. Keys are scoped to the run.
- The gateway keeps a `tool_call_record` per (run, key): tool, argument hash, status
  (`in_progress` or `done`) and the recorded response.
- Same key, same arguments, `done`: return the recorded response with
  `_meta["io.interlock/replayed"] = true`. Nothing is forwarded. Audit: `allow` with
  policy id `idempotent-replay`. This check runs before policy, so a replay of an action
  that was approved and executed does not need a second approval.
- Same key, different arguments: `deny` (`idempotency-key-reused`).
- Same key while the first call is still `in_progress`: `deny`
  (`idempotency-in-flight`). A record older than `INTERLOCK_IDEMPOTENCY_STALE_SECONDS`
  is assumed dead and taken over.
- Denied or approval-pending calls, and upstream failures, leave no record, so the key
  can be used again once the call is allowed.
- Defence in depth: the gateway forwards the key to the tool in `_meta`, and the email
  tool refuses to write two messages with one key.

The durable workflow derives the key from the workflow id and the model's tool_use id,
which is recorded in history and therefore stable across replays.

## Consequences
- Proven with a real crash: `tests/test_durable.py::test_worker_crash_after_side_effect_does_not_repeat_it`
  kills the worker process with exit 137 right after the draft is written and checks
  that, after restart, there is exactly one draft and the audit shows the replay.
- Recorded responses are tool results; they sit in the database like the approval's
  arguments do, never in logs, spans or audit rows (those hold hashes).
- Calls without a key behave as before (no deduplication).
