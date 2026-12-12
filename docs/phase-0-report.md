# Phase 0 report

Phase 0 (design and skeleton) is complete, and it went further than the plan: the gateway
spike became a working, tested gateway rather than a 50-line proxy.

## Gate status

| Gate item | Status | Evidence |
| --- | --- | --- |
| ADRs committed | Done | 11 ADRs in `docs/adr/` |
| Threat model committed | Done | `docs/threat-model.md`, mapped to OWASP ASI01 to ASI10 |
| Core data model and migration | Done | Migration 0001 applies, rolls back and matches the models (`alembic check`) on PostgreSQL 16 |
| Monorepo, CI, coding-agent instructions | Done | uv workspace, `.github/workflows/ci.yml`, `CLAUDE.md` |
| Gateway spike denies a tool call by Cedar policy | Done, exceeded | MCP 2026-07-28 traffic from the official SDK is relayed, filtered and refused by policy |
| `docker compose up` healthy in under 10 minutes on a fresh machine | **Not yet verified** | Compose file validates (`docker compose config`). The build and run were not executed where this was produced (no Docker daemon there). The same services were run as plain processes against PostgreSQL and the demo passed. CI's `compose` job runs the real check on first push. |

## Verified results

- 45 tests pass on SQLite and on PostgreSQL 16 (`make test`, `make test-pg`).
- Ruff and `mypy --strict` pass on all five packages.
- The Phase 0 demo, run against real processes (two tool servers, gateway, control plane,
  PostgreSQL), produced 12 audit events with a verified chain; the injected email was
  denied for both agents and nothing was sent.

## Pulled forward from Phase 1
Registry and run tokens, filtered `tools/list`, argument-derived policy context, approval
records, the kill switch, the hash-chained ledger with an append-only trigger, and
OpenTelemetry spans.

## Found during Phase 0
- MCP 2026-07-28 clients reject results without `resultType: "complete"`; refusals now
  include it (ADR 0003).
- MCP SDK 2.x renamed FastMCP to `MCPServer`; an `MCPServer` app can only start its session
  manager once, which shaped the end-to-end test fixtures.
- Cedar's `@id` annotation is not used as the policy id by `cedarpy`; the gateway maps
  `policyN` ids back to `@id` values itself and refuses policies without one.

## First things to do on your machine
1. `make up`, then `make demo`. If anything fails, fix it before starting Phase 1.
2. Look at a trace in Grafana (http://localhost:3000, data source Tempo).
3. Rotate `INTERLOCK_TOKEN_SECRET` in `.env`.
4. Start the Phase 1 backlog in `docs/roadmap.md`.
