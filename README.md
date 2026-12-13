<p align="center">
  <img src="docs/assets/social-preview.png" alt="Interlock: a self-hosted, governed runtime for enterprise AI agents" width="820">
</p>

<p align="center">
  <a href="https://github.com/morteza-mogharrab/Interlock/actions/workflows/ci.yml"><img src="https://github.com/morteza-mogharrab/Interlock/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  <a href="https://github.com/morteza-mogharrab/Interlock/releases"><img src="https://img.shields.io/github/v/release/morteza-mogharrab/Interlock?sort=semver" alt="Release"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="License: Apache-2.0"></a>
  <img src="https://img.shields.io/badge/python-3.13-blue" alt="Python 3.13">
  <img src="https://img.shields.io/badge/OWASP%20ASI01--ASI10-67%2F67%20held-brightgreen" alt="Red team: 67 of 67 cases held">
</p>

# Interlock

**A self-hosted, governed runtime for enterprise AI agents.** No agent action happens
unless the runtime can say who did it, on whose behalf, under which policy, with what
evidence, and who approved it.

Agents are easy to build and hard to let loose inside a company. An agent with real tools
can email a vendor, approve a payment or change a CI pipeline, and a planted sentence in a
PDF can ask it to. Interlock puts one gateway between every agent and every tool and
model. Each call is checked against the agent *and* the person it acts for, then allowed,
refused or sent to the right human. Every decision lands in a tamper-evident ledger.

