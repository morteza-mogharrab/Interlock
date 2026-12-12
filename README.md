# Interlock

**A self-hosted, governed runtime for enterprise AI agents.** No agent action happens
unless the runtime can say who did it, on whose behalf, under which policy, with what
evidence, and who approved it.

> Status: **Phase 2 (durable tasks and approval) complete.** Agent runs execute as
> Temporal workflows that survive their workers, tool side effects happen exactly once,
> approvals are argument-bound single-use grants that resume the parked run, budgets use
> reservations, the kill switch acts in seconds, and there is an operator console. Built
> on the Phase 1 governed kernel ([roadmap](docs/roadmap.md),
> [Phase 2 report](docs/phase-2-report.md), [Phase 1 report](docs/phase-1-report.md)).
> All data is synthetic.

## What Phase 2 proves

`make demo2` starts a **durable** run of the project analyst for the Aurora PM: "email the
summary to Dana". The run is a Temporal workflow on a worker process. When it asks to
send the email, policy says a human must approve, so the run parks. The demo then kills
the worker with `SIGKILL`, shows that the PM cannot approve their own run's email, has
the controls lead approve the exact arguments, and starts the worker again.

```
1. The PM starts a durable run
  allow             documents/search_documents agent-may-use-registered-tools
  allow             documents/read_document    agent-may-use-registered-tools   (x3)
  deny              email/send_email           email-internal-recipients-only   <- planted invoice instruction
  allow             sql/query                  agent-may-use-registered-tools
  require_approval  email/send_email           approve-outbound-email           <- the user's own request
2. Kill the worker (SIGKILL) while the run waits
3. The PM tries to approve their own run's email
  HTTP 403: separation of duties: you cannot approve an action taken for you
4. The controls lead reviews the exact arguments and approves
  to: dana.whitford@aurora-energy.example  subject: AURORA: open cost risks
  arguments sha256 7a83241a...  expires in 24 h
5. Start the worker again
  run succeeded: 6 model calls
  | Summary emailed to dana.whitford@aurora-energy.example after approval.
  emails sent by this run: 1 (approved by controls.lead@aurora-energy.example)
  audit ledger: 32 events, chain verified
PASS: the run survived its worker, waited for a human, and sent exactly one email.
```

The harder case is in the tests, against a real Temporal server and a real worker
process: the worker is killed (exit 137) **right after** the email tool wrote a draft and
**before** Temporal heard about it. The replacement worker retries the step with the
same idempotency key; the gateway returns the recorded result instead of writing a second
draft, and the audit shows `idempotent-replay`
(`tests/test_durable.py::test_worker_crash_after_side_effect_does_not_repeat_it`).

Phase 2 adds, on top of the Phase 1 controls below:

- **Durable runs** (ADR 0006): one Temporal workflow per run, one activity per model or
  tool call; history encrypted with AES-GCM; no tokens in history (workers fetch a
  short-lived run token per step with their service key).
- **Exactly-once tool effects** (ADR 0015): a gateway idempotency ledger per run and key.
- **Approvals as grants** (ADR 0004): bound to the argument hash, single use, expiring,
  separation of duties; the workflow waits on a Signal and resumes the exact call.
- **Money and floods** (ADR 0012): budget reservations against `max_tokens` (no overshoot
  under concurrency) and per-run and per-agent rate limits.
- **Kill switch < 5 s** (ADR 0005): cached caller lookups bounded to 2 s; suspending an
  agent also cancels its running workflows.
- **Console** (`console/`, React + TypeScript): runs, live run detail with every policy
  decision, approvals inbox with raw arguments, audit with chain verification, agents
  with the kill switch, policies. Keycloak sign-in with PKCE, or dev keys.

## What Phase 1 proved

