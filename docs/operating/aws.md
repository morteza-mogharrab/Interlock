# Deploy to AWS in under an hour

This guide goes from an AWS account to a working Interlock URL, with both v1.0 workloads
running on it. Most of the hour is waiting for images to build and the database to come
up. The module is in `deploy/terraform/aws`, and its README there lists every input.

| Step | Time |
|---|---|
| 0. Tools and credentials | 5 min |
| 1. Configure | 2 min |
| 2. Create the image repositories | 2 min |
| 3. Build and push the images | 10 to 25 min |
| 4. Create everything else | 15 to 20 min |
| 5. Sign in and run the workloads | 10 min |

The first pass below is a **trial** deployment, with these settings:

- Synthetic data and generated sign-in keys.
- The offline mock model and self-hosted Temporal.
- HTTP on the load balancer's own DNS name.

[Going to production](#going-to-production) then swaps in your identity provider, HTTPS,
Claude and Temporal Cloud.

!!! warning "Cost"
    A trial costs roughly USD 10 a day at list prices in ca-central-1. Most of it is the
    NAT gateway, the database, VPC endpoints and about 4 vCPU of Fargate. That figure is
    an estimate; check the AWS pricing calculator for your region. `terraform destroy`
    removes everything (step 7).

## 0. Tools and credentials

- An AWS account and credentials allowed to create the following: VPC, ECS, RDS, KMS,
  S3, IAM roles, Secrets Manager, Elastic Load Balancing, ECR, Cloud Map, CloudWatch Logs
  and EventBridge Scheduler. An administrator role in a sandbox account is simplest.
- [AWS CLI v2](https://docs.aws.amazon.com/cli/), signed in: `aws sts get-caller-identity`
  shows your account.
- [Terraform](https://developer.hashicorp.com/terraform/install) 1.9 or later.
- Docker with `buildx`, which Docker Desktop includes.
- [uv](https://docs.astral.sh/uv/), and a clone of this repository with `uv sync` done.

## 1. Configure

```bash
cd deploy/terraform/aws
cp examples/trial.tfvars terraform.tfvars
```

Edit `terraform.tfvars`:

- Set `region`.
- Set `allowed_cidrs` to your own address (`curl -s https://checkip.amazonaws.com` prints
  it), followed by `/32`.

## 2. Create the image repositories

```bash
terraform init
terraform apply -target=aws_ecr_repository.images
```

Terraform warns that `-target` is for exceptional use. This is one: the images must exist
before the services that run them.

## 3. Build and push the images

```bash
../../../scripts/push-images.sh
```

This builds three images for `linux/amd64`, the platform Fargate runs, and pushes them as
`1.0.0`:

- `interlock`: the runtime.
- `interlock-workloads`: the two example workloads' tool servers.
- `interlock-console`.

Expect about 10 minutes on an x86 machine. On Apple Silicon, buildx emulates amd64, so
allow 20 to 25. If your fork has published a release, `--from ghcr.io/<owner>` retags the
released multi-arch images instead of building them, which takes about 2 minutes.

## 4. Create everything else

```bash
terraform apply
```

Review the plan and type `yes`. The database takes most of the 15 to 20 minutes.

- Each control-plane task then runs migrations and the seed in an init container.
- The services register with the load balancer.

Wait until the control plane answers:

```bash
URL=$(terraform output -raw url)
until curl -sf "$URL/healthz"; do sleep 10; done; echo
curl -s "$URL/readyz"          # the gateway: {"status":"ready", ...}
```

## 5. Sign in and run the workloads

The trial keys sign in as the synthetic people. Keep them out of shell history and chat:

```bash
terraform output -json trial_keys > /tmp/trial-keys.json && chmod 600 /tmp/trial-keys.json
ADMIN=$(python3 -c 'import json;print(json.load(open("/tmp/trial-keys.json"))["admin@aurora-energy.example"])')
```

Open `$URL` in a browser, choose **Sign in with a key** and paste the admin key. The
console shows the seeded agents and policies.

Register the two workloads. Their tool servers are already running in the isolated
subnets, and the module's `workload_tool_urls` output gives their private addresses:

```bash
cd ../../..
eval "$(terraform -chdir=deploy/terraform/aws output -json workload_tool_urls \
  | python3 -c 'import json,sys;[print(f"export {k}={v}") for k,v in json.load(sys.stdin).items()]')"
INTERLOCK_ADMIN_TOKEN=$ADMIN uv run interlock-admin apply workloads/bid-intelligence/workload.yaml --control-plane "$URL"
INTERLOCK_ADMIN_TOKEN=$ADMIN uv run interlock-admin apply workloads/coding-factory/workload.yaml --control-plane "$URL"
```

Run the v1.0 demo against the deployment. Agents outside the VPC reach the gateway
through the load balancer, at `/mcp` and `/model`:

```bash
uv run python scripts/demo_phase5.py --control-plane "$URL" --gateway "$URL" --keys /tmp/trial-keys.json
```

It ends with `PASS`: two workloads the runtime was not written for, running on AWS
unchanged. Each run, refusal and approval is in the console, under Runs and Audit.

## 6. Look around

- **Logs** are in CloudWatch, under the log group `/interlock`, one stream per task.
- **Anchors**: an hourly EventBridge schedule writes one to the S3 bucket named by
  `terraform output anchor_bucket`. Try deleting one: Object Lock refuses, even for the
  account root.
- **Signing key**: run tokens are signed by the KMS key named by
  `terraform output signing_key_arn`. Its private half cannot be exported.

## 7. Clean up

```bash
cd deploy/terraform/aws && terraform destroy
```

The trial example sets `deletion_protection = false`, so this removes the database and
the image repositories as well. Two things are left behind:

- The **anchor bucket**, because Object Lock keeps its objects until their retention
  date, as designed. Remove the bucket after that, or set `anchor_retention_days = 1`
  for trials.
- The **Secrets Manager** secrets, which stay recoverable for 7 days.

## Going to production

Start from `examples/production.tfvars`. You need four things.

**1. An identity provider.** Register two applications. With Microsoft Entra ID:

- **API** (`interlock-control-plane`): expose an application ID URI such as
  `api://interlock-control-plane`. That URI is `oidc_audience`.
- **Console**: a single-page application with redirect URI `https://<your host>/`, and
  API permission to the API above. Its client id is `oidc_console_client_id`.
- `oidc_issuer` is `https://login.microsoftonline.com/<tenant>/v2.0`, and `oidc_jwks_url`
  is the `jwks_uri` from `<issuer>/.well-known/openid-configuration`.
- Tokens must carry an `email` or `preferred_username` claim. Okta and Keycloak work the
  same way.

**2. A certificate and a hostname.** Request an ACM certificate for your hostname in the
same region, set `certificate_arn` and `public_hostname`, and point a DNS alias at the
load balancer. Plain HTTP then only redirects.

**3. Claude and Temporal Cloud.** Pass the keys through the environment, never through
the tfvars file:

```bash
export TF_VAR_anthropic_api_key=sk-ant-...      # only the gateway task receives it
export TF_VAR_temporal_api_key=...              # Temporal Cloud namespace API key
```

**4. The first admin.** Set `admin_email` to your own address in the identity provider.
The seed creates that one person, as admin. Everyone else, and every workload, is added
through the API or `interlock-admin apply`, with an admin's OIDC access token as
`INTERLOCK_ADMIN_TOKEN`.

With `trial_mode = false`, the deployment changes in four ways:

- Development keys are refused.
- No synthetic data is loaded.
- Tool manifests must be approved before agents see them. Pass `--approve-manifests` to
  `apply` once you have reviewed a server.
- Terraform refuses to plan without `oidc_issuer`.

Add an S3 backend for the Terraform state before the first apply. The state holds the
generated secrets.

## What it builds

- **Network**: two availability zones and three subnet tiers.
    - The load balancer and NAT sit in public subnets.
    - The control plane, gateway, worker, console and Temporal sit in app subnets with NAT
      egress.
    - The tool servers and the database sit in isolated subnets with no route out. They
      reach ECR, logs and Secrets Manager through VPC endpoints.
- **Security groups**: these mirror the Compose networks.
    - The worker reaches only the control plane, the gateway and Temporal.
    - Tool servers, the code sandbox included, accept only app services and reach only
      the VPC endpoints.
    - The database accepts only app services.
- **Secrets**: only the gateway task receives the model key. The worker receives its
  service key and the payload key.

The module's README (`deploy/terraform/aws/README.md`) has the full table.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Tasks stop with `CannotPullContainerError` | the images were not pushed with tag `1.0.0`, or were pushed to another region; run step 3 again |
| `503` from the load balancer for the first minutes | services are still starting; the control plane waits for its migrate container |
| The control plane task stops after `migrate` | read the `migrate` stream in `/interlock`; usually the database is still being created |
| `401 invalid access token` with OIDC | `oidc_audience` does not match the token's `aud`, or the token has no email claim |
| The console loads but cannot call the API | `public_hostname` differs from the address in the browser (CORS and CSP use it) |
| `interlock-admin apply` fails on a tool server | the URL must be the private one from `workload_tool_urls`, not the load balancer |
