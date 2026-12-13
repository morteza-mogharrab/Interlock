# 0005. Run tokens and agent identity

- Status: accepted; revised in Phase 1 to RS256, JWKS and token exchange
- Date: 2026-12-12 (Phase 0, revised in Phase 1)

## Context
The gateway must know, for every call: which agent and version, which run, which human
it acts for, which project, and until when. Microsoft Entra Agent ID and AgentCore
Identity both model agents as first-class non-human identities with on-behalf-of flows.
Phase 0 used HS256 with a shared secret, which let anyone holding the gateway's config
mint tokens.

## Decision
- A run token is a short-lived JWT (default 15 minutes) with `sub=agent:<slug>`,
  `agent_id`, `agent_version`, `tenant`, `run_id`, `project`, `obo` (the human), `jti`.
- **Signing (Phase 1):** the control plane signs with RS256 keys kept in the
  `signing_key` table and publishes the public halves at `/.well-known/jwks.json`. The
  gateway verifies against that JWKS, caches it, and refetches on an unknown `kid`, so
  `interlock-admin rotate-key` never breaks live tokens. The gateway never sees a private
  key. Only RS256 is accepted (no `alg=none`, no HS256 algorithm confusion; both tested).
- **Delegation (Phase 1):** a running agent exchanges its token at
  `POST /v1/token/exchange` (RFC 8693 field names) for a sub-agent token. The child run
  has `parent_run_id`, the same project and human, `scope_tools` that must be a subset of
  both the parent's effective tools and the child agent's own tools, a budget no larger
  than what the parent has left, a lifetime no longer than the parent token's, and an
  `act` claim naming the parent run. The parent's agent version must list the child in
  `config.may_delegate_to`; depth is capped at 2. Finishing a parent cancels its children.
- The gateway re-checks the registry on every call (agent status, version, run status,
  token-to-run match including the delegation chain), so revocation is immediate.
- **Who issues what:** Keycloak (dev) or Entra ID (production) authenticates *humans*
  (ADR 0014). Run tokens are issued by Interlock because their claims (run, project,
  scope, budget lineage) are registry facts the identity provider does not own.

## Consequences
- Private keys live in Postgres in Phase 1. Phase 5 moves signing to AWS KMS (the JWKS
  contract does not change).
- Revisits the Phase 0 plan of "one Keycloak client per agent": that model gave each
  agent a long-lived client secret, which is the thing we want agents not to hold.
- Entra Agent ID can be added later as an *additional* attestation of agent identity
  without changing `RunClaims`.

## Phase 2 update: kill-switch latency
The gateway caches the caller context (token claims, run, agent version, human) for
`INTERLOCK_CALLER_CACHE_SECONDS` (default 2 s) so hot paths do not hit the database on
every call. That bounds kill-switch latency: a suspended agent, a finished run or a
removed project member is refused within the cache window
(`tests/test_effects.py::test_kill_switch_takes_effect_within_the_cache_window`; the
gate is under 5 s). Durable workers get run tokens per step from the control plane,
which refuses once the run or agent is stopped (ADR 0006).
