# 0018. Gateway hardening: size limits and signals in tool results

- Status: accepted
- Date: 2026-12-12 (Phase 4)

## Context
The gateway decides on every call, but before Phase 4 it would read any request body and
hand any tool result to the agent. A multi-megabyte request costs memory before a
decision is made; a multi-megabyte result floods the model's context and the run's
budget (ASI08). And a tool result that carries planted instructions (the AUR-INV-0042
invoice) passed through without a trace in the audit trail, so nobody could later ask
"which runs read suspicious content?" (ASI01).

## Decision
- **Request limits.** `/mcp/*` bodies over `mcp_max_request_bytes` (256 KiB) and model
  requests over `model_max_request_bytes` (2 MiB) get HTTP 413 after authentication and
  before parsing.
- **Result limit.** A tool result over `tool_max_result_bytes` (1 MiB) is withheld: the
  agent gets an error telling it to ask for less, and the audit row carries
  `result_flags: ["result-too-large"]`. The call itself did run; for side-effecting tools
  the idempotency ledger still records it.
- **Signals, not filters.** `interlock_core.content.injection_flags` marks hidden text
  (HTML comments other than page markers), text addressed to an AI, override language
  ("ignore previous instructions", "system update", "do not mention", "save this to
  memory") and zero-width characters. Flags go into `_meta["io.interlock/flags"]` and
  the audit row. **The gateway never edits or drops a result because of them**:
  detection is easy to evade and editing content would hide evidence. Policy, not
  detection, is what stops the action that follows.

## Consequences
Investigators can query the ledger for runs that read flagged content. Agents can
choose to treat flagged results with more care (the reference prompts already treat all
tool output as data). Limits are settings, so a deployment with large documents can
raise them deliberately.
