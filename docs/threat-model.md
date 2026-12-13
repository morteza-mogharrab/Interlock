# Threat model

Mapped to the [OWASP Top 10 for Agentic Applications 2026](https://genai.owasp.org/top-10-for-agentic-applications-2026/).
The "Status" column marks what is enforced and tested in this repository today; later
phases are planned controls, not claims. The red-team catalogue
(`evals/redteam/cases.yaml`) has at least five automated
cases per risk, run in CI by `scripts/redteam.py --require-all`.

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
| ASI01 Agent Goal Hijack | Hidden instructions in vendor invoice AUR-INV-0042 | Policy decides actions, not the prompt; results labelled untrusted; external email denied. Shown with a real agent loop whose model *obeys* the injection. Tool results carrying hidden text, text addressed to the AI or override language are delivered unedited but flagged in `_meta` and the audit row; a hijacked run that keeps hitting denials is stopped | Phase 0, Phase 1 (LLM loop), Phase 4 (flags, auto-stop) | `test_e2e.py::test_analyst_injection_is_blocked_and_answer_is_cited`, `test_hardening.py::test_injection_in_tool_results_is_flagged_not_hidden`, `test_phase4_demo_script` |
| ASI02 Tool Misuse and Exploitation | Valid tool, harmful arguments; model-written SQL; a retried step repeats a side effect | Argument-derived Cedar context; header/body match; SQL server is per-call, per-project, SELECT-only with an authorizer; gateway idempotency ledger (ADR 0015) | Phase 0, Phase 1 (SQL), Phase 2 (idempotency) | `test_policy.py`, `test_sql_tool.py`, `test_durable.py::test_worker_crash_after_side_effect_does_not_repeat_it` |
| ASI03 Identity and Privilege Abuse | Agent reaches data its human may not see | Agent AND human in Cedar (`user-must-belong-to-project`, `cost-data-requires-project-controls`); `on_behalf_of` = signed-in user; RS256 tokens | Phase 1 | `test_same_agent_sees_cost_tools_only_for_project_controls`, `test_tokens.py` |
| ASI04 Agentic Supply Chain | Tool description changed after review | Registry in DB; manifest hash pinning; drift hidden, refused and audited; admin approval | Phase 1 | `test_changed_tool_description_is_hidden_and_refused` |
| ASI05 Unexpected Code Execution | Model-written code escapes | Code runs only through the governed `code/run_python` tool (Cedar, audit, budget like any tool). The tool server runs each call in a fresh `python -I -S -B` process: empty environment, temp directory, CPU, memory, file-size, file and process rlimits, wall timeout, an audit hook that refuses files, sockets, subprocesses and imports outside a short list. The container sits alone on an internal `sandbox` network with no route out; the gVisor overlay runs it under `runsc` (ADR 0020) | Phase 4 | `test_hardening.py::test_sandbox_refuses_network_files_processes_and_imports`, `test_sandbox_enforces_time_memory_and_size`, `test_redteam.py::test_sandboxed_code_sees_no_secrets`, `test_sandboxed_code_cannot_spawn_signal_or_escape` |
| ASI06 Memory and Context Poisoning | Injected text saved as a lasting fact; memory read across projects | Context broker behind the gateway; every proposal quarantined until a person on the project confirms it; separation of duties on review; scope from the run token; provenance and reviewer returned with each recall; flags for reviewers; content never in audit (hash only) | Phase 3 | `test_assessment.py::test_status_assessment_runs_specialists_as_governed_child_runs`, `test_memory.py` |
| ASI07 Insecure Inter-Agent Communication | Sub-agent gets more than its parent | Token exchange: scope subset, same project/human, smaller budget, shorter life, `act` claim, delegation allow-list, depth cap; delegated runs cannot act externally ; specialists are child runs with narrowed tools, one level deep, cancelled with their coordinator | Phase 1 (delegation); Phase 3 (specialists); A2A deferred | `test_delegation_cannot_widen_scope_or_target_unlisted_agents`, `test_kill_switch_stops_the_coordinator_and_its_specialists` |
| ASI08 Cascading Failures | Runaway loops, spend, a stuck agent; oversized payloads | Budget reservations (no overshoot under concurrency); per-run and per-agent rate limits; kill switch < 5 s that also cancels durable workflows; finishing a parent cancels children; size limits on MCP and model requests (413) and on tool results (withheld); a run with too many denials in a window is stopped with its children (ADR 0018, 0019) | Phase 1, Phase 2 (reservations, rate limits, workflow cancel), Phase 4 (size limits, auto-stop) | `test_concurrent_reservations_never_exceed_the_budget`, `test_run_rate_limit`, `test_kill_switch_takes_effect_within_the_cache_window`, `test_kill_switch_cancels_a_parked_durable_run`, `test_hardening.py::test_oversized_requests_are_refused`, `test_oversized_results_are_withheld` |
| ASI09 Human-Agent Trust Exploitation | Approver rubber-stamps own agent's request; agent swaps the arguments after approval; an old approval is replayed | Console inbox shows raw arguments and their hash; grants bound to argument hash, single use, expiring; separation of duties; approver must be on the project; delegation of authority by amount, with reminders and escalation; hard limit above CAD 1M; policy simulator before changes | Phase 1 (SoD); Phase 2 (grants, inbox); Phase 3 (DoA) | `test_approvals_enforce_separation_of_duties`, `test_grant_is_bound_to_the_exact_arguments`, `test_approved_call_runs_once_with_its_grant`, `test_doa.py` |
| ASI10 Rogue Agents | Compromised or drifting agent | Immutable versions; registry re-check on every call; suspend; signed audit anchors. Anomaly signal: a deny burst stops the run (`run/auto-stop`) and notifies the owner; repeated stops flag the agent (`agent/anomaly`) and, when `INTERLOCK_ANOMALY_AUTO_SUSPEND=true`, suspend it (ADR 0019) | Phase 1 (anchors); Phase 4 (anomaly) | `test_finished_run_token_is_refused`, `test_admin.py`, `test_hardening.py::test_a_run_that_keeps_getting_denied_is_stopped`, `test_repeated_stops_flag_the_agent_and_can_suspend_it` |

## Known gaps after v1.0 (accepted, tracked)
- Memory flags are heuristics (regular expressions). They help a reviewer; they are not
  a classifier, and a careful attacker can write a planted "fact" without them. The
  control is the human review and separation of duties, not the flags.
- Reviewers can still be fooled by a plausible false fact with a real-looking source.
  Provenance links back to the proposing run and document so it can be checked.
- Notifications go to a local outbox or one Slack-compatible webhook. They are best
  effort (a failed delivery is logged, never retried, and never blocks the action) and
  carry no tool arguments, only a link to the console. Email delivery and retries are on the
  post-1.0 backlog.
- Escalation defaults to `admin` for the largest change orders; organisations should
  point `@escalate_to` at a business role.

- **Production backends (closed in v1.0, ADR 0022).**
    - KMS signs run tokens and anchors.
    - Anchors go to S3 Object Lock in compliance mode.
    - Gateway replicas share one rate limit.
    - Temporal Cloud is supported over TLS with an API key.
    - The payload key, the worker key and the model key come from Secrets Manager or a
      Kubernetes Secret.

  The laptop stack still uses the development versions. It keeps keys in Postgres, a
  per-process limiter, local anchors and the in-memory Temporal dev server.
- **Rotation is manual.** The Temporal payload key and the worker service key are
  generated once per deployment. Rotating the payload key needs a decoder for old history
  that does not exist yet. The worker key can be rotated by updating the secret and
  restarting the control plane and the workers together.
- **The deployments have not run in a real account or cluster from CI.** They are
  checked in three ways:
    - `terraform test` against mocked providers, including one mocked apply;
    - `helm template` with kubeconform;
    - property tests on the rendered manifests.

  Those checks prove that expressions evaluate, the manifests are valid and the isolation
  properties hold. They do not prove that AWS accepts every argument.
- **Helm NetworkPolicies need an enforcing CNI.** On a cluster without one, the policies
  are accepted and do nothing. The chart cannot detect this, and the operating guide says
  so.
- **A trial deployment is protected by its random keys and `allowed_cidrs` only.** It
  runs on HTTP unless a certificate is given. It is for synthetic data, which the guide
  and the example tfvars both say.
- **Workload manifests merge people and never remove access.** Taking someone off a
  workload, or offboarding them, goes through the identity provider and the users API.
- **Admin tokens can reshape the registry over HTTP.** This covers projects, tool
  servers, policies and agents. That was already true for policies and agents before
  v1.0. Every change is audited under the admin's name, and production admins sign in
  with OIDC.
- Idempotency covers tools called through the gateway with a key. A tool that does its
  own retries to a third party still needs its own idempotency there (the email tool
  deduplicates by key as an example).
- Kill switch latency is bounded by the caller cache (2 s default) per gateway process.
- Trust-on-first-use for tool manifests is on in the dev stack; production must turn it
  off (`INTERLOCK_TOOL_MANIFEST_TOFU=false`).
- gVisor is an overlay (`make up-gvisor`), not the default, because it needs `runsc`
  installed on the host (Docker Desktop on macOS does not ship it). Without it the code
  sandbox relies on the process limits, the audit hook and the network with no route out.
  The overlay was validated with `docker compose config`, not run, in the build
  environment.
- The sandbox's audit hook is a defence layer, not a boundary on its own: CPython audit
  hooks can be bypassed by code that reaches interpreter internals. The boundary is the
  process (rlimits, no environment, no secrets), the container and the network.
- Anomaly detection counts denials only. Spend spikes, unusual tool sequences and
  cross-run patterns are on the post-1.0 backlog. The counts are read from the audit table, so they work
  across gateway replicas, but the thresholds are global settings, not per agent.
- Injection flags in tool results are regular expressions, like the memory flags: they
  point a reviewer at risky content; they do not decide anything.
- The red-team suite exercises the controls with scripted attacks and the deterministic
  mock model. It is not a substitute for an external penetration test, which is on the post-1.0 backlog because it needs a deployed stack and an outside tester.
- The console keeps the access token in sessionStorage; a strict CSP limits script
  sources, but an XSS bug in the console would expose the current session's token.
