# 0007. Hash-chained, append-only audit ledger

- Status: accepted
- Date: 2026-12-12 (Phase 0)

## Context
Reviewers must be able to trust that the record of what an agent did has not been edited
after the fact. Traces are sampled and mutable; they are not an audit log.

## Decision
- Every mediated decision writes one `audit_event` row: who (agent, version, human), what
  (action, resource, SHA-256 of arguments and of result), why (decision and policy ids),
  when, and the trace id.
- `hash = sha256(prev_hash || canonical_json(row))`, starting from 64 zeros. Writers take
  a transaction-scoped advisory lock on PostgreSQL so the chain never forks. On SQLite
  (dev and tests) a zero-row INSERT takes the database write lock first (Phase 3).
- A database trigger (migration 0001) rejects UPDATE and DELETE on `audit_event`.
- `GET /v1/audit/verify` and `interlock_core.audit.verify_chain` recompute the chain.
- Arguments and results are stored as hashes only. Phase 1 adds an optional encrypted
  payload store, and nightly export of the chain head to write-once object storage.

## Consequences
- Tampering by anyone without database superuser rights is prevented; tampering by
  someone with them is detectable once the chain head is anchored externally (Phase 1).
- The single lock serialises audit writes. Fine for Phase 0 scale; Phase 4 load tests
  will tell us whether to move to per-tenant chains.
