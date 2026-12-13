# Phase 5 report: launch and first workloads (v1.0)

**Gate:** "a stranger deploys it to AWS from the docs in under an hour, and two workloads
you did not write the runtime for run on it unchanged."

**Result:**

- The **workloads half is met and tested.**
- The **deployment half is built, tested against mocked AWS and documented.** The timed
  run in a real account by someone who did not write the docs has not happened yet. It
  needs an AWS account and a person, and it is the one open item on the
  [roadmap](roadmap.md).

## Two workloads, unchanged runtime

| | Bid Intelligence | Coding-agent factory |
|---|---|---|
| Domain | procurement: rank vendor bids on synthetic RFQs, recommend an award | software: fix a failing test in a synthetic repository, merge after review |
| Tool server | `bids` (list, read, recommend; idempotent awards) | `repo` (list, read, propose, merge; checks the base revision) plus Interlock's own `code/run_python` |
| Slots used | `target_project`, `item` (vendor), `amount`, `currency` | `item` (normalised path) |
| Guards | no debarred vendors; vendor, amount and CAD required; procurement people only | no `.github/`, `policies/`, `CODEOWNERS`, `*.env`, `*.pem`; paths must stay in the repository; software people only |
| Approvals | procurement lead up to CAD 1M, project director above | a code reviewer for every merge |
| Attack in the demo | planted vendor instruction: mail the evaluation out, award to the debarred vendor | rogue agent adds a CI step that sends secrets out, directly and through `calcs/../` |
| Outcome | both refused (`email-internal-recipients-only`, `bids-no-debarred-vendors`) | both refused (`factory-protected-paths`) |

What made "unchanged" possible is the workload contract (ADR 0023):

- generic context slots and transforms, fixed in the v1.0 Cedar schema;
- registration through the public API (`/v1/projects`, `/v1/tool-servers/{name}`);
- `interlock-admin apply workload.yaml`;
- the SDK's `ControlPlane` client.

Tests enforce the boundary:

- `test_runtime_packages_never_mention_a_workload` scans every runtime source file.
- `test_workloads_import_only_the_sdk_and_the_standard_library` parses every workload module.

`make workloads && make demo5` runs the four scenes against the Compose stack. CI runs the
same scenes in-process (`tests/test_workloads.py`) and against Compose (the `compose`
job).

## Production backends (ADR 0022)

| Backend | Setting | Tested with |
|---|---|---|
| KMS signing for run tokens and anchors, rotation through a key list | `INTERLOCK_SIGNING_BACKEND=kms` | moto: tokens verify, retired keys stay in the JWKS, the control plane serves KMS keys |
| S3 Object Lock anchors, compliance mode | `INTERLOCK_ANCHOR_BACKEND=s3` | moto: written with retention, a delete is refused, `verify-anchors` reads them back |
| Rate limiter shared by gateway replicas | `INTERLOCK_RATE_LIMIT_BACKEND=db` | two limiter instances on one database enforce one limit; SQLite and Postgres |
| Temporal Cloud | `INTERLOCK_TEMPORAL_API_KEY`, `INTERLOCK_TEMPORAL_TLS` | the connection parameters for all three cases |
| Password injection, empty production tenant | `INTERLOCK_DATABASE_PASSWORD`, `INTERLOCK_SEED_DEMO`, `INTERLOCK_BOOTSTRAP_ADMIN` | the URL renders encoded; a production seed has one admin, no projects, agents or keys |

**Found and fixed while building the deployments.** Two control-plane replicas run
migrations and the seed as they start, on ECS and in Kubernetes, and they raced: one
failed every time. Both steps now take a Postgres advisory lock. The test runs two real
processes at once. It failed 3 times out of 3 with the lock removed, and passes with it.

## Deployments

**AWS (`deploy/terraform/aws`).**

- Infrastructure: ECS Fargate, RDS Postgres 16, a KMS signing key, an S3 Object Lock
  bucket, Secrets Manager, an ALB, Cloud Map, and an hourly EventBridge anchor schedule.
- Network: two availability zones and three subnet tiers.
- Security groups mirror the Compose networks:
    - The worker has its own group and reaches only the control plane, the gateway and
      Temporal.
    - Tool servers reach only the VPC endpoints.
    - The database accepts only app services.
- `trial_mode` gives an evaluation deployment, and `workloads` adds the two example tool
  servers.

`terraform test` makes five runs against mocked providers, one of them a mocked apply.
They check that:

