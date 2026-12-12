# Roadmap

| Phase | Dates | Gate |
| --- | --- | --- |
| 0 Design and skeleton | Dec 15, 2026 to Jan 10, 2027 | Stack starts with one command; ADRs and threat model committed; gateway spike denies by policy. **Done** |
| **1 Governed kernel** | Jan 11 to Mar 7, 2027 | Automated proof the agent cannot call an unlisted tool, read another project, or send email; every call in trace and ledger (v0.1). **Done**, see [Phase 1 report](phase-1-report.md) |
| **2 Durable tasks and approval** | Mar 8 to May 2, 2027 | Worker killed mid-run completes without duplicate side effects; approval survives restart; kill switch < 5 s (v0.3). **Done**, see [Phase 2 report](phase-2-report.md) |
| **3 Memory, context, multi-agent** | May 3 to Jun 27, 2027 | Project Aurora status assessment end to end; public alpha and demo video. **Done** (demo video storyboarded, recording is yours), see [Phase 3 report](phase-3-report.md) |
| 4 Hardening and evaluation | Jun 28 to Aug 22, 2027 | Red-team suite (ASI01 to ASI10) blocked or escalated; evals in CI (v0.9) |
| 5 Launch and first workloads | Aug 23 to Oct 3, 2027 | Deployed to AWS from docs in under an hour; two unrelated workloads run unchanged (v1.0) |

## Phase 1 (done)
- [x] RS256 run tokens, JWKS, key rotation; RFC 8693-style token exchange for sub-agents (ADR 0005)
- [x] Registry tables replace `policies/tools.json` and the tool-server env var; manifest pinning (ADR 0013)
- [x] Policies in the `policy` table with versions, whole-set validation and hot reload (ADR 0002)
- [x] Model gateway with Cedar model allow-list, per-run budget, token and cost accounting (ADR 0012)
- [x] Read-only `sql` MCP server, per-call per-project database, SELECT-only authorizer
- [x] Agent container on an internal network that reaches only the gateway and control plane
- [x] LLM reference agent (`interlock-agents`, official Anthropic SDK, manual tool loop)
- [x] Human sign-in (OIDC + dev keys); effective permission = agent AND human (ADR 0014)
- [x] Signed audit-chain anchors (`interlock-admin anchor` / `verify-anchors`)

Deviations from the original plan, with reasons, are in the [Phase 1 report](phase-1-report.md).

## Phase 2 (done)
- [x] Temporal workers: runs survive worker death without duplicate side effects (ADR 0006, ADR 0015)
- [x] Approval inbox: approved actions resume where the run paused; argument-bound, single-use, expiring grants (ADR 0004)
- [x] Budget reservations against `max_tokens`; gateway rate limits per agent and per run (ADR 0012)
- [x] Kill switch under 5 seconds with cached caller lookups; it also cancels durable workflows (ADR 0005)
- [x] Console (React + OIDC PKCE): runs, run detail, approvals, audit, agents, policies

## Phase 3 (done)
- [x] Context broker as a governed built-in tool server (`memory`): recall with provenance, remember into quarantine (ADR 0011)
- [x] Memory review in the console with separation of duties; flags for external addresses, links, instruction-like and secret-like text
- [x] Multi-agent: coordinator and cost, schedule and document specialists as governed child runs and Temporal child workflows (ADR 0017)
- [x] Project Aurora status assessment end to end (`make demo3`)
- [x] Delegation-of-authority thresholds in Cedar (`@approver_role`, `@escalate_to`); approval reminders and escalation as workflow timers (ADR 0016)
- [x] Policy editor with a simulator in the console (`POST /v1/policies/simulate`)
- [x] Simulated cost system (`changes` MCP server) for change orders
- [ ] Demo video: storyboard in [demo-script.md](demo-script.md); recording needs a person and a screen
- Deferred, with reasons: A2A between runtimes (ADR 0017: no second runtime yet); pgvector and a learned embedding model (ADR 0011: local feature hashing is enough at this scale and keeps tests offline)

## Phase 4 backlog (next)
- [ ] Red-team suite: at least five automated cases per OWASP ASI risk, in CI
- [ ] Evals in CI: assessment quality (citations present and correct, figures match the data), with a real model behind a flag
- [ ] gVisor for agent containers; a sandboxed code tool with no egress (ASI05)
- [ ] Notification adapter for approval reminders and escalations (email or chat)
- [ ] pgvector plus a learned embedding for memory recall, behind `memory.recall`
- [ ] Anomaly signals on runs (spend, deny rate, unusual tools) feeding the kill switch (ASI10)
