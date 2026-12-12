# 0002. Cedar for authorization policy

- Status: accepted
- Date: 2026-12-15

## Context
Options: Cedar, OPA/Rego, hand-written RBAC. Policies here are read by security and
compliance reviewers, not only engineers, and a policy change must be explainable.

## Decision
Use Cedar (via `cedarpy`), deny by default.
- Policies live in `policies/guard/*.cedar` and `policies/approval/*.cedar` and are
  validated against `policies/schema.cedarschema` at start-up and in CI. The gateway
  refuses to start on a parse error, a schema error, a missing `@id`, or an empty guard set.
- Every policy has an `@id("...")`. Refusals and audit rows carry those ids.
- Entities: `Agent` (status, version, allowed tools, allowed projects) and `Tool` (name,
  server, risk). Context: project, on-behalf-of, run id, and typed attributes the gateway
  derives from arguments (`recipient_domain`, `target_project`, `amount_usd`) using
  `policies/tools.json`. Policies never see raw argument blobs.
- Two actions: `list_tool` (a denied tool is hidden from `tools/list`) and `invoke_tool`.

## Consequences
- Readable, analyzable policies; same language as AgentCore Policy, which helps clients.
- Deriving context from arguments is explicit per tool. A tool with no mapping exposes
  no argument attributes, so argument-level rules fail closed (`context has ...`).
- Phase 1 moves policies into the `policy` table with versions and authorship; Phase 4
  adds a simulator that replays last week's decisions against a proposed change.
