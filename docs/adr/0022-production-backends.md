# 0022. Production backends behind settings, and a deployment that keeps the isolation

- Status: accepted
- Date: 2026-12-12 (Phase 5)

## Context
The v1.0 gate needs a stranger to deploy Interlock to AWS from the docs in under an hour.
The laptop stack makes four choices that are wrong in production:

- Signing keys live in a database table, readable by anyone with a database backup.
- Audit anchors are files next to the database they protect.
- Each gateway keeps its own rate-limit counters, so N replicas allow N times the limit.
- Temporal is an in-memory dev server.

The deployment itself must not quietly weaken the network isolation that ADR 0001 and
ADR 0009 rely on, now enforced by Compose networks.

## Decision
Each production backend is chosen by a setting. The code paths are the same, and the
tests exercise both:

- **Signing** (`INTERLOCK_SIGNING_BACKEND=db|kms`). A `Signer` protocol has two
  implementations:
    - `DbSigner` is the existing table.
    - `KmsSigner` builds the JWT and calls `kms:Sign` with RSASSA_PKCS1_V1_5_SHA_256.
  `INTERLOCK_KMS_KEY_IDS` lists the active key first, then retired keys. The JWKS
  publishes all of them under `kid = "kms-" + sha256(arn)[:16]`, cached. Run tokens and
  anchors use the same signer.
- **Anchors** (`INTERLOCK_ANCHOR_BACKEND=dir|s3`). `S3Anchors` writes each anchor with
  Object Lock in compliance mode, a retain-until date and a SHA-256 checksum.
  `verify-anchors` reads from the same store.
- **Rate limits** (`INTERLOCK_RATE_LIMIT_BACKEND=memory|db`). `DbLimiter` keeps
  per-minute windows in `rate_limit_window` (migration 0005). It estimates the sliding
  window from the current and previous counts with one atomic upsert per check, and
  prunes old windows on about 1% of checks.
- **Temporal Cloud.** `INTERLOCK_TEMPORAL_API_KEY` implies TLS, and
  `INTERLOCK_TEMPORAL_TLS` covers a self-hosted cluster with TLS.
- **Database credentials.** `INTERLOCK_DATABASE_PASSWORD` is injected from a secrets
  manager into the URL, so the URL in task definitions carries no password.
- **Empty production tenant.** `INTERLOCK_SEED_DEMO=false` and `INTERLOCK_BOOTSTRAP_ADMIN`
  make the seed create one admin and no synthetic data.
- **Startup.** Migrations and the seed take a Postgres advisory lock
  (`interlock_core.db.lock_schema`), so replicas that start together take turns.

**Deployments.** Two are maintained: a Terraform module for AWS (ECS Fargate, RDS, KMS,
S3, Secrets Manager, ALB) and a Helm chart. Both reproduce the Compose networks:

| Compose network | AWS | Kubernetes |
|---|---|---|
| agents | `agents` security group: control plane, gateway, Temporal only | worker egress policy |
| tools, sandbox | isolated subnets with no route out; the `tools` group accepts only app services and reaches only VPC endpoints | default deny, plus ingress from the gateway only, with no egress or DNS |
| data | the database group accepts only the `app` group | Postgres ingress from `interlock/net-data` pods only |
| edge | the ALB in public subnets; NAT egress for app services | the edge policy for console, control plane and gateway |

Secrets follow the same split. Only the gateway receives the model key. The worker
receives its service key and the payload key, never the database URL. Tool servers
receive no secrets.

Both deployments are tested without a cloud account:

- `terraform test` plans, and once applies, against mocked providers. It asserts the
  properties above.
- `helm template` output is checked by kubeconform and by `tests/test_deploy.py`.

## Consequences
- The production path is a configuration change, not a fork. Every backend runs in CI:
  moto covers KMS and S3, Postgres covers the limiter and the lock, and the Temporal test
  server covers Temporal.
- Nobody has deployed this to a real AWS account or cluster from CI. The mocks prove the
  configuration evaluates, the properties hold and the manifests are valid. They do not
  prove AWS accepts every argument. The first real deployment is the remaining check, and
  the guide's troubleshooting table is written for it.
- KMS adds a network call to every run-token issue, a few milliseconds. Tokens last
  15 minutes and are issued per run or per durable step, so it is not on the tool-call
  path.
- The shared limiter adds one Postgres round trip per gateway call. At the limits in use
  (hundreds per minute per agent) that is well inside RDS capacity. A Redis limiter
  would be a third implementation of the same protocol.
- Object Lock in compliance mode cannot be undone, by design. Trials should use a short
  retention, and the guide says so.
