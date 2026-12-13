# 0023. The workload contract: generic context slots and apply through the API

- Status: accepted
- Date: 2026-12-12 (Phase 5)

## Context
The second half of the v1.0 gate: "two workloads you did not write the runtime for run on
it unchanged". Until Phase 5, every policy fact was tied to the Aurora domain:

- `recipient_domain` for email;
- `amount_usd` for commitments;
- `amount_cad` for change orders.

Tools, people and projects reached the registry through a seed script that read local
files and wrote to the database. Each new domain would have needed a schema change and a
runtime release. A team would also have needed database access to register anything.

## Decision
- **Generic, typed context slots** in the Cedar schema, all optional: `amount` (Long),
  `currency`, `item`, `category` (String) and `labels` (Set of String). With
  `target_project` and the earlier slots, they are the v1.0 contract and change only in a
  major version.
- **More transforms** for a tool's context map:
    - `upper` and `lower`;
    - `int`, which rejects booleans;
    - `path`, which normalises and drops anything that leaves the root;
    - `set`, which trims, lower-cases and removes duplicates.
  A value that does not fit is left out, never coerced, so policies fail closed with
  `context has`. `validate_context_map` rejects unknown slots and transforms when a tool
  server is registered.
- **Registration through the public API.** New routes `POST/GET /v1/projects` and
  `PUT /v1/tool-servers/{name}` join the existing user, policy and agent routes. All of
  them are admin-only, validated and audited. Re-registering a server with a new URL
  resets its manifest pins. Tools the request leaves out are disabled, not deleted.
- **A manifest and a command.** `interlock-admin apply workload.yaml` makes the registry
  match a manifest of projects, people, tool servers, policies and agents, using only
  that API with an admin token. It is idempotent. People are merged, never stripped of
  access. `${VAR:-default}` expansion handles per-environment URLs.
- **An SDK client for the control plane** (`ControlPlane`), so workload agents need
  nothing but `interlock-sdk`.
- **Two workloads in the repository** (`workloads/`), each its own package and image
  target. Tests enforce the boundary in both directions: no runtime package mentions a
  workload, and no workload imports anything but the SDK and the standard library.

## Consequences
- A new domain is a manifest and a tool server. Bid Intelligence and the coding factory
  needed no runtime change. Their whole policy vocabulary is `item`, `amount`,
  `currency`, `target_project` and the person's disciplines.
- The slots are deliberately few. A workload with two amounts of different meaning
  cannot express both in one call. It splits the tool, or a future major version adds
  slots. Generic slots trade some policy readability (`context.item` rather than
  `context.vendor_id`) for no schema churn. The context map in the manifest documents
  what each slot means for that tool.
- Admin tokens can now reshape the registry over HTTP. That was already true for policies
  and agents. Every change is in the audit ledger under the admin's name.
- The seed remains for the built-in tools and the demo tenant. Production uses the API
  for everything else.
