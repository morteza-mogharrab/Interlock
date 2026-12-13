# 0009. Isolation: network segmentation now, gVisor in Phase 4

- Status: accepted
- Date: 2026-12-12 (Phase 0)

## Context
Model-written code and compromised agents should not reach tools, data or the internet
directly (OWASP ASI05, ASI10). Shared-kernel containers are weak isolation for untrusted
code; gVisor and Firecracker are stronger.

## Decision
- Phase 0: Compose networks `tools` and `data` are `internal`; only the gateway joins
  `tools`. Services run read-only, with all capabilities dropped and
  `no-new-privileges`, as a non-root user. Published ports bind to 127.0.0.1.
- Phase 1: agent workers join a network whose only reachable host is the gateway.
- Phase 4: workers and the code-interpreter tool run under gVisor (`runsc`);
  Firecracker-class microVMs are an option for hostile code.

## Consequences
Phase 0 has no agent workers yet; the demo agent runs on the host. The isolation claims
in public material must say which phase delivers them.
