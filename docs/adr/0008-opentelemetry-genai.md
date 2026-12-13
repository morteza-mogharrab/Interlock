# 0008. OpenTelemetry GenAI conventions, pinned

- Status: accepted
- Date: 2026-12-12 (Phase 0)

## Context
The OTel GenAI conventions define `invoke_agent`, `chat`, `execute_tool` and related
operations, but every `gen_ai.*` name was still at Development status in 2026 and the
conventions moved to their own repository.

## Decision
Use the conventions, with every attribute name defined once in
`interlock_core/telemetry.py`. The gateway emits an `execute_tool {server}/{tool}` span
with `gen_ai.operation.name=execute_tool`, `gen_ai.tool.name`, `gen_ai.agent.id`,
`gen_ai.agent.name`, `gen_ai.conversation.id` (the run id), plus `interlock.policy.decision`,
`interlock.policy.ids`, `interlock.on_behalf_of`, `interlock.project` and `interlock.audit.id`.
Arguments and results are never span attributes; the collector also deletes them as a
safety net. Export is on only when `OTEL_EXPORTER_OTLP_ENDPOINT` is set.

## Consequences
Renames upstream mean editing one file. Audit rows carry the trace id, so a reviewer can
jump from the ledger to the trace.