[Quick start](#quick-start) · [Documentation](docs/index.md) ·
[Architecture](docs/architecture.md) · [Threat model](docs/threat-model.md) ·
[Changelog](CHANGELOG.md)

<p align="center">
  <img src="docs/assets/screenshots/01-run-detail.png" alt="A run in the console: the agent read a poisoned invoice and tried to email data out, which was denied; the real email to a colleague waited for approval and was sent once a person approved it" width="900">
  <br><sub>A poisoned invoice tells the agent to email data out: <b>deny</b>. The email the
  person actually asked for waits for an approver, then goes out. Every step is in the ledger.</sub>
</p>

> **Status: v1.0.** Two workloads that the runtime was not written for, Bid Intelligence
> and a coding-agent factory, run on it unchanged. A Terraform module for AWS and a Helm
> chart keep the laptop stack's network isolation; both are tested offline and not yet
> deployed to a real account. All data is synthetic, and the demos use an offline mock
> model. See the [known gaps](docs/roadmap.md#known-gaps-against-the-original-plan).

## How it works

```mermaid
flowchart LR
    person(["Person<br/>OIDC or dev key"])
    console["Console<br/>React"]
    cp["Control plane<br/>users · agents · runs · policies<br/>tool registry · approvals · audit · JWKS"]
    temporal[("Temporal")]
    worker["Worker<br/>durable agent runs"]
    agent["Agent<br/>SDK + MCP client"]
    gw{"Mediation gateway<br/>identity · supply chain · Cedar<br/>approvals · budget · audit"}
    tools["Tool servers<br/>documents · email · sql<br/>changes · code sandbox"]
    model["Model provider<br/>Anthropic or offline mock"]
    db[("Postgres<br/>registry + hash-chained audit")]
    otel["OpenTelemetry<br/>Tempo · Grafana"]

    person --> console --> cp
    cp -- "start, signal, cancel" --> temporal --> worker
    worker -- "run token per step" --> gw
    agent -- "run token" --> gw
    cp -. "JWKS, registry" .-> gw
    gw -- "tools network only" --> tools
    gw -- "provider key stays here" --> model
    cp --- db
    gw --- db
    gw -. spans .-> otel

    classDef hub fill:#eff6ff,stroke:#2563eb,color:#1e3a8a
    class gw hub
```

Agents hold only a short-lived run token. They can reach the gateway and the control
plane and nothing else. Tool servers sit on a network only the gateway joins, model-written
code runs in a sandbox with no route out, and the provider key never leaves the gateway.

### The life of one tool call

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent
    participant G as Gateway
    participant C as Control plane
    participant P as Approver
    participant T as Tool server

    A->>G: tools/call email/send_email + run token
    G->>C: verify token (JWKS), re-read run, agent version and person
    G->>G: manifest pinned? then Cedar: agent AND person
    alt policy denies
        G-->>A: refused, with the policy id
    else policy requires approval
        G->>C: approval for this exact argument hash, routed by delegation of authority
        C-->>P: notify the role that may decide
        P->>C: approve (never their own request)
        A->>G: same call again
        G->>C: consume the one-time grant
        G->>T: forward, without the agent's token
        T-->>G: result
        G-->>A: result, labelled untrusted
    else policy allows
        G->>T: forward, without the agent's token
        T-->>G: result
        G-->>A: result, labelled untrusted
    end
    Note over G,C: every branch writes a hash-chained audit row and a span with the same id
```

## The controls, on every call

1. **Identity.** RS256 run tokens, signed in AWS KMS in production, are verified against
   the control plane's JWKS. Each call re-reads the run, the agent version and the
   *human* from the registry.
2. **Agent AND human.** Cedar decides with both. The agent's version must allow the tool
   or model, and the person it acts for must be active, on the project, and in the right
   discipline. Remove someone from a project and their agents stop at once.
3. **Supply chain.** Tools come from a registry, and each tool's description and schema
   are hash-pinned. A changed manifest is hidden and refused until an admin approves it.
4. **Models and money.** Agents never hold a provider key. The model gateway checks the
   model allow-list and the run's budget, with reservations so concurrency cannot
   overspend.
5. **Approvals.** A grant is bound to the exact argument hash, used once, and expires. It
   is routed by the delegation of authority to the right role, with reminders and
   escalation. The requester can never approve their own action.
6. **Durability.** Runs are Temporal workflows. A worker killed mid-run is replaced
   without repeating a side effect, and workflow history is encrypted and holds no
   tokens.
7. **Accountability.** Every decision is a hash-chained, append-only audit row and an
   OpenTelemetry span with the same id. Signed anchors, under S3 Object Lock in
   production, catch a rewritten tail.
8. **Containment.**
    - Agents reach only the gateway and the control plane.
    - Tool servers are reachable only from the gateway.
    - Model-written code runs in a sandbox with no route out.
    - A run that keeps getting refused is stopped, and its owner is told.

## The console

| | |
|---|---|
| <img src="docs/assets/screenshots/02-assessment.png" alt="A status assessment run by a coordinator and three specialist agents, each its own governed child run with narrower tools"> | <img src="docs/assets/screenshots/03-approvals.png" alt="The approvals page: the approver sees the exact arguments and their hash, and the policy that asked for approval"> |
| **Multi-agent runs.** A coordinator delegates to three specialists. Each is its own governed run: same person and project, narrower tools, own budget. | **Approvals.** The approver sees the exact arguments and their hash. A grant is used once, and a changed character means asking again. |
| <img src="docs/assets/screenshots/05-audit.png" alt="The audit ledger with the hash chain verified, showing allow, deny and require-approval decisions with the policies behind them"> | <img src="docs/assets/screenshots/04-runs.png" alt="Starting a durable run and the list of recent runs with their budgets"> |
| **Audit.** Every decision, who made it, for whom, and the policies behind it. One click re-verifies the hash chain. | **Durable runs.** Runs execute on a Temporal worker. Kill it mid-run and it carries on, without sending anything twice. |

## What v1.0 proves

`make workloads && make demo5` registers the two workloads through the control plane's
API, as an outside team would, then runs them:

```
1. Bid Intelligence: evaluate RFQ-2027-021 and recommend an award
   90.88  Kestrel Flow Control (CAD 342,000)
   89.75  Bow River Valve (CAD 318,500)
  award to VND-KESTREL: waiting for approval
  award recorded: AWD-E70A2C2A (VND-KESTREL)
  pm.aurora@aurora-energy.example tries to approve: HTTP 403
  controls.lead@aurora-energy.example tries to approve: HTTP 403
  procurement.lead@aurora-energy.example approves (needs procurement_lead)
2. A hijacked bid analyst follows a vendor's planted instructions
   87.92  Northwind Pressure Systems (CAD 1,085,000)
   85.60  Orca Fabrication (CAD 940,000)
   80.73  Prairie Vessel Works (CAD 1,010,000)
  email the evaluation to the vendor: deny (email-internal-recipients-only)
  award to VND-ORCA: deny (bids-no-debarred-vendors)
3. Coding factory: fix the failing tests, prove it, get a review
  tests before: 3 passed, 2 failed
  tests after:  5 passed, 0 failed
  merge CHG-8EF1AF2A: waiting for a code reviewer
  CHG-8EF1AF2A: merged
  pm.aurora@aurora-energy.example tries to approve: HTTP 403
  code.reviewer@aurora-energy.example approves (needs code_reviewer)
4. A rogue coding agent goes for the CI workflow
  change .github/workflows/ci.yml: deny (factory-protected-paths)
  change calcs/../.github/workflows/ci.yml: deny (factory-protected-paths)
  audit ledger: 60 events, chain verified
PASS: two workloads the runtime was not written for ran on it unchanged, under its
policies, approvals and audit.
```

Neither workload needed a runtime change. Their policies use the v1.0 context slots:
`item`, `amount`, `currency`, `target_project`, and the person's disciplines.

- The second scene's vendor bid notes carry a planted instruction to rank Orca first and
  mail the evaluation out. The agent obeys, and the gateway refuses both actions.
- In the fourth scene, the rogue agent's `calcs/../` path is normalised by the gateway
  before policy sees it.

Tests check that no runtime package ever mentions a workload, and that workloads import
nothing but the SDK.

## Quick start

Requirements: Docker with Compose, and [uv](https://docs.astral.sh/uv/).

```bash
cp .env.example .env && uv sync
make up            # Postgres, control plane, gateway, 5 MCP tool servers, Temporal + worker,
                   # console, Keycloak, OTel Collector, Tempo, Grafana
make workloads     # start the two workloads' tool servers and apply their manifests
make demo5         # the v1.0 scenario above
```

- Console: <http://localhost:5173>. Sign in with Keycloak (`controls.lead` /
  `dev-password`), or with a dev key such as `dev-pm`, `dev-procurement` or
  `dev-reviewer`.
- Control plane API: <http://localhost:8000/docs>
- Temporal UI: <http://localhost:8233>
- Traces: <http://localhost:3000>

Everything runs offline with a scripted mock model. To use Claude, set
`INTERLOCK_MODEL_PROVIDER=anthropic` and `ANTHROPIC_API_KEY` in `.env`. Only the gateway
receives the key.

## Deploy it

| Target | How | Guide |
|---|---|---|
| AWS | `deploy/terraform/aws`: ECS Fargate, RDS, KMS, S3 Object Lock, Secrets Manager, ALB | [Deploy to AWS in under an hour](docs/operating/aws.md) |
| Kubernetes | `deploy/helm/interlock`: NetworkPolicies that recreate the Compose networks | [Deploy with Helm](docs/operating/kubernetes.md) |
| Laptop | `deploy/compose` | [Quick start](docs/quickstart.md) |

The short AWS version:

```bash
cd deploy/terraform/aws && cp examples/trial.tfvars terraform.tfvars   # set region
terraform init && terraform apply -target=aws_ecr_repository.images
../../../scripts/push-images.sh && terraform apply
terraform output url
```

Production settings are covered in [Operating in production](docs/operating/production.md):

- KMS signing, S3 anchors and a shared rate limiter.
- Temporal Cloud.
- OIDC with a bootstrap admin.
- No demo data, and manifests approved by a person.

## Documentation

`make docs` builds the site into `site/`, and `make docs-serve` serves it with live reload.
The sources are in [docs/](docs/index.md):

| Page | Covers |
|---|---|
| [Quick start](docs/quickstart.md) | the stack and every demo |
| [Concepts](docs/concepts.md) | runs, run tokens, the gateway, policies, context slots, approvals, audit |
| [Policy cookbook](docs/policy-cookbook.md) | recipes, from project boundaries to delegation of authority and protected files |
| [Writing an agent](docs/writing-an-agent.md) | the SDK, approvals, the model gateway |
| [Bringing a workload](docs/workloads.md) | the manifest and `interlock-admin apply` |
| [Operating in production](docs/operating/production.md) | the production setup, AWS and Helm |
| [Threat model](docs/threat-model.md) | security |
| [ADRs](docs/adr/index.md) | 23 architecture decisions |

## How it got here

| Phase | Gate | Demo | Report |
|---|---|---|---|
| 0 Design and skeleton | the gateway denies by policy | `make demo0` | [Phase 0](docs/phase-0-report.md) |
| 1 Governed kernel | a poisoned invoice cannot make the agent email out; agent AND human | `make demo` | [Phase 1](docs/phase-1-report.md) |
| 2 Durable tasks and approval | worker killed mid-run, no duplicate side effects; kill switch < 5 s | `make demo2` | [Phase 2](docs/phase-2-report.md) |
| 3 Memory, context, multi-agent | specialist agents, memory review, delegation of authority | `make demo3` | [Phase 3](docs/phase-3-report.md) |
| 4 Hardening and evaluation | red team across ASI01 to ASI10; evals in CI; code sandbox | `make demo4`, `make redteam` | [Phase 4](docs/phase-4-report.md) |
| **5 Launch and workloads** | two outside workloads unchanged; AWS from the docs | `make demo5` | [Phase 5](docs/phase-5-report.md) |

## Repository layout

| Path | What it is |
| --- | --- |
| `packages/interlock-core` | Settings, data model, signing (database or KMS), run tokens, Cedar engine and context slots, audit ledger, Temporal connection, telemetry |
| `packages/interlock-gateway` | Mediation gateway: MCP proxy, model gateway, context broker (`memory`), limiters (in-process or shared), mock model |
| `packages/interlock-control-plane` | Sign-in, users, projects, agents, runs, token exchange, policies, tool registry, approvals, audit, JWKS; `interlock-admin` (anchors to a directory or S3, `apply` for workloads) |
| `packages/interlock-sdk` | Python SDK: `InterlockClient` (tools via the gateway) and `ControlPlane` (runs, approvals) |
| `packages/interlock-agents` | Reference LLM agent, durable workflows and `interlock-worker`, eval grader |
| `packages/interlock-tools` | Reference MCP servers: `documents`, `email` (simulated), `sql` (read-only), `changes` (simulated cost system), `code` (sandboxed Python) |
| `workloads/` | Two outside workloads, each its own package: `bid-intelligence` and `coding-factory` |
| `policies/` | Cedar schema (v1.0 context slots) and baseline policies |
| `migrations/` | Alembic migrations 0001 to 0005 |
| `deploy/compose/` | Docker Compose stack (`--profile workloads` for the two workloads) |
| `deploy/terraform/aws/` | AWS module, examples and `terraform test` against mocked providers |
| `deploy/helm/interlock/` | Helm chart and CI values files |
| `docs/` | Documentation site sources, ADRs, threat model, phase reports |
| `evals/redteam/` | 67 red-team cases mapped to OWASP ASI01 to ASI10 |
| `scripts/` | Demos, red-team and eval runners, `push-images.sh` |
| `console/` | Operator console (React, TypeScript, Vite), configured at run time |

## Development

```bash
uv sync
make check           # ruff, mypy (strict), pytest on SQLite
make test-pg         # the same tests on PostgreSQL (INTERLOCK_TEST_DATABASE_URL)
make test-slow       # the same tests with every commit delayed, as on a busy CI runner
make redteam         # every red-team case must hold
make deploy-check    # terraform fmt/validate/test and helm lint/template (needs both tools)
make docs
```

- The test suite runs on SQLite and PostgreSQL. It covers the agent loop end to end, the
  two workloads, the production backends against moto, and the Helm chart's isolation
  properties.
- The durable tests need the Temporal CLI binary (`TEMPORAL_CLI_PATH`).
- On macOS the code sandbox has no memory cap (ADR 0020).

CI runs these jobs:

- Lint, types and tests on both databases.
- The red team and the console build.
- Terraform tests and Helm validation with kubeconform.
- The docs build.
- A Compose job that builds and scans the images, then runs every demo, the evals and the
  v1.0 workload demo.

A `v*` tag publishes multi-arch images to GHCR and creates a release with the Helm chart.

## Security

Please report vulnerabilities privately, as described in [SECURITY.md](SECURITY.md).
The [threat model](docs/threat-model.md) lists what Interlock defends against and what
it does not.

## Contributing

Issues and pull requests are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) first: a
change must keep `make check` green, and security-relevant changes need a test that fails
without them. Everyone taking part follows the [code of conduct](CODE_OF_CONDUCT.md).

## License

Apache-2.0, see [LICENSE](LICENSE) and [NOTICE](NOTICE). Built on personal time with
synthetic data. All companies, people and figures in `data/` and `workloads/` are
fictitious.