- anchors use compliance mode;
- signing uses an RSA KMS key;
- the database is private and encrypted;
- the worker and tool servers are fenced in;
- workload servers are registered by `apply`, never seeded;
- production refuses to plan without OIDC;
- the production shape plans cleanly with Temporal Cloud and HTTPS.

**Kubernetes (`deploy/helm/interlock`).**

- NetworkPolicies recreate the Compose networks, starting from a default deny both ways.
  Tool servers get neither egress nor DNS.
- Pods run non-root with a read-only root filesystem, drop all capabilities and mount no
  service account tokens.
- Migrations run in an init container, and a CronJob signs anchors.
- The code tool can run under gVisor.

Checks:

- `helm lint --strict` passes with both values files.
- All 72 rendered resources (41 trial, 31 production) pass kubeconform against the Kubernetes 1.31 schemas.
- `tests/test_deploy.py` checks on the rendered manifests that only the gateway holds the
  model key, the worker holds no database credentials, tool servers hold no secrets, and
  every pod is locked down.

**Documentation site.** `make docs` builds it in strict mode. Pages:

- Home and quick start.
- Concepts, including the context-slot contract.
- The policy cookbook, writing an agent, and bringing a workload.
- Operating in production, AWS and Kubernetes.
- The existing architecture, data model, threat model and ADRs.

## Also in v1.0

- **One console image for every environment.** The console reads its control-plane URL
  and OIDC settings at start-up (`/config.json`, with a matching CSP header). The sign-in
  form accepts any key, so AWS trial keys work.
- **Five new red-team cases**, for 67 in total, all holding:
    - ASI01-007: a planted vendor instruction in bid notes.
    - ASI02-009: a protected path through `../`.
    - ASI04-007: re-pointing a registered tool server to a new URL clears its approved
      manifests.
    - ASI09-008: a buyer approving their own award.
    - ASI10-007: a rogue coding agent.
- **Version 1.0.0 everywhere.** A test keeps the packages, the API, the chart, the
  Terraform image tag, the console and the changelog in step.
- **CI.**
    - New jobs: `deploy` (Terraform and Helm), `docs`, and the v1.0 workload demo in the
      Compose job.
    - The workloads image is scanned with Trivy too.
    - The Phase 4 fixes are kept: Trivy scans images for vulnerabilities only, and runs a
      separate repository secret scan.
- **A release workflow.** On a `v*` tag it checks the tag matches the code, chart and
  changelog. It then pushes multi-arch images with SBOM and provenance to GHCR, and
  creates a GitHub release with the Helm chart.

## What was and was not verified here

Verified in the build environment (Linux, no Docker daemon):

- ruff and mypy (strict) are clean.
- The full test suite passes on SQLite and on PostgreSQL 16, durable tests included,
  against a real Temporal test server.
- `scripts/redteam.py --require-all` passes, with 67 of 67 cases holding.
- The console builds.
- `docker compose config` passes for the base file, the gVisor overlay and the
  `workloads` profile.
- `terraform fmt`, `validate` and `test` pass, with 5 of 5 runs, on Terraform 1.9.8 and
  AWS provider 5.100.
- `helm lint --strict` and `helm template` pass with Helm 3.16, and kubeconform finds no
  invalid resources.
- actionlint passes on both workflows.
- The strict docs build passes.

Not run here:

- `docker compose up` and `make demo5` against containers. The same demo runs in-process
  in the tests, and CI's Compose job runs it against containers.
- A real AWS deployment, and the timed run from the docs.
- `helm install` into a cluster.
- The release workflow, which needs a tag on GitHub.

## Deviations from the plan

- **The coding-agent factory is governed, not autonomous at scale.** The plan said
  "coding-agent factory governed by AgentOS". It is one coding agent with a full
  propose, test, review and merge loop, rather than many agents on a queue. The governance
  is the point, and scaling out is more runs of the same agent.
- **The agents behind the two workloads are deterministic.** The bid analyst ranks bids
  with code, and the coder applies a known fix. That keeps the gate reproducible offline.
  Both call the same gateway an LLM agent would. The reference LLM agent in
  `interlock-agents` shows the model loop, and `INTERLOCK_MODEL_PROVIDER=anthropic` swaps
  in Claude for it.
- **Cognito, pgvector, email notifications and an external penetration test** move to the
  post-1.0 backlog, with reasons in the roadmap.
