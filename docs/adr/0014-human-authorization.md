# 0014. Human sign-in and "agent AND human" authorization

- Status: accepted
- Date: 2026-12-12 (Phase 1)

## Context
An agent acting for a person must never reach more than that person could (the confused
deputy, OWASP ASI03). Phase 0 had no authentication on the control plane and took
`on_behalf_of` from the request body.

## Decision
- **Sign-in:** the control plane accepts OIDC access tokens (Keycloak in dev, Entra ID in
  production), verified against the provider's JWKS with issuer and audience checks. The
  identity provider proves *who*; Interlock's `app_user` table says *what*: `roles`
  (admin, operator, approver, viewer), `projects` and `disciplines`. Unknown or
  deactivated users are refused even with a valid token. Development API keys exist for
  the demo and are refused when `INTERLOCK_ENVIRONMENT=production`.
- **Runs:** `on_behalf_of` is always the signed-in user. Starting a run needs the
  operator role and membership of the project.
- **Policy:** the human is a Cedar `User` entity passed in `context.user`. Effective
  permission is the intersection of what the agent version allows and what the human may
  do: `user-must-be-active`, `user-must-belong-to-project`, and data rules such as
  `cost-data-requires-project-controls`. The user is re-read on every call, so removing
  someone from a project cuts off their agents at once.
- **Approvals:** deciding needs the approver role and project membership, and the person
  a run acts for cannot approve that run's actions (separation of duties).
- Every human action that changes what agents can do (agents, versions, kill switch,
  policies, manifests, users, approvals, runs, delegation) is an audit row with
  `agent=user:<email>`.

## Consequences
- Role assignment lives in Interlock, not in identity-provider groups. Group-to-role
  sync from Entra ID is a Phase 5 task.
- The console (Phase 3) uses the same OIDC flow with the `interlock-console` client.
