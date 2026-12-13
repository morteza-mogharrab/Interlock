# Operating in production

The Compose stack is for laptops. A production deployment has the following:

- The same services: control plane, gateway, worker, tool servers and console.
- A managed Postgres, and Temporal Cloud or a Temporal cluster.
- The production backends below.

Two supported ways to get there:

- **[AWS with Terraform](aws.md)**: ECS Fargate, RDS, KMS, S3 Object Lock, Secrets
  Manager. From a clean account to a working URL in under an hour.
- **[Kubernetes with Helm](kubernetes.md)**: any conformant cluster with a CNI that
  enforces NetworkPolicies.

## Production checklist

- [ ] `INTERLOCK_ENVIRONMENT=production`. Development sign-in keys are refused.
- [ ] People sign in with your identity provider (`INTERLOCK_OIDC_*`).
      `INTERLOCK_BOOTSTRAP_ADMIN` names the first admin, who adds everyone else.
- [ ] `INTERLOCK_SEED_DEMO=false`. The seed creates the tenant, the admin, the built-in
      tools and the baseline policies, and no synthetic people, projects or agents.
- [ ] `INTERLOCK_TOOL_MANIFEST_TOFU=false`. Every tool manifest is approved by a person
      before agents can see it.
- [ ] Run tokens signed in KMS (`INTERLOCK_SIGNING_BACKEND=kms`).
- [ ] Audit anchors in S3 Object Lock (`INTERLOCK_ANCHOR_BACKEND=s3`), signed hourly.
- [ ] A shared rate limiter (`INTERLOCK_RATE_LIMIT_BACKEND=db`) when you run more than one
      gateway.
- [ ] `INTERLOCK_TEMPORAL_PAYLOAD_KEY` set (64 hex characters), so workflow history is
      encrypted.
- [ ] The worker holds only its service key and the payload key, and can reach only the
      control plane, the gateway and Temporal.
- [ ] Tool servers reach nothing but what their own system needs.
- [ ] The code tool runs under gVisor or Kata where the platform offers it.
- [ ] Your company's domain replaces `aurora-energy.example` in the email policy and in
      `INTERLOCK_COMPANY_DOMAIN`.
- [ ] Notifications go to a chat webhook (`INTERLOCK_NOTIFY_MODE=webhook`).
- [ ] Traces go to your OpenTelemetry collector (`OTEL_EXPORTER_OTLP_ENDPOINT`).

## Production backends (ADR 0022)

### Run tokens signed in AWS KMS

```
INTERLOCK_SIGNING_BACKEND=kms
INTERLOCK_KMS_KEY_IDS=arn:aws:kms:...:key/NEW,arn:aws:kms:...:key/OLD
INTERLOCK_AWS_REGION=ca-central-1
```

- The key is RSA_2048 with usage SIGN_VERIFY. The private key never leaves KMS.
- The control plane needs `kms:Sign` and `kms:GetPublicKey` on it, nothing else.
- The JWKS publishes every listed key under a `kid` derived from its ARN.

**Rotation:**

1. Create a new key and put it **first** in the list. New tokens are signed with it.
2. Keep the old key listed for at least the token lifetime (15 minutes), so tokens it
   signed still verify.
3. Then remove the old key.

Anchors signed by a retired key stay verifiable as long as you keep its public key. The
anchor records the `kid`.

### Audit anchors in S3 Object Lock

```
INTERLOCK_ANCHOR_BACKEND=s3
INTERLOCK_ANCHOR_S3_BUCKET=interlock-anchors-...
INTERLOCK_ANCHOR_RETENTION_DAYS=2557       # 7 years
```

`interlock-admin anchor` signs the chain head and writes it as
`anchors/anchor-<seq>.jwt`, with these settings:

- Object Lock in **compliance** mode, retained until the retention date.
- A SHA-256 checksum.

Until that date nobody can delete or overwrite an anchor, AWS account root included.
`interlock-admin verify-anchors` reads them back and checks each one against the ledger.
The bucket must have Object Lock enabled at creation; the Terraform module does this.

### A rate limiter shared by gateway replicas

`INTERLOCK_RATE_LIMIT_BACKEND=db` keeps sliding-window counters in Postgres (table
`rate_limit_window`, migration 0005), so three gateways enforce one limit rather than
three. Each check is one atomic upsert.

### Temporal Cloud

```
INTERLOCK_TEMPORAL_ADDRESS=<namespace>.<account>.tmprl.cloud:7233
INTERLOCK_TEMPORAL_NAMESPACE=<namespace>.<account>
INTERLOCK_TEMPORAL_API_KEY=...             # implies TLS
```

For a self-hosted cluster with TLS, set `INTERLOCK_TEMPORAL_TLS=true`. Payloads are
encrypted with the payload key before they leave the process, so Temporal operators see
ciphertext.

### The database password

`INTERLOCK_DATABASE_URL` carries no password. `INTERLOCK_DATABASE_PASSWORD` is injected
from your secrets manager, for example the RDS-managed secret, and is URL-encoded into the
connection.

## Starting up

Each control-plane replica runs `alembic upgrade head && python -m
interlock_control_plane.seed` before it starts. Replicas starting together take turns
under a Postgres advisory lock, and both steps are idempotent, so a rolling deploy simply
works.

## Backups and recovery

- **Postgres** holds everything that matters: the registry, policies, approvals,
  idempotency records and the audit ledger. Use point-in-time recovery; the Terraform
  module keeps 14 days of backups.
- **After a restore**, run `interlock-admin verify-anchors`. Anchors written after the
  restore point show the ledger was rolled back, which is the point of keeping them
  outside the database.
- **Temporal** holds running workflows. If you lose it, running durable runs are lost but
  nothing is repeated, because idempotency keys live in Postgres. Start those runs again.

## Upgrades

1. Read `CHANGELOG.md` for the release, and the ADRs it names.
2. Push the new images, then roll the control plane first, then the gateway and the
   worker. Migrations are backwards compatible within a major version: a gateway one minor
   version behind keeps working against a migrated database.
3. New agent versions are added by the seed, never edited, so runs in progress keep theirs.

## Monitoring

| Signal | Where |
|---|---|
| Liveness | control plane `/healthz`, gateway `/readyz` |
| Decisions | spans `execute_tool ...` and `chat <model>`, with `interlock.policy.decision`, `interlock.policy.ids` and `interlock.audit.id` |
| Refusal spikes | audit events `run/auto-stop` and `agent/anomaly` (also sent as notifications) |
| Spend | `interlock.cost_usd` on model spans; run budgets in the console |
| Integrity | the hourly anchor job; alert if `verify-anchors` fails |
