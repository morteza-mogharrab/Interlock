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
7. Worker -> control plane internal routes: service key (`INTERLOCK_WORKER_API_KEY`);
   worker -> Temporal on the internal `temporal` network, payloads AES-GCM encrypted.

## Risks and controls

| OWASP risk | How it shows up | Control | Status | Test |
| --- | --- | --- | --- | --- |
| ASI01 Agent Goal Hijack | Hidden instructions in vendor invoice AUR-INV-0042 | Policy decides actions, not the prompt; results labelled untrusted; external email denied. Shown with a real agent loop whose model *obeys* the injection | Phase 0, Phase 1 (LLM loop) | `test_e2e.py::test_analyst_injection_is_blocked_and_answer_is_cited` |
| ASI02 Tool Misuse and Exploitation | Valid tool, harmful arguments; model-written SQL; a retried step repeats a side effect | Argument-derived Cedar context; header/body match; SQL server is per-call, per-project, SELECT-only with an authorizer; gateway idempotency ledger (ADR 0015) | Phase 0, Phase 1 (SQL), Phase 2 (idempotency) | `test_policy.py`, `test_sql_tool.py`, `test_durable.py::test_worker_crash_after_side_effect_does_not_repeat_it` |
| ASI03 Identity and Privilege Abuse | Agent reaches data its human may not see | Agent AND human in Cedar (`user-must-belong-to-project`, `cost-data-requires-project-controls`); `on_behalf_of` = signed-in user; RS256 tokens | Phase 1 | `test_same_agent_sees_cost_tools_only_for_project_controls`, `test_tokens.py` |
| ASI04 Agentic Supply Chain | Tool description changed after review | Registry in DB; manifest hash pinning; drift hidden, refused and audited; admin approval | Phase 1 | `test_changed_tool_description_is_hidden_and_refused` |
| ASI05 Unexpected Code Execution | Model-written code escapes | No code tool yet; gVisor sandbox, no egress | Phase 4 | planned |
| ASI06 Memory and Context Poisoning | Injected text saved as a lasting fact | Quarantine state and provenance on `memory_item` | Phase 3 (schema in Phase 0) | planned |
| ASI07 Insecure Inter-Agent Communication | Sub-agent gets more than its parent | Token exchange: scope subset, same project/human, smaller budget, shorter life, `act` claim, delegation allow-list, depth cap; delegated runs cannot act externally | Phase 1 (delegation); Phase 3 (A2A) | `test_delegation_cannot_widen_scope_or_target_unlisted_agents` |
| ASI08 Cascading Failures | Runaway loops, spend, a stuck agent | Budget reservations (no overshoot under concurrency); per-run and per-agent rate limits; kill switch < 5 s that also cancels durable workflows; finishing a parent cancels children | Phase 1, Phase 2 (reservations, rate limits, workflow cancel) | `test_concurrent_reservations_never_exceed_the_budget`, `test_run_rate_limit`, `test_kill_switch_takes_effect_within_the_cache_window`, `test_kill_switch_cancels_a_parked_durable_run` |
| ASI09 Human-Agent Trust Exploitation | Approver rubber-stamps own agent's request; agent swaps the arguments after approval; an old approval is replayed | Console inbox shows raw arguments and their hash; grants bound to argument hash, single use, expiring; separation of duties; approver must be on the project | Phase 1 (SoD); Phase 2 (grants, inbox) | `test_approvals_enforce_separation_of_duties`, `test_grant_is_bound_to_the_exact_arguments`, `test_approved_call_runs_once_with_its_grant` |
| ASI10 Rogue Agents | Compromised or drifting agent | Immutable versions; registry re-check on every call; suspend; signed audit anchors | Phase 1 (anchors); Phase 4 (anomaly) | `test_finished_run_token_is_refused`, `test_admin.py` |

## Known gaps after Phase 2 (accepted, tracked)
- Signing keys are stored in Postgres (encrypted at rest only by the volume). Phase 5:
  AWS KMS. The Temporal payload key and the worker service key come from environment
  variables; Phase 5 moves them to a secrets manager and rotates them.
- Rate limits are per gateway process (in memory); several gateway replicas each allow
  the full rate. Phase 5: shared limiter.
- The Compose Temporal server is the in-memory dev server: workflows survive worker
  restarts, not a restart of the Temporal container. Production: Temporal cluster or
  Temporal Cloud with mTLS (Phase 5).
- Idempotency covers tools called through the gateway with a key. A tool that does its
  own retries to a third party still needs its own idempotency there (the email tool
  deduplicates by key as an example).
- Kill switch latency is bounded by the caller cache (2 s default) per gateway process.
- Trust-on-first-use for tool manifests is on in the dev stack; production must turn it
  off (`INTERLOCK_TOOL_MANIFEST_TOFU=false`).
- Anchors are written to a local volume; Phase 5 writes them to S3 Object Lock.
- Agents run in a container on an internal network, but not yet under gVisor (Phase 4).
- The console keeps the access token in sessionStorage; a strict CSP limits script
  sources, but an XSS bug in the console would expose the current session's token.
