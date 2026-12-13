# 0002. Cedar for authorization policy

- Status: accepted (Phase 1: policies now load from the `policy` table, hot-reloaded; see below)
- Date: 2026-12-12 (Phase 0)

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

## Phase 1 update
- Policies live in the `policy` table, versioned per name with author; files in
  `policies/` seed names the table has never seen. `PUT /v1/policies/{name}` validates the
  *whole resulting set* against the schema before saving; an empty body retires a policy;
  removing the last guard policy is refused.
- Gateways rebuild their engine when the set's fingerprint changes (checked every
  `INTERLOCK_POLICY_RELOAD_SECONDS`). A set that fails to load is logged and the last good
  set stays in force: a bad edit can never open the gate or take the gateway down.
- New entities and actions: `User` (in `context.user`), `Model`, `call_model`;
  `context.delegated` marks sub-agent runs.
