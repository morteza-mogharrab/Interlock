# Security

## Supported versions

| Version | Supported |
|---|---|
| 1.0.x | yes |
| < 1.0 | no (pre-release phases) |

## Reporting a vulnerability

Report vulnerabilities privately through GitHub's "Report a vulnerability" (security
advisories) on this repository, not in a public issue. Include the version, the
deployment (Compose, AWS module or Helm chart), and steps to reproduce. You will get an
acknowledgement within a week.

## Deploying safely

- The Compose stack is a development stack. It accepts development sign-in keys, keeps
  signing keys in Postgres and binds published ports to localhost. Do not expose it to a
  network or use it with real data.
- A production deployment follows the checklist in
  [docs/operating/production.md](docs/operating/production.md):
    - `INTERLOCK_ENVIRONMENT=production` and OIDC sign-in.
    - KMS signing and S3 Object Lock anchors.
    - No demo data, and tool manifests approved by a person.
    - A CNI that enforces NetworkPolicies, on Kubernetes.
- `trial_mode` in the Terraform module and the chart's `ci/trial-values.yaml` are for
  synthetic data only.

## Design and known gaps

The threat model, the controls for each OWASP ASI risk and the accepted gaps are in
[docs/threat-model.md](docs/threat-model.md). The red-team catalogue
(`evals/redteam/cases.yaml`, 67 cases) runs in CI on every change. Interlock has not had
an external penetration test yet; that is on the roadmap.
