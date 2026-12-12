# 0005. Run tokens and agent identity

- Status: accepted (Phase 0 mechanism is temporary)
- Date: 2026-12-15

## Context
The gateway must know, for every call: which agent and version, which run, which human
it acts for, which project, and until when. Microsoft Entra Agent ID and AgentCore
Identity both model agents as first-class non-human identities with on-behalf-of flows.

## Decision
- A run token is a short-lived JWT (default 15 minutes) with `sub=agent:<slug>`,
  `agent_id`, `agent_version`, `tenant`, `run_id`, `project`, `obo` (the human), `jti`.
- The gateway also re-checks the registry on every call, so a suspended agent, retired
  version or finished run is cut off immediately, not when the token expires.
- **Phase 0:** the control plane signs tokens with HS256 and a shared secret.
- **Phase 1:** each agent becomes a Keycloak OAuth client (realm provisioned in
  `deploy/compose/keycloak/`); the control plane uses RFC 8693 token exchange to mint run
  tokens, and sub-agents get narrower tokens by exchange. Entra ID is supported as an
  alternative provider. `RunClaims` stays the same, so gateway code does not change.

## Consequences
- HS256 means the gateway and control plane share a secret; acceptable for a single-host
  dev stack only. Phase 1 must switch to asymmetric keys verified via JWKS.
