# Architecture decisions

Each decision records the context, what was decided, and what it costs. A reviewer can
check the code against the Decision section. New decisions copy
[the template](0000-template.md).

| # | Decision | Status |
|---|---|---|
| [0001](0001-gateway-is-the-only-exit.md) | The mediation gateway is the only way out for an agent | accepted |
| [0002](0002-cedar-for-policy.md) | Cedar for authorization policy | accepted (Phase 1: policies now load from the `policy` table, hot-reloaded; see below) |
| [0003](0003-mcp-2026-07-28.md) | MCP 2026-07-28 (stateless Streamable HTTP) as the tool protocol | accepted |
| [0004](0004-approval-is-a-policy-outcome.md) | Human approval is a policy outcome, not agent code | accepted (resumption implemented in Phase 2) |
| [0005](0005-run-tokens-and-identity.md) | Run tokens and agent identity | accepted; revised 2027-01 (Phase 1) to RS256, JWKS and token exchange |
| [0006](0006-durable-execution.md) | Durable execution with Temporal | accepted (implemented in Phase 2) |
| [0007](0007-hash-chained-audit-ledger.md) | Hash-chained, append-only audit ledger | accepted |
| [0008](0008-opentelemetry-genai.md) | OpenTelemetry GenAI conventions, pinned | accepted |
| [0009](0009-isolation-and-network.md) | Isolation: network segmentation now, gVisor in Phase 4 | accepted |
| [0010](0010-monorepo-and-license.md) | One uv workspace, Apache-2.0 | accepted |
| [0011](0011-memory-scoping.md) | Scoped memory with provenance and quarantine | accepted (implemented in Phase 3) |
| [0012](0012-model-gateway.md) | Model gateway in the mediation gateway | accepted |
| [0013](0013-tool-manifest-pinning.md) | Tool registry and manifest pinning | accepted |
| [0014](0014-human-authorization.md) | Human sign-in and "agent AND human" authorization | accepted |
| [0015](0015-exactly-once-tool-effects.md) | Exactly-once tool effects at the gateway | accepted |
| [0016](0016-delegation-of-authority.md) | Delegation of authority and approval follow-up | accepted |
| [0017](0017-multi-agent-status-assessment.md) | Multi-agent work as governed child runs | accepted |
| [0018](0018-gateway-hardening.md) | Gateway hardening: size limits and signals in tool results | accepted |
| [0019](0019-anomaly-stops.md) | Anomaly signals stop a misbehaving run | accepted |
| [0020](0020-code-sandbox.md) | Model-written code runs in a layered sandbox | accepted |
| [0021](0021-evals-and-red-team.md) | Deterministic evals and a red-team catalogue in CI | accepted |
| [0022](0022-production-backends.md) | Production backends behind settings, and a deployment that keeps the isolation | accepted |
| [0023](0023-workload-contract.md) | The workload contract: generic context slots and apply through the API | accepted |
