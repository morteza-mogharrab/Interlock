# Quick start

The whole stack runs on a laptop with Docker. Everything is offline by default: a
scripted mock model stands in for Claude, and all data is synthetic.

## Requirements

- Docker with Compose v2 (Docker Desktop, OrbStack, Colima or Docker Engine).
- [uv](https://docs.astral.sh/uv/) for the demos, the tests and `interlock-admin`.
- About 6 GB of free memory for the full stack.

## Start it

```bash
git clone <your fork> interlock && cd interlock
cp .env.example .env
uv sync
make up
```

`make up` builds the image once, then starts the following:

- Postgres, plus migrations and the seed.
- The control plane and the gateway.
- Five MCP tool servers: documents, email, sql, changes, and the sandboxed code tool.
- Temporal and a worker.
- The console.
- Keycloak.
- An OpenTelemetry collector with Tempo and Grafana.

| | |
|---|---|
| Console | <http://localhost:5173> (Keycloak user `controls.lead`, password `dev-password`, or a dev key) |
| Control plane API | <http://localhost:8000/docs> |
| Gateway readiness | <http://localhost:8080/readyz> |
| Temporal UI | <http://localhost:8233> (payloads are encrypted, by design) |
| Traces | <http://localhost:3000> (Grafana, Tempo) |

## Run the v1.0 demo

```bash
make workloads   # build and start the two workloads' tool servers, apply their manifests
make demo5
```

`make workloads` does what any team bringing a workload would do. It starts their tool
servers on the tools network, then applies `workloads/*/workload.yaml` through the control
plane's API with an admin key. The demo then runs four scenes:

1. The bid analyst recommends an award on RFQ-2027-021. The buyer and the controls lead
   try to approve it and are refused (HTTP 403), and then the procurement lead approves.
2. A hijacked bid analyst follows the instructions a vendor planted in its bid notes. It
   tries to email the evaluation outside the company and to award to a debarred vendor.
   Both are refused.
3. The coding agent runs the repository's tests in the code sandbox and fixes the bug. It
   proves the fix with the same tests and merges after a code reviewer approves.
4. A rogue coding agent tries to add a CI step that sends secrets out, directly and through
   `calcs/../.github/...`. Both are refused by `factory-protected-paths`.

The demo ends with `audit ledger: N events, chain verified` and `PASS`.

## Earlier scenarios

Each phase's demo still passes:

```bash
make demo4     # code sandbox, anomaly stop, notifications, graded evals
make demo3     # specialist agents, memory review, delegation of authority
make demo2     # durable run, worker killed mid-run, approval, exactly one email
make demo      # the governed kernel: a poisoned invoice cannot make the agent email out
make redteam   # 67 attacks across OWASP ASI01 to ASI10, with a report
make evals     # grade fresh status assessments against the data
```

## Sign in

Development keys map to seeded people: `dev-admin`, `dev-pm`, `dev-lead`, `dev-field`,
`dev-borealis`, `dev-director`, `dev-procurement` and `dev-reviewer`. Send one as
`Authorization: Bearer dev-pm`. The control plane refuses these keys when
`INTERLOCK_ENVIRONMENT=production`. Real OIDC works too: `make token
USER_NAME=field.engineer` returns a Keycloak access token.

## Use Claude

In `.env`, set `INTERLOCK_MODEL_PROVIDER=anthropic` and `ANTHROPIC_API_KEY=...`, then run
`make up` again. Only the gateway container receives the key. The reference agent defaults
to `claude-opus-5-5` with server-side refusal fallbacks.

## Without Docker

Everything also runs in-process, against SQLite:

```bash
uv run pytest -q
# The durable tests need the Temporal CLI binary:
TEMPORAL_CLI_PATH=/path/to/temporal uv run pytest -q
```

## Next

- [Concepts](concepts.md) explains what you just watched.
- [Bringing a workload](workloads.md) shows how the two workloads were built.
- [AWS](operating/aws.md) deploys the same thing to your account in under an hour.
