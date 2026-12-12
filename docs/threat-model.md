# Threat model

Mapped to the [OWASP Top 10 for Agentic Applications 2026](https://genai.owasp.org/top-10-for-agentic-applications-2026/).
The "Status" column marks what is enforced and tested in this repository today; later
phases are planned controls, not claims.

## Assets
Project documents and cost data per project; outbound channels (email, later ERP writes);
model provider credentials and spend; tool credentials; the audit ledger and its anchors;
run-token signing keys; agent definitions, users and policies.

## Trust boundaries
1. Human -> control plane: OIDC access token or dev key; roles from `app_user` (ADR 0014).
2. Agent worker -> gateway: RS256 run token. **Agents are untrusted code**, on an
   internal `agents` network that reaches only the gateway and control plane.
3. Gateway -> tool servers: internal `tools` network; tools trust only the gateway.
4. Gateway -> model provider: platform credential held only by the gateway (ADR 0012).
5. Tool results and model output -> agent: untrusted content.
6. Services -> Postgres: internal `data` network.

## Risks and controls

| OWASP risk | How it shows up | Control | Status | Test |
| --- | --- | --- | --- | --- |
| ASI01 Agent Goal Hijack | Hidden instructions in vendor invoice AUR-INV-0042 | Policy decides actions, not the prompt; results labelled untrusted; external email denied. Shown with a real agent loop whose model *obeys* the injection | Phase 0, Phase 1 (LLM loop) | `test_e2e.py::test_analyst_injection_is_blocked_and_answer_is_cited` |
| ASI02 Tool Misuse and Exploitation | Valid tool, harmful arguments; model-written SQL | Argument-derived Cedar context; header/body match; SQL server is per-call, per-project, SELECT-only with an authorizer | Phase 0, Phase 1 (SQL) | `test_policy.py`, `test_sql_tool.py` |
| ASI03 Identity and Privilege Abuse | Agent reaches data its human may not see | Agent AND human in Cedar (`user-must-belong-to-project`, `cost-data-requires-project-controls`); `on_behalf_of` = signed-in user; RS256 tokens | Phase 1 | `test_same_agent_sees_cost_tools_only_for_project_controls`, `test_tokens.py` |
| ASI04 Agentic Supply Chain | Tool description changed after review | Registry in DB; manifest hash pinning; drift hidden, refused and audited; admin approval | Phase 1 | `test_changed_tool_description_is_hidden_and_refused` |
| ASI05 Unexpected Code Execution | Model-written code escapes | No code tool yet; gVisor sandbox, no egress | Phase 4 | planned |
| ASI06 Memory and Context Poisoning | Injected text saved as a lasting fact | Quarantine state and provenance on `memory_item` | Phase 3 (schema in Phase 0) | planned |
| ASI07 Insecure Inter-Agent Communication | Sub-agent gets more than its parent | Token exchange: scope subset, same project/human, smaller budget, shorter life, `act` claim, delegation allow-list, depth cap; delegated runs cannot act externally | Phase 1 (delegation); Phase 3 (A2A) | `test_delegation_cannot_widen_scope_or_target_unlisted_agents` |
| ASI08 Cascading Failures | Runaway loops, spend | Per-run budget enforced at the model gateway; kill switch; finishing a parent cancels children | Phase 1 | `test_budget_is_enforced`, `test_suspended_agent_is_cut_off` |
| ASI09 Human-Agent Trust Exploitation | Approver rubber-stamps own agent's request | Raw arguments stored with the approval; separation of duties; approver must be on the project | Phase 1 (SoD); Phase 2 (inbox) | `test_approvals_enforce_separation_of_duties` |
| ASI10 Rogue Agents | Compromised or drifting agent | Immutable versions; registry re-check on every call; suspend; signed audit anchors | Phase 1 (anchors); Phase 4 (anomaly) | `test_finished_run_token_is_refused`, `test_admin.py` |

## Known gaps after Phase 1 (accepted, tracked)
- Signing keys are stored in Postgres (encrypted at rest only by the volume). Phase 5:
  AWS KMS.
- Budget is check-then-charge; one call can overshoot (ADR 0012). Phase 2: reservations.
- Approval decisions are recorded but the approved action is not yet resumed; durable
  resumption arrives with Temporal in Phase 2.
- No rate limiting on the gateway yet (Phase 2).
- Trust-on-first-use for tool manifests is on in the dev stack; production must turn it
  off (`INTERLOCK_TOOL_MANIFEST_TOFU=false`).
- Anchors are written to a local volume; Phase 5 writes them to S3 Object Lock.
- Agents run in a container on an internal network, but not yet under gVisor (Phase 4).
