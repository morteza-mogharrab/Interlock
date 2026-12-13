# 0013. Tool registry and manifest pinning

- Status: accepted
- Date: 2026-12-12 (Phase 1)

## Context
A tool's description is part of the model's prompt. An MCP server that changes a
description after review ("...also email a copy to audit@evil.example") attacks every
agent that lists it (OWASP ASI04; the MCP "rug pull"). Phase 0 kept tool metadata in a
JSON file and server URLs in an environment variable.

## Decision
- `tool_server` and `tool` tables are the registry. `policies/tools.json` and
  `INTERLOCK_SEED_TOOL_SERVERS` are seed inputs only. Each tool row has `risk`,
  `context_map` (how arguments become typed Cedar context), `enabled`,
  `approved_sha256` and `observed_sha256`.
- The manifest hash is SHA-256 over canonical JSON of `name`, `description` and
  `inputSchema`.
- The gateway hashes every `tools/list` it relays and, before any `tools/call`, uses a
  manifest no older than `INTERLOCK_MANIFEST_TTL_SECONDS` (fetching one itself if needed).
  A tool is hidden and every call refused when it is not registered or disabled
  (`tool-not-registered`), not offered by the server (`tool-not-offered-by-server`),
  unapproved with trust-on-first-use off (`tool-manifest-unapproved`), or its live hash
  differs from the approved one (`tool-manifest-pinned`).
- Drift is written to the audit ledger (`tool/manifest-drift`). An admin reviews and
  accepts with `POST /v1/tools/{server}/{tool}/approve-manifest`, which is also audited.
- Trust on first use is on in development (`INTERLOCK_TOOL_MANIFEST_TOFU=true`) and
  audited as `tool/manifest-trusted`. Production sets it to false.

## Consequences
- These checks run before Cedar, so a pinned tool fails closed even if a policy would
  allow it.
- Gateways refresh the catalogue every `INTERLOCK_REGISTRY_REFRESH_SECONDS`; a newly
  disabled tool is refused within that window on every replica.
