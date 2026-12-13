# Changelog

All notable changes. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [semantic versioning](https://semver.org/) from 1.0.0. The HTTP API
under `/v1`, the Cedar schema's context slots, the workload manifest format and the SDK's
public names are the stable surface; anything else may change in a minor release.

## [1.0.0] - 2026-12-12

The first stable release. Two workloads that the runtime was not written for, Bid
Intelligence and a coding-agent factory, run on it unchanged. The release also ships a
documented path to a production deployment on AWS or Kubernetes. Phase 5 of the
[roadmap](docs/roadmap.md); details in the [Phase 5 report](docs/phase-5-report.md).

### Added
- **Workload contract** (ADR 0023). Teams bring a tool server, policies, people and an
  agent, and apply them with `interlock-admin apply workload.yaml`. The command uses only
  the public API, so it needs no database access and no runtime change.
  - New routes: `POST/GET /v1/projects` and `PUT /v1/tool-servers/{name}`.
  - New generic Cedar context slots: `amount`, `currency`, `item`, `category` and `labels`.
  - New argument transforms: `upper`, `lower`, `int`, `path` and `set`.
- **Two example workloads** in `workloads/`, using only the SDK (`make workloads && make demo5`):
  - Bid Intelligence ranks vendor bids on synthetic RFQs. An award needs the procurement
    lead, or the project director above 1M. A planted vendor instruction is refused.
  - The coding-agent factory runs the repository's tests in Interlock's code sandbox,
    fixes a bug and merges after code review. It cannot touch the CI workflow, even
    through `../` paths.
- **SDK `ControlPlane` client**: start runs, wait for decisions and finish runs, with no
  HTTP code in the agent.
- **Production backends** (ADR 0022):
  - KMS RS256 signing for run tokens and anchors. Retired keys stay in the JWKS until
    their tokens expire.
  - S3 Object Lock audit anchors in compliance mode.
  - A Postgres-backed rate limiter shared by gateway replicas (migration 0005).
  - Temporal Cloud connections over an API key and TLS.
  - `INTERLOCK_DATABASE_PASSWORD` injection.
  - `INTERLOCK_BOOTSTRAP_ADMIN` and `INTERLOCK_SEED_DEMO=false` for an empty production
    tenant.
- **AWS Terraform module** (`deploy/terraform/aws`): ECS Fargate, RDS, KMS, S3 Object
  Lock, Secrets Manager, an ALB and three subnet tiers.
  - Security groups mirror the Compose networks: the worker reaches only the control
    plane, the gateway and Temporal, and tool servers reach only the VPC endpoints.
  - `trial_mode` gives an evaluation deployment; `workloads` adds the example tool servers.
  - `terraform test` plans and applies it against mocked providers.
- **Helm chart** (`deploy/helm/interlock`):
  - NetworkPolicies recreate the Compose networks, with default deny and DNS for
    everything but the tools.
  - Pods run non-root with a read-only root filesystem, drop all capabilities and mount
    no service account tokens.
  - Includes a migrate init container, an anchor CronJob, an optional gVisor runtime class
    for the code tool, and evaluation-only Postgres and Temporal.
- **`scripts/push-images.sh`** builds or retags the three images for ECR.
- **Documentation site** (`make docs`): quick start, concepts, policy cookbook, writing an
  agent, workloads, operating in production on AWS and Kubernetes, and security.
- **Runtime console configuration**: one console image for every environment, configured
  by `INTERLOCK_CP_URL`, `INTERLOCK_OIDC_AUTHORITY` and `INTERLOCK_OIDC_CLIENT_ID`.
- **Red-team cases**: five new ones, ASI01-007, ASI02-009, ASI04-007, ASI09-008 and
  ASI10-007, for 67 in total.
- **Release workflow**: a `v*` tag builds multi-arch images to GHCR and creates a GitHub
  release.

### Changed
- Every package is at 1.0.0 and the API reports it.
- The Dockerfile has a `workloads` target. The default `runtime` image never contains
  workload code, and it runs as numeric UID 10001 so Kubernetes `runAsNonRoot` can verify it.
- CI adds jobs for Terraform (fmt, validate, test), Helm (lint, template, kubeconform),
  the docs build and the workloads demo in Compose.

### Documentation
- Dates in the ADRs, the roadmap and this changelog are the real ones. They used to follow
  the original plan's schedule, which ran into 2027.
- The roadmap lists every known gap against the original plan: what is simulated or
  untested, what is narrower, what is not built, and what was changed on purpose.
- The README is written for visitors: what Interlock is for, an architecture diagram, the
  life of one tool call, console screenshots and badges. The same diagrams open the
  architecture page, and the docs site renders Mermaid.
- Community files for a public repository: a code of conduct, issue forms, a pull request
  template, a fuller contributing guide and Dependabot updates.

### Fixed
- The gateway never decides a call with a tool catalogue or policy set older than the
  caller's run token. Both are cached for a few seconds, so a run started right after
  `interlock-admin apply` could reach a gateway that did not know the new tool server
  yet (HTTP 404), or did not have the new policies in force. Tests now also run the
  workloads with the production cache intervals.
- A durable agent discovers its tools from every tool server at once, and discovery is
  no longer held to the timeout of a single tool call. Before, it opened one MCP session
  after another, so on a slow machine a multi-agent assessment's specialists could time
  out before their first step. `make test-slow` (every commit delayed up to 60 ms) now
  passes and catches this class of runner-only failure locally.
- The checks that a notification carries no amount look only at what a person reads,
  with generated ids taken out (`notify.readable_text`). They used to search the whole
  stored note, whose random uuids and microsecond timestamp contain "420" in about one
  run in 45, so the Phase 4 demo test failed by chance on CI.
- The control plane commits a request's writes before it sends the reply. FastAPI runs
  the code after a dependency's `yield` after the response by default, so a client that
  acted on a 201 at once could miss the write: `interlock-admin apply` created an agent,
  then got a 404 adding its version on a slow CI runner. A failed commit also returned a
  success. The session dependency now uses `scope="function"`, and two tests guard it.
- The images hold no pip, and they take Debian security fixes at build time. pip's
  vendored urllib3, msgpack and setuptools (listed in its SBOM) and the base image's
  older libc, OpenSSL and zstd failed the CI image scan. Nothing imported them, but the
  scan was right to flag them. They are removed at the source, not ignored.
- Control-plane replicas that start together migrate and seed one at a time, under a
  Postgres advisory lock. Before this fix, two ECS tasks or pods could race and one would
  fail to start.

## [0.9.0] - 2026-12-12, untagged (Phase 4)

Phase 4: hardening and evaluation.

- 62-case red-team suite across OWASP ASI01 to ASI10, in CI.
- Graded evals of the status assessment.
- Sandboxed `code/run_python` with a gVisor overlay.
- Gateway size limits and injection flags.
- Anomaly stops.
- Notifications through an outbox or a webhook.
- Fixes after release:
  - The Trivy image scan reports vulnerabilities only, and a separate repository secret
    scan was added.
  - Cached callers are evicted after an anomaly stop.
  - Sandbox limits are best effort on macOS.

## [0.5.0] - 2026-12-12, untagged (Phase 3)

Phase 3: memory, context and multi-agent.

- Governed memory with quarantine and review.
- A coordinator with specialist child runs.
- Delegation-of-authority thresholds in Cedar.
- A policy simulator.
- The Project Aurora status assessment end to end.

## [0.3.0] - 2026-12-12, untagged (Phase 2)

Phase 2: durable tasks and approval.

- Temporal workers with exactly-once tool effects.
- An argument-bound approval inbox.
- Budget reservations and rate limits.
- A kill switch under 5 seconds.
- The React console.

## [0.1.0] - 2026-12-12, untagged (Phase 1)

Phase 1: the governed kernel.

- RS256 run tokens and JWKS.
- A tool registry with manifest pinning.
- Versioned Cedar policies.
- The model gateway.
- The read-only SQL tool.
- Human sign-in.
- Signed audit anchors.
