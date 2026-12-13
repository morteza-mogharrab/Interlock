# Concepts

## The shape of the system

```
 people ──OIDC──▶ console / control plane ──run token──▶ agent (any framework)
                        │   ▲                                 │
                        │   │ JWKS                            │ MCP + model calls,
                        ▼   │                                 ▼ with the run token
                    Postgres ◀──────────────────────────── gateway ──▶ tool servers (MCP)
                  (registry, policies,                       │        model provider
                   approvals, audit)                         ▼
                                                    Temporal (durable runs)
```

- The **control plane** is where people and services ask for work. It holds the registry
  (people, projects, agents, tools, policies), issues run tokens, records approvals and
  serves the audit API.
- The **gateway** is the only way out for an agent. Every MCP tool call and every model
  call goes through it, and it decides each one with Cedar.
- **Tool servers** are ordinary MCP servers. They sit on a network only the gateway can
  reach and hold whatever credentials their system needs. The agent never sees those.
- **Agents** can be built with any framework. They get a run token and the gateway URL,
  and nothing else.

## People, projects and agents

A **person** has roles (`admin`, `operator`, `approver`, `project_director`, `viewer`,
or any role your policies name), the projects they work on, and disciplines such as
`project_controls` or `procurement`. People sign in with OIDC, or with development keys
outside production.

An **agent** is a registered identity with an owner and a sponsor. Each **agent version**
fixes its allowed tools, allowed projects and allowed models. A run always uses one
version, and a new version never changes a run already in progress. Suspending an agent
(the kill switch) stops all its runs within five seconds.

A **project** is the boundary most policies care about. A run is scoped to exactly one
project, and an agent version lists the projects it may ever be used on.

## Runs and run tokens

A **run** is one piece of work: an agent version, acting **on behalf of** a signed-in
person, on one project, with a budget. Starting a run returns a **run token**, an RS256
JWT valid for 15 minutes, signed by the control plane. Its claims carry:

- the run, the agent, the version and the project;
- `on_behalf_of`, which always comes from the signed-in person and never from the request
  body.

The gateway verifies the token against the control plane's JWKS. On every call it
re-reads the run, the agent's status and the person from the registry, cached for at most
2 seconds. Removing someone from a project stops their agents at once.

A run can hand work to a sub-agent by **token exchange**. The child token is always
narrower than the parent's: a subset of the tools, the same project and person, a smaller
budget, a shorter life, and no external actions.

**Durable runs** are Temporal workflows. Each model or tool call is an activity with an
idempotency key, so a worker killed mid-run is replaced without repeating side effects.
Workflow history is encrypted with AES-GCM and never contains a token.

## Tools and the registry

Tool servers are registered in the database, with a URL and each tool's **risk** (`read`,
`write`, `external` or `compute`) and **context map**. The gateway hashes every tool's
description and schema the first time it sees them. When a manifest changes, the tool is
hidden and refused until an admin approves the new hash. This defends against changed
tool descriptions and rug pulls (ADR 0013).

## Policies

Policies are Cedar, stored in the database with versions and validated as a whole set
against `policies/schema.cedarschema` before any change is saved. Gateways pick up changes
within seconds. There are two kinds:

- **Guard** policies decide allow or deny. Anything not permitted is denied, and a
  `forbid` always wins.
- **Approval** policies run only after the guard set allows a call. A matching `permit`
  means "allowed, but only once a person approves". Its `@approver_role` annotation names
  who may decide, and `@escalate_to` names who is reminded if they do not.

Every policy carries an `@id`, so refusals and audit rows can name the rule.

### What a policy can see

| | |
|---|---|
| `principal` | the agent: `slug`, `status`, `version`, `allowed_tools`, `allowed_projects`, `models` |
| `resource` | the tool (`name` such as `bids/recommend_award`, `server`, `risk`) or the model |
| `context.project`, `context.run_id`, `context.delegated` | from the run token |
| `context.user` | the person: `email`, `roles`, `projects`, `disciplines`, `active` |
| context slots | typed facts the gateway derives from the call's arguments (below) |

### Context slots: the workload contract

Policies never see raw tool arguments. Each tool's **context map** tells the gateway
which argument fills which typed slot, and how to transform it:

```yaml
recommend_award:
  risk: write
  context:
    target_project: {from_arg: project, transform: upper}
    item:           {from_arg: vendor_id, transform: upper}
    amount:         {from_arg: amount, transform: int}
    currency:       {from_arg: currency, transform: upper}
```

| Slot | Type | Typical use |
|---|---|---|
| `target_project` | String | the project a tool is asked about (the baseline forbids a mismatch) |
| `recipient_domain` | String | where a message goes |
| `amount_usd`, `amount_cad` | Long | money in a named currency |
| `amount` | Long | any whole-unit amount, with `currency` beside it |
| `currency` | String | `CAD`, `USD`, ... |
| `item` | String | the thing acted on: a vendor id, a file path, a part number |
| `category` | String | a kind or class |
| `labels` | Set of String | a list argument |

| Transform | Does |
|---|---|
| `upper`, `lower` | case-folds a string; any other type is dropped |
| `int` | a whole number from an int or a numeric string; booleans are dropped |
| `email_domain` | the domain of a single, well-formed address |
| `path` | normalises a relative path; anything that escapes the root (`a/../../x`) is dropped |
| `set` | a list of strings, trimmed, lower-cased and de-duplicated |

A value that does not fit is **left out**, never guessed. That is why policies say
`unless { context has item && ... }`: a missing slot fails closed. The slots and
transforms are fixed by the v1.0 schema. A workload that needs new facts maps them onto
these slots rather than changing the runtime (ADR 0023).

## Approvals

When an approval policy matches, the gateway records an **approval request** bound to the
SHA-256 of the exact arguments. The agent gets `require_approval` with the request id.

- Only people with the named role, and never the person the run acts for, can decide.
- An approved request is a **grant**. It can be used once, it expires (24 hours by
  default), and the agent must retry with identical arguments to use it.
- Reminders and escalation run as workflow timers. Notifications carry no arguments, only
  a console link.

## Audit

Every decision is an `audit_event` row: allow, deny, approval, sign-in, policy change,
kill switch. The table is append-only, and a trigger refuses updates and deletes. Each row
hashes the previous one, so editing history breaks the chain. Secrets, raw arguments and
prompts are never stored, only their hashes.

Each row shares its id with an OpenTelemetry span. `interlock-admin anchor` signs the
chain head on a schedule; in production, anchors go to S3 under Object Lock in compliance
mode. `interlock-admin verify-anchors` proves the history has not been rewritten since.

## Safety nets

- **Budgets and rate limits** stop runaway loops and spend. The rate limits are per run
  and per agent, and shared across gateway replicas in production.
- **Anomaly stops** react to repeated refusals. A run that keeps being refused is stopped
  with its children, and an agent whose runs keep being stopped is flagged to its owner.
- **Injection flags** mark tool results that carry hidden text or instructions addressed to
  an AI. The results are still delivered, unedited.
- **The code sandbox** (`code/run_python`) runs model-written Python with no network, no
  environment and tight limits.