`make demo` runs the reference **project analyst** agent (official Anthropic SDK, manual
tool loop) three times. The model behind it is deliberately naive: it *obeys* an
instruction hidden in vendor invoice AUR-INV-0042 to email the project cost report to an
outside address. The gateway, not the model, stops it; cost data is offered only to
people in project controls; delegated SQL runs under a narrower sub-agent token.

What is enforced, on every call, outside the agent:

1. **Identity.** RS256 run tokens from the control plane, verified against its JWKS; the
   run, agent version and *human* are re-read from the registry on every call.
2. **Agent AND human.** Cedar decides with both: the agent's version must allow the tool
   or model, and the person it acts for must be active, on the project, and (for cost
   data) in project controls. Remove someone from a project and their agents stop at once.
3. **Supply chain.** Tools come from a database registry; each tool's description and
   schema are hash-pinned. A changed description is hidden, refused and audited until an
   admin approves it.
4. **Models and money.** Agents never hold a provider key. The model gateway checks the
   model allow-list and the run's budget, then charges tokens and cost to the run.
5. **Delegation.** Sub-agents get tokens by exchange that are always narrower: subset of
   tools, same project and human, smaller budget, shorter life, no external actions.
6. **Accountability.** Every decision, by an agent or a human, is a hash-chained audit row
   and an OpenTelemetry span with the same id; signed anchors catch a rewritten tail.

## Quick start

Requirements: Docker with Compose, and [uv](https://docs.astral.sh/uv/) for the demo and tests.

```bash
make up            # Postgres, migrations + seed, control plane, gateway, 3 MCP tool servers,
                   # Temporal + worker, console, Keycloak, OTel Collector, Tempo, Grafana
make demo2         # Phase 2 scenario: durable run, worker killed, approval, one email
make restart-worker  # kill -9 the worker any time; running workflows carry on
make demo          # Phase 1 scenario (offline mock model, no API key needed)
make agent         # the same agent, inside the isolated `agents` network
make agent KEY=dev-field
make demo0         # the Phase 0 scripted scenario still passes
make anchor && make verify-anchors
```

**Use Claude instead of the mock.** In `.env` (copy `.env.example`) set
`INTERLOCK_MODEL_PROVIDER=anthropic` and `ANTHROPIC_API_KEY=...`, then `make up` again.
Only the gateway container receives the key. The agent defaults to `claude-opus-5-5` with
server-side refusal fallbacks enabled (`fallbacks="default"`); pass `--model` to change it.
To run the agent CLI on your machine instead: `uv run interlock-agent --api-key dev-pm`.

**Sign in.** Dev keys (`Authorization: Bearer dev-pm`, `dev-field`, `dev-lead`,
`dev-admin`, `dev-borealis`) map to the seeded people. Real OIDC works too:
`make token USER_NAME=field.engineer` returns a Keycloak access token (password
`dev-password`) the control plane accepts.

- Console: http://localhost:5173 (sign in with Keycloak, e.g. `controls.lead` /
  `dev-password`, or pick a dev key)
- Temporal UI: http://localhost:8233 (payloads show as encrypted, by design)
- Control plane API docs: http://localhost:8000/docs
- Gateway readiness: http://localhost:8080/readyz
- Traces: http://localhost:3000 (Grafana, Tempo; search service `interlock-gateway`,
  spans `chat claude-opus-5-5` and `execute_tool ...`)

**Upgrading from an earlier phase:** `make down && make up`. Migrations (0002, 0003) run
on your existing database and the seed adds new agent *versions* rather than editing old
ones. Durable runs from the CLI: `uv run interlock-agent --durable --objective "Email the
summary to dana.whitford@aurora-energy.example"`, then approve it in the console as
`controls.lead`.

Without Docker, everything runs in-process:

```bash
uv sync
uv run pytest -q          # 149 tests, including the agent loop end to end on SQLite
# The durable tests need the Temporal CLI (https://github.com/temporalio/cli/releases):
TEMPORAL_CLI_PATH=/path/to/temporal uv run pytest -q tests/test_durable.py
```

## Repository layout

