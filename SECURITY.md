# Security

Interlock is pre-release software. Phase 0 is a development stack: run tokens use a shared
HS256 secret, the control plane API is unauthenticated, and published ports bind to
localhost. Do not expose it to a network or use it with real data.

Known gaps and planned controls are listed in [docs/threat-model.md](docs/threat-model.md).
Report vulnerabilities privately to the maintainer rather than in a public issue.
