# 0001. The mediation gateway is the only way out for an agent

- Status: accepted
- Date: 2026-12-12 (Phase 0)

## Context
An agent's behaviour is decided by model output, which can be steered by any text the
agent reads (OWASP ASI01). Controls written into prompts, or into each tool, can be
bypassed or forgotten. AWS AgentCore reached the same conclusion: Policy is enforced at
the Gateway, outside the agent.

## Decision
Every model call, tool call, memory access and agent-to-agent message passes through one
mediation gateway. Agents hold no tool credentials and have no network route except to
the gateway. The gateway authenticates the run token, checks the run is live, evaluates
policy, records audit and tracing, injects tool credentials, and labels results as
untrusted. Tool servers trust the gateway and nothing else.

Phase 0 implements the tool path (`POST /mcp/{server}`). The model, memory and A2A paths
follow the same pattern in Phases 1 to 3.

## Consequences
- One place to audit, test and harden. One place that must be fast and highly available.
- Tool servers stay simple; authorization logic is never duplicated inside them.
- Compose puts tool servers on an internal network only the gateway joins
  (tested in `tests/test_e2e.py`). Worker isolation (no egress) arrives with agent
  workers in Phase 1 and gVisor in Phase 4 (ADR 0009).