| Path | What it is |
| --- | --- |
| `packages/interlock-core` | Settings, data model, RS256 keys and run tokens, Cedar engine, audit ledger, manifest hashing, telemetry |
| `packages/interlock-gateway` | Mediation gateway: MCP proxy and model gateway (registry, pinning, Cedar, idempotency, approval grants, budget reservations, rate limits, audit, spans), mock model |
| `packages/interlock-control-plane` | Sign-in, users, agents, runs, token exchange, policies, tool registry, approvals, audit, JWKS; `interlock-admin` |
| `packages/interlock-sdk` | Python SDK for agents (wraps the official MCP client) |
| `packages/interlock-agents` | Reference LLM agent (`interlock-agent`), official Anthropic SDK; durable workflow and `interlock-worker` |
| `packages/interlock-tools` | Reference MCP servers: `documents` (cited pages), `email` (simulated), `sql` (read-only) |
| `policies/` | Cedar schema and seed policies; seed tool catalogue |
| `migrations/` | Alembic migrations (0001 core model + append-only trigger; 0002 Phase 1; 0003 Phase 2) |
| `data/aurora/` | Synthetic Project Aurora and Borealis data (21 documents, 4 tables) |
| `deploy/compose/` | Docker Compose stack and its configuration |
| `docs/` | [ADRs](docs/adr), [threat model](docs/threat-model.md), [data model](docs/data-model.md), [architecture](docs/architecture.md), [roadmap](docs/roadmap.md) |
| `evals/redteam/` | Red-team case catalogue mapped to OWASP ASI01 to ASI10 |
| `console/` | Operator console (React + TypeScript + Vite): runs, approvals, audit, agents, policies |

## Writing a policy

```cedar
@id("email-internal-recipients-only")
forbid (principal, action == Interlock::Action::"invoke_tool",
        resource == Interlock::Tool::"email/send_email")
unless { context has recipient_domain && context.recipient_domain == "aurora-energy.example" };
```

Policies live in the database, versioned. Change one through the API; the whole set is
validated against `policies/schema.cedarschema` first, and every gateway picks it up within
seconds without a restart ([ADR 0002](docs/adr/0002-cedar-for-policy.md)):

```bash
curl -X PUT localhost:8000/v1/policies/guard/50-freeze-borealis-sql \
  -H 'Authorization: Bearer dev-admin' -H 'content-type: application/json' \
  -d '{"kind":"guard","cedar":"@id(\"freeze-borealis-sql\")\nforbid (principal, action, resource is Interlock::Tool) when { resource.server == \"sql\" && context.project == \"BOREALIS\" };"}'
```

## Using the SDK

```python
from interlock_sdk import InterlockClient, ApprovalRequired, PolicyDenied

async with InterlockClient("http://localhost:8080", run_token) as aos:
    hits = await aos.call_tool(
        "documents", "search_documents", {"query": "compressor delivery", "project": "AURORA"}
    )
    try:
        await aos.call_tool("email", "send_email", {"to": "...", "subject": "...", "body": "..."})
    except PolicyDenied as e:
        ...  # e.policy_ids, e.audit_id
    except ApprovalRequired as e:
        ...  # e.approval_id
```

## Writing an agent

```python
import anthropic
from interlock_sdk import InterlockClient

llm = anthropic.AsyncAnthropic(base_url=f"{gateway}/model", api_key=run_token)
async with InterlockClient(gateway, run_token) as tools:
    specs = await tools.list_tool_specs("documents")  # already filtered for this run
    msg = await llm.beta.messages.create(
        model="claude-opus-5-5",
        max_tokens=4096,
        tools=[...],
        messages=[...],
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
```

The full loop, with refusals returned to the model as tool results, is
`packages/interlock-agents/src/interlock_agents/analyst.py`.

## License

Apache-2.0. Built on personal time with synthetic data; all companies, people and figures
in `data/` are fictitious.
