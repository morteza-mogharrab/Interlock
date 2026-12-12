# Phase 1 report: governed kernel

**Gate:** automated proof that the agent cannot call an unlisted tool, read another
project, or send email outside the company; every call appears in both the trace and the
ledger. **Result: met.** 112 tests pass on SQLite and PostgreSQL 16 (111 + 1 skipped on
SQLite, where the PostgreSQL-only trigger test is skipped); `ruff` and `mypy --strict`
are clean.

## Gate evidence

| Gate clause | Proved by |
| --- | --- |
| Cannot call an unlisted tool | `test_gateway.py::test_unregistered_tool_is_denied_and_not_forwarded`, `test_policy.py::test_unlisted_tool_is_denied`, delegated scope in `test_delegated_token_is_narrower_than_parent` |
| Cannot read another project | `test_cross_project_argument_is_denied`, `test_agent_never_exceeds_the_humans_projects`, SQL per-project database in `test_sql_tool.py::test_only_the_runs_project_exists` |
| Cannot send email outside | `test_e2e.py::test_analyst_injection_is_blocked_and_answer_is_cited` (real agent loop, model obeys the injection, nothing in the outbox), `test_policy.py::test_send_email_rules` |
| Every call in trace and ledger | `test_model_gateway.py::test_every_audited_call_has_a_matching_span`: each `tools/call` and `model/call` audit row has a span with the same audit id, trace id and decision |
| Ledger trustworthy | `test_audit.py`, `test_admin.py::test_rewritten_tail_no_longer_matches_anchor` |

## What was built

| Area | Delivered | ADR |
| --- | --- | --- |
| Run tokens | RS256, `kid`, JWKS endpoint, gateway JWKS cache with refetch on unknown `kid`, key rotation | 0005 |
| Delegation | `POST /v1/token/exchange` (RFC 8693 names): subset scope, same project and human, capped budget and lifetime, `act` claim, allow-list, depth 2, cascade cancel | 0005 |
| Human sign-in | OIDC (Keycloak realm with 5 users) and dev keys; `app_user` roles, projects, disciplines; operator/approver/admin checks | 0014 |
| Agent AND human | Cedar `User` entity; `user-must-be-active`, `user-must-belong-to-project`, `cost-data-requires-project-controls`, `delegated-runs-cannot-act-externally` | 0014 |
| Tool registry | `tool_server`/`tool` tables seeded from `policies/tools.json`; `context_map` per tool; admin listing | 0013 |
| Manifest pinning | Hash of name + description + schema; TOFU (dev) or strict; drift hidden, refused, audited; admin approval | 0013 |
| Policies | `policy` table, versions, whole-set validation, retire by empty text, hot reload with last-good fallback | 0002 |
| Model gateway | `/model/v1/messages`, Cedar `call_model`, budget, atomic accounting, `chat` spans, field and beta allow-lists | 0012 |
| Providers | Official `anthropic` SDK (fallbacks relayed) and an offline mock model that obeys injections | 0012 |
| SQL tool | Per-call in-memory SQLite with only the run's project; SELECT-only authorizer; recursion off; 2 s budget; 200-row cap | |
| Reference agent | `interlock-agents`: manual tool loop per the Claude API docs; refusals returned as tool results; optional delegation | |
| Isolation | `agents` internal network: agent container reaches only gateway and control plane | 0009 |
| Approvals | List and decide endpoints; separation of duties; approver must be on the project | 0004 |
| Audit | Human actions in the same chain (`agent=user:<email>`); `interlock-admin anchor`/`verify-anchors` (RS256-signed chain head) | 0007 |
| Migration 0002 | Reviewed autogenerate; works on a Phase 0 database with data; models-match-migrations test | |
| Phase 0 fixes | Collector image `0.115.1`; image built once by `migrate` so `make up` no longer races on the tag | |

## Deviations from the implementation plan (and why)

- **Run tokens are issued by the control plane, not Keycloak.** Their claims (run,
  project, scope, budget lineage) are registry facts. Keycloak and Entra ID authenticate
  humans. Per-agent OAuth clients would have handed each agent a long-lived secret.
- **Own model gateway instead of LiteLLM.** One identity, one policy engine, one ledger.
  LiteLLM can sit behind the endpoint later as a provider.
- **Plain Anthropic SDK loop instead of Pydantic AI for the reference agent.** The point of
  the reference agent is to show the governance boundary; a framework would hide the loop
  that the gateway mediates. Any framework that lets you set a base URL works unchanged.
- **Approval decisions are recorded, not yet resumed.** Resumption needs durable
  execution (Temporal), which is the Phase 2 gate.

## Known gaps (tracked)
See the end of the [threat model](threat-model.md). The main ones: signing keys in
Postgres until KMS (Phase 5), check-then-charge budgets (reservations in Phase 2), no
gateway rate limiting yet, anchors on a local volume until S3 Object Lock.

## Verification notes (honest)
- Verified here: full test suite on SQLite and PostgreSQL 16; the stack run as separate
  processes over real HTTP (JWKS fetched by the gateway from the control plane), the
  `interlock-agent` CLI, both demos, and the anchor CLI; migration 0002 applied to a
  Phase 0-shaped database with data.
- Not verified here: `docker compose up` itself (no Docker daemon in the build
  environment; the Compose file is validated with `docker compose config`), and calls to
  the real Anthropic API (no key in the build environment; the SDK request shape is tested
  against a mock transport).

## Size
About 5,500 lines of Python in `packages/` and 1,900 in `tests/`.
