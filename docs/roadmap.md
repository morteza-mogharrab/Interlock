# Roadmap

| Phase | Dates | Gate |
| --- | --- | --- |
| **0 Design and skeleton** (this repository) | Dec 15, 2026 to Jan 10, 2027 | Stack starts with one command; ADRs and threat model committed; gateway spike denies by policy |
| 1 Governed kernel | Jan 11 to Mar 7, 2027 | Automated proof the agent cannot call an unlisted tool, read another project, or send email; every call in trace and ledger (v0.1) |
| 2 Durable tasks and approval | Mar 8 to May 2, 2027 | Worker killed mid-run completes without duplicate side effects; approval survives restart; kill switch < 5 s (v0.3) |
| 3 Memory, context, multi-agent | May 3 to Jun 27, 2027 | Project Aurora status assessment end to end; public alpha and demo video |
| 4 Hardening and evaluation | Jun 28 to Aug 22, 2027 | Red-team suite (ASI01 to ASI10) blocked or escalated; evals in CI (v0.9) |
| 5 Launch and first workloads | Aug 23 to Oct 3, 2027 | Deployed to AWS from docs in under an hour; two unrelated workloads run unchanged (v1.0) |

## Phase 1 backlog (next)
- [ ] Keycloak-issued run tokens with RFC 8693 token exchange; JWKS verification (ADR 0005)
- [ ] Registry tables replace `policies/tools.json` and `AGENTOS_TOOL_SERVERS`; tool manifest hash pinning
- [ ] Policies loaded from the `policy` table with versions; hot reload
- [ ] Model gateway via LiteLLM with per-run token and cost accounting
- [ ] `sql-readonly` MCP server over the Aurora cost tables with per-project row filters
- [ ] Agent worker container with no egress except the gateway
- [ ] First LLM-backed reference agent (Pydantic AI) replacing the scripted demo agent
- [ ] Human-side authorization: effective permission = agent AND on-behalf-of user
- [ ] Nightly export of the audit chain head to write-once storage
- [ ] Control plane authentication (console SSO)
