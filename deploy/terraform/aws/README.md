# Interlock on AWS (Terraform)

One module, one `terraform apply`: ECS Fargate services, RDS Postgres, a KMS key that signs
run tokens, an S3 Object Lock bucket for audit anchors, Secrets Manager, and an ALB. The
step-by-step guide, which takes under an hour from a clean AWS account, is
[docs/operating/aws.md](../../../docs/operating/aws.md). The short version:

```bash
cd deploy/terraform/aws
cp examples/trial.tfvars terraform.tfvars        # set region; production.tfvars for real use
terraform init
terraform apply -target=aws_ecr_repository.images  # 1 min: the image repositories
../../../scripts/push-images.sh                    # 10 to 15 min: build and push 3 images
terraform apply                                    # 15 to 20 min: everything else
terraform output url
terraform output -json trial_keys                  # trial_mode only
```

## What it creates

| Tier | Subnets | Runs | Reaches |
|---|---|---|---|
| public | 2 AZs | ALB, NAT gateway | the internet |
| app | 2 AZs, NAT | control plane (2), gateway (`gateway_count`), console, Temporal (when self-hosted) | database, tools, KMS, S3, model provider, OIDC keys |
| app, `agents` group | same | worker (2) | control plane, gateway and Temporal only: no database, no tools |
| isolated | 2 AZs, no route out | tool servers (5, plus 2 with `workloads = true`), database | VPC endpoints only (ECR, logs, Secrets Manager, S3) |

Security groups mirror the Compose networks (ADR 0001, ADR 0009). The worker holds two
secrets, its control-plane service key and the workflow payload key. Only the gateway task
receives the model provider key. Tool servers cannot reach the database or each other.

Production backends are switched on through the environment (ADR 0022):

| Setting | Value here | Effect |
|---|---|---|
| `INTERLOCK_SIGNING_BACKEND` | `kms` | run tokens and anchors signed by an RSA key that never leaves KMS |
| `INTERLOCK_ANCHOR_BACKEND` | `s3` | hourly signed anchors under S3 Object Lock, compliance mode (7 years by default) |
| `INTERLOCK_RATE_LIMIT_BACKEND` | `db` | gateway replicas share one rate limit |
| `INTERLOCK_TOOL_MANIFEST_TOFU` | `false` (`true` in trial) | tool manifests must be approved before use |
| `INTERLOCK_SEED_DEMO` | `false` (`true` in trial) | production starts empty apart from `admin_email` |

## Inputs

The ones you are likely to set. All of them, with descriptions, are in
[variables.tf](variables.tf).

| Variable | Default | |
|---|---|---|
| `region` | (required) | |
| `trial_mode` | `false` | generated sign-in keys and the synthetic demo; evaluation only |
| `workloads` | `false` | also run the Bid Intelligence and coding-factory tool servers |
| `oidc_issuer`, `oidc_jwks_url`, `oidc_audience`, `oidc_console_client_id` | | required unless `trial_mode` |
| `admin_email` | `""` | the first admin, who signs in with OIDC and adds everyone else |
| `certificate_arn`, `public_hostname` | `""` | HTTPS on your hostname (HTTP on the ALB name otherwise) |
| `allowed_cidrs` | `["0.0.0.0/0"]` | who may reach the load balancer |
| `model_provider`, `anthropic_api_key` | `mock`, `""` | `anthropic` to use Claude; pass the key as `TF_VAR_anthropic_api_key` |
| `temporal_address`, `temporal_namespace`, `temporal_api_key` | self-hosted | Temporal Cloud |
| `db_instance_class`, `db_multi_az` | `db.t4g.medium`, `false` | |
| `deletion_protection` | `true` | set `false` for a trial you will destroy |

## Outputs

`url`, `ecr_repositories`, `anchor_bucket`, `signing_key_arn`, `workload_tool_urls`
(pass to `interlock-admin apply` as `BIDS_URL` and `REPO_URL`), and `trial_keys`
(sensitive).

## Tests

`terraform test` plans the module, and applies it once, against mocked AWS and random
providers, so no account or credentials are needed. It checks:

- Anchors use Object Lock in compliance mode.
- Signing uses an RSA KMS key.
- The database is private and encrypted.
- The worker and tool servers are fenced in.
- Workload tool servers are registered by `interlock-admin apply`, not seeded.
- Production refuses to plan without OIDC.

CI runs it together with `terraform fmt -check` and `terraform validate`.

```bash
terraform init -backend=false && terraform test
```

## State

The module declares no backend, so state is local. For anything you keep, add an S3 backend
with locking before the first apply:

```hcl
terraform {
  backend "s3" {
    bucket       = "my-terraform-state"
    key          = "interlock/terraform.tfstate"
    region       = "ca-central-1"
    use_lockfile = true # Terraform 1.10 or later
  }
}
```

State contains the generated secrets (worker key, payload key, trial keys), so the state
bucket needs the same protection as Secrets Manager.
