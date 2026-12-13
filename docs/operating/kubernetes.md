# Deploy to Kubernetes with Helm

The chart in `deploy/helm/interlock` runs the same services as the Compose stack. It
recreates the Compose networks as NetworkPolicies, so you need a CNI that enforces them:
Calico, Cilium, the AWS VPC CNI with network policies on, or GKE Dataplane V2. It needs
Kubernetes 1.27 or later.

## Evaluate it in a local cluster

`ci/trial-values.yaml` makes a self-contained install with these pieces:

- In-cluster Postgres and the Temporal dev server.
- Generated sign-in keys and the synthetic demo.
- The example workloads' tool servers.

It needs the images in a registry your cluster can pull from. After a release they are
at `ghcr.io/<owner>/interlock*:1.0.0`. For a local kind cluster, load them instead:

```bash
docker build -t ghcr.io/OWNER/interlock:1.0.0 --target runtime .
docker build -t ghcr.io/OWNER/interlock-workloads:1.0.0 --target workloads .
docker build -t ghcr.io/OWNER/interlock-console:1.0.0 console
kind create cluster --name interlock      # add a CNI such as Calico to enforce policies
kind load docker-image --name interlock ghcr.io/OWNER/interlock:1.0.0 \
  ghcr.io/OWNER/interlock-workloads:1.0.0 ghcr.io/OWNER/interlock-console:1.0.0

helm install interlock deploy/helm/interlock -n interlock --create-namespace \
  -f deploy/helm/interlock/ci/trial-values.yaml
helm test interlock -n interlock
```

The install notes print the port-forwards and how to read the generated sign-in keys.

## Production values

`ci/production-values.yaml` is an EKS example. Every setting is described in
`values.yaml`. The parts to decide:

| Values | |
|---|---|
| `image.*` | your registry; `tag` defaults to the chart's appVersion |
| `publicUrl`, `ingress.*` | the hostname people use; the ingress routes `/v1`, `/.well-known`, `/docs` to the control plane, `/mcp`, `/model`, `/readyz` to the gateway, and the rest to the console |
| `auth.oidc.*`, `auth.bootstrapAdmin` | your identity provider, and the first admin |
| `database.url` | `postgresql+psycopg://USER@HOST:5432/DB`, with no password in it |
| `temporal.*` | your cluster or Temporal Cloud (`tls: true`, API key in the secret) |
| `signing.*`, `anchors.*` | `kms` and `s3` on AWS; see [production backends](production.md#production-backends-adr-0022) |
| `secrets.existingSecret` | a Secret you manage, with External Secrets, Sealed Secrets or similar |
| `serviceAccount.annotations` | IRSA or Pod Identity for KMS and S3 |
| `tools.code.runtimeClassName` | `gvisor` or `kata` for the code sandbox, where available |
| `networkPolicies.egressCidrs` | where the gateway may connect outside the cluster |

The Secret holds these keys:

- `database-password`
- `worker-api-key`
- `temporal-payload-key`, 64 hex characters, from `openssl rand -hex 32`
- `anthropic-api-key` (optional)
- `temporal-api-key` (optional)

Only the gateway mounts `anthropic-api-key`. The worker mounts only its key and the
payload key.

```bash
kubectl -n interlock create secret generic interlock-secrets \
  --from-literal=database-password="$DB_PASSWORD" \
  --from-literal=worker-api-key="$(openssl rand -hex 24)" \
  --from-literal=temporal-payload-key="$(openssl rand -hex 32)" \
  --from-literal=anthropic-api-key="$ANTHROPIC_API_KEY"
helm upgrade --install interlock deploy/helm/interlock -n interlock -f my-values.yaml
```

## What the chart enforces

The policies start from a default deny, both ways, for every pod in the release. Each
rule then opens one path:

| From | To | Why |
|---|---|---|
| anywhere | console 8080, control plane 8000, gateway 8080 | the edge (put an ingress in front) |
| control plane | Postgres, Temporal, 443 | registry, durable runs, OIDC keys, KMS, S3 |
| gateway | Postgres, control plane 8000, tool servers, 443 on `egressCidrs` | decisions, JWKS, tools, the model provider |
| worker | control plane 8000, gateway 8080, Temporal 7233 | nothing else: no database, no tools, no internet |
| tool servers | nothing | they accept only the gateway and send nothing, not even DNS |

Every pod has these protections:

- It runs as a non-root numeric user, with a read-only root filesystem.
- It drops all capabilities and allows no privilege escalation, under the
  `RuntimeDefault` seccomp profile.
- It mounts no service account token.

Writable paths are `emptyDir` volumes. Tool servers and the worker run under a service
account with no permissions at all.

The control plane migrates and seeds in an init container on every replica, and a
Postgres advisory lock makes replicas take turns. A CronJob signs an audit anchor every
hour.

## Register workloads

With `workloads.enabled: true`, the bids and repo tool servers run in the release.
Register them from any machine that can reach the control plane:

```bash
BIDS_URL=http://interlock-tool-bids:9201/mcp \
INTERLOCK_ADMIN_TOKEN=<admin token> \
uv run interlock-admin apply workloads/bid-intelligence/workload.yaml --control-plane https://interlock.example.com
```

For your own workloads, run the tool server in the same namespace with the labels
`app.kubernetes.io/instance: <release>` and `interlock/net-tool-server: "true"`. The
chart's policies then let the gateway reach it, and nothing else, and the server itself
can send nothing.

## Checks in CI

CI runs `helm lint --strict` and renders the chart with both values files. It validates
every rendered resource against the Kubernetes 1.31 schemas with kubeconform.
`tests/test_deploy.py` checks the isolation properties above on the rendered manifests.
