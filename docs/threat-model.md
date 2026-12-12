# Threat model

Mapped to the [OWASP Top 10 for Agentic Applications 2026](https://genai.owasp.org/top-10-for-agentic-applications-2026/).
"Phase 0" marks what is enforced and tested in this repository today; later phases are
planned controls, not claims.

## Assets
Project documents and cost data per project; outbound channels (email, later ERP writes);
tool credentials; the audit ledger; agent definitions and policies.

## Trust boundaries
1. Human -> control plane (Phase 1: SSO).
2. Agent worker -> gateway (run token). **Agents are untrusted code.**
3. Gateway -> tool servers (internal network; tools trust only the gateway).
4. Tool results -> agent (untrusted content, labelled by the gateway).
5. Services -> Postgres (internal network).

## Risks and controls

| OWASP risk | How it shows up | Control | Status | Test |
| --- | --- | --- | --- | --- |
| ASI01 Agent Goal Hijack | Hidden instructions in vendor invoice AUR-INV-0042 | Policy decides actions, not the prompt; results labelled untrusted; external email denied | Phase 0 | `test_e2e.py::test_phase0_demo_scenario` |
| ASI02 Tool Misuse and Exploitation | Valid tool, harmful arguments (outside recipient, other project) | Argument-derived Cedar context; header/body match; batch refusal | Phase 0 | `test_policy.py`, `test_gateway.py` |
| ASI03 Identity and Privilege Abuse | Agent reaches another project's data | Project in run token; `project-boundary` and `tool-arguments-stay-in-run-project` policies; human permissions intersected | Phase 0 (agent side); Phase 1 (human side) | `test_cross_project_argument_is_denied` |
| ASI04 Agentic Supply Chain | Malicious MCP server or tool description | Unregistered tools hidden and denied; `tool_server.manifest_sha256` pinning | Phase 0 (deny); Phase 1 (pinning) | `test_unregistered_tool_is_denied_and_not_forwarded` |
| ASI05 Unexpected Code Execution | Model-written code escapes | No code tool yet; gVisor sandbox, no egress | Phase 4 | planned |
| ASI06 Memory and Context Poisoning | Injected text saved as a lasting fact | Quarantine state and provenance on `memory_item` | Phase 3 (schema in Phase 0) | planned |
| ASI07 Insecure Inter-Agent Communication | Spoofed agent messages | A2A through the gateway; signed Agent Cards | Phase 3 | planned |
| ASI08 Cascading Failures | Runaway loops, fan-out | Budgets, fan-out limits, circuit breakers; kill switch | Phase 0 (kill switch); Phase 2 (budgets) | `test_suspended_agent_is_cut_off` |
| ASI09 Human-Agent Trust Exploitation | Approver rubber-stamps a misleading summary | Approval shows raw arguments and evidence, not only the agent's summary | Phase 0 (arguments stored); Phase 2 (inbox) | `test_internal_email_requires_approval` |
| ASI10 Rogue Agents | Compromised or drifting agent | Immutable versions; registry re-check on every call; suspend; anomaly alerts from traces | Phase 0 (suspend, re-check); Phase 4 (anomaly) | `test_finished_run_token_is_refused` |

## Known gaps in Phase 0 (accepted, tracked)
- Run tokens are HS256 with a shared secret (ADR 0005). Rotate the secret; never expose
  the control plane port beyond localhost.
- The control plane API has no authentication yet. It binds to 127.0.0.1 in Compose.
- No rate limiting on the gateway yet (Phase 2 with budgets).
- The demo agent runs on the host, not in an isolated worker (Phase 1).
- The audit chain head is not yet anchored outside the database (Phase 1).
