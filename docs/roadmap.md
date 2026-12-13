# Roadmap

All six phases were built and committed on 2026-12-12, and v1.0.0 was tagged the same
day. The original plan spread them from December 2026 to October 2027; those were planned
dates, not when the work happened.

| Phase | Gate |
| --- | --- |
| 0 Design and skeleton | Stack starts with one command; ADRs and threat model committed; gateway spike denies by policy. **Done** |
| **1 Governed kernel** | Automated proof the agent cannot call an unlisted tool, read another project, or send email; every call in trace and ledger (v0.1). **Done**, see [Phase 1 report](phase-1-report.md) |
| **2 Durable tasks and approval** | Worker killed mid-run completes without duplicate side effects; approval survives restart; kill switch < 5 s (v0.3). **Done**, see [Phase 2 report](phase-2-report.md) |
| **3 Memory, context, multi-agent** | Project Aurora status assessment end to end; public alpha and demo video. **Done** (demo video storyboarded, recording is yours), see [Phase 3 report](phase-3-report.md) |
| **4 Hardening and evaluation** | Red-team suite (ASI01 to ASI10) blocked or escalated; evals in CI (v0.9). **Done**, see [Phase 4 report](phase-4-report.md) |
| **5 Launch and first workloads** | Deployed to AWS from docs in under an hour; two unrelated workloads run unchanged (v1.0). **Done**, see [Phase 5 report](phase-5-report.md). The AWS deployment is written, tested against mocked AWS and documented; a timed run in a real account is the one step left |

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

## Phase 4 (done)
- [x] Red-team suite: 62 automated cases, 5 to 8 per OWASP ASI risk, run in CI with a report (`make redteam`, ADR 0021)
- [x] Evals in CI: the status assessment graded on ten checks (figures match the data, sources present, no planted text, no invented amounts) against ground truth computed from the data (`make evals`, ADR 0021); a real model can be graded the same way with `INTERLOCK_MODEL_PROVIDER=anthropic`
- [x] Sandboxed code tool (`code/run_python`) on a network with no route out; gVisor overlay for the code, SQL, worker and agent containers (ADR 0020)
- [x] Gateway hardening: request and result size limits, injection flags on tool results (ADR 0018)
- [x] Anomaly stops: deny bursts stop the run and its children; repeated stops flag or suspend the agent (ADR 0019)
- [x] Notifications for new approvals, reminders, escalations and auto-stops (outbox or Slack-compatible webhook); console Notifications page
- Deferred, with reasons: pgvector and a learned embedding for memory recall. Confirmed memory per project is still small, the local feature-hashing ranking passes the evals, and a learned embedding would need an embedding provider behind the model gateway first. It stays behind `memory.recall`, so the swap does not touch callers.

## Phase 5 (done, v1.0)
- [x] Two unrelated workloads run unchanged: Bid Intelligence and a coding-agent factory, each with its own tool server, policies, people and agent, applied through the API (`make workloads && make demo5`, ADR 0023)
- [x] Generic Cedar context slots (`amount`, `currency`, `item`, `category`, `labels`) and transforms (`upper`, `lower`, `int`, `path`, `set`) as the v1.0 workload contract
- [x] `interlock-admin apply workload.yaml`; `POST/GET /v1/projects`; `PUT /v1/tool-servers/{name}`; SDK `ControlPlane`
- [x] Signing keys in AWS KMS; service and payload keys from Secrets Manager or a Kubernetes Secret (ADR 0022)
- [x] Audit anchors in S3 Object Lock, compliance mode
- [x] Shared rate limiter for several gateway replicas (migration 0005)
- [x] Temporal Cloud (API key, TLS)
- [x] AWS Terraform module (ECS Fargate, RDS, KMS, S3, Secrets Manager, ALB) with `terraform test` against mocked providers; Helm chart with NetworkPolicies, checked with kubeconform
- [x] Documentation site: quick start, concepts, policy cookbook, writing an agent, workloads, operating in production on AWS and Kubernetes
- [x] Release workflow: multi-arch images to GHCR and a GitHub release on a `v*` tag
- [ ] A timed deployment from the docs in a real AWS account by someone who did not write them. The guide, the module and its tests are ready; this needs an account and a person

## Known gaps against the original plan

The original research and implementation plan is the yardstick. Everything below is
known, and none of it is hidden behind a claim elsewhere in the docs.

**Simulated or not yet tried for real**

- The model. Demos, tests and evals use the offline scripted mock. Claude is supported
  (`INTERLOCK_MODEL_PROVIDER=anthropic`) but has not been graded by the evals yet.
- The tools. Email writes to an outbox, change orders go to a simulated cost system, and
  SQL reads synthetic data.
- AWS and Kubernetes. The Terraform module is tested against mocked providers and the
  Helm chart is validated offline with kubeconform. Neither has been deployed to a real
  account or cluster, so the v1.0 gate of "a stranger deploys to AWS from the docs in under
  an hour" is still open.
- Entra ID. Sign-in works with any OIDC provider, but it has not been tried against a real
  Entra tenant.
- gVisor. It is an optional overlay for the code, SQL, worker and agent containers, not
  the default for every worker. On macOS the code sandbox has no memory cap (ADR 0020).

**Narrower than the plan**

- Memory scopes are `project` and `agent`. The plan also had `run` and `tenant`.
- Notifications go to an outbox or a Slack-compatible webhook. The plan named email and
  Microsoft Teams.
- The policy simulator tests one concrete call. The plan's "what would this change allow
  or deny on last week's runs" diff is not built.
- The console shows a run's decision timeline but cannot step through a finished run's
  inputs, outputs and cost (run replay).
- The status brief cites a source for every claim but carries no confidence per claim.

**Not built**

- A file-store tool server.
- A gateway load test. The plan's target is a p95 overhead under 50 ms per call at 50
  concurrent runs on one host.
- Eval-gated promotion. Evals run in CI, but passing them is not required before an agent
  version goes live in the registry.
- The A2A 1.0 router and signed Agent Cards (deferred in ADR 0017).

**Changed on purpose** (reasons in the [Phase 1 report](phase-1-report.md))

- Interlock's own model gateway instead of LiteLLM.
- The Anthropic SDK instead of Pydantic AI for the reference agent.
- Run tokens signed by the control plane instead of a Keycloak client per agent.

**Outside the code**: the demo video (storyboarded in [demo-script.md](demo-script.md)),
the article series and a meetup demo.

## Post-1.0 backlog
- [ ] Anomaly signals beyond denials: spend spikes, unusual tool sequences, per-agent thresholds
- [ ] Notifications by email with retries
- [ ] pgvector plus a learned embedding for memory recall, through the model gateway
- [ ] External penetration test against a deployed stack
- [ ] Amazon Cognito as a built-in identity provider option in the Terraform module
- [ ] Rotation of the Temporal payload key (a decoder that reads history written under the previous key)
- [ ] Docs site on Zensical (Material for MkDocs reaches end of life in May 2027; the same `mkdocs.yml` already builds with it)
- [ ] A2A between runtimes, when there is a second runtime to talk to (ADR 0017)
- [ ] Grade a real model with the evals, and run the timed AWS deployment from the docs
- [ ] Gateway load test against the plan's target (p95 under 50 ms at 50 concurrent runs)
- [ ] Eval-gated promotion of agent versions
- [ ] File-store tool server
- [ ] Run replay in the console
- [ ] Policy diff over past runs in the simulator
- [ ] `run` and `tenant` memory scopes
- [ ] Confidence per claim in the status brief
- [ ] Notifications by Microsoft Teams
