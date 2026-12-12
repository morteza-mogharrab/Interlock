# 0006. Durable execution with Temporal from Phase 2

- Status: accepted
- Date: 2026-12-15

## Context
Runs must survive crashes and wait days for approvers without repeating side effects.
Temporal is the common choice in 2026 and integrates with the major agent SDKs.

## Decision
Phase 1 records runs and tasks in Postgres only. Phase 2 introduces Temporal: one
workflow per run, one activity per model or tool call, idempotency keys on every tool
call, approval waits as Signals, budgets and deadlines as workflow state. Task code goes
behind an interface so the engine could be swapped.

## Consequences
Adds Temporal server to the Compose stack in Phase 2. The `run` and `task` tables stay
as the queryable record; Temporal is the execution engine, not the system of record.
