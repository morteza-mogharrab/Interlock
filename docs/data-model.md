# Data model (migrations 0001 to 0005)

```
tenant ─┬─ project
        ├─ app_user        (roles, projects, disciplines, active)          [0002]
        ├─ agent ── agent_version (immutable: allowed_tools, allowed_projects,
        │              │           config.models, config.may_delegate_to)
        ├─ run ────────┘   (agent_version, project, on_behalf_of, budget, spent,
        │   │               reserved, tokens, model_calls, parent_run_id,
        │   │               scope_tools, workflow_id, result)                 [0002, 0003]
        │   ├─ task        (sub-tasks, attempts, deadlines)
        │   ├─ approval    (pending | approved | rejected | expired; approver;
        │   │               args_sha256, expires_at, consumed_at/key)         [0003]
        │   └─ tool_call_record (idempotency key, args hash, in_progress|done,
        │                        recorded response)                            [0003]
        ├─ policy          (versioned Cedar text, one active version per name)
        └─ memory_item     (scope, provenance, trust, quarantine; embeddings in Phase 3)
tool_server ── tool        (risk, context_map, approved/observed manifest hash) [0002]
signing_key                (RS256 keys for run tokens; public JWK published)    [0002]
audit_event                (append-only, hash-chained; no foreign keys on purpose)
```

| Table | Why it exists | Notes |
| --- | --- | --- |
| `tenant`, `project` | Hard boundaries for data and policy | Project `code` (e.g. `AURORA`) is what tokens and policies use |
| `app_user` | The humans agents act for | Roles and projects live here, not in the identity provider (ADR 0014) |
| `agent` | Accountable principal | `owner` answers for it, `sponsor` approved its scope; `status=suspended` is the kill switch |
| `agent_version` | Reviewable, immutable definition | Changing scope (tools, projects, models, delegation) means a new version |
| `run` | One objective, one human, one project | Token claims must match the run row on every call; `reserved_usd` holds in-flight model calls so `spent + reserved <= budget`; durable runs carry `workflow_id` and `result`; specialists are child runs with `parent_run_id` and narrowed `scope_tools` (ADR 0017) |
| `task` | Units of work in a run | Durable execution is in Temporal (ADR 0006); specialists run as child workflows (ADR 0017) |
| `approval` | Human gate on consequential actions | Created by `require_approval` decisions (ADR 0004); separation of duties on decide; a grant for one argument hash, used once, before it expires; `request` holds the delegation-of-authority routing (`approver_role`, `escalate_to`, `escalated`, `reminders`) (ADR 0016) |
| `tool_call_record` | Exactly-once tool effects | One row per (run, idempotency key); a retry gets the recorded response (ADR 0015) |
| `policy` | Versioned policy history | The gateway's source of truth from Phase 1, hot-reloaded |
| `tool_server`, `tool` | Tool registry | Manifest pinning (ADR 0013) |
| `signing_key` | Run-token keys | Rotated with `interlock-admin rotate-key`; old keys stay published. Empty in production when KMS signs (`INTERLOCK_SIGNING_BACKEND=kms`, ADR 0022) |
| `memory_item` | Scoped memory | Every agent proposal starts `quarantined`; recall returns only `active`; `author`, `reviewed_by`, `reviewed_at`, `flags`, `embedding` (256-d feature hash, JSON) and `content_sha256` for de-duplication added in migration 0004 (ADR 0011) |
| `rate_limit_window` | Shared rate limits (v1.0) | One row per (limit key, minute window) with a count; gateway replicas upsert it atomically, so N gateways enforce one limit (`INTERLOCK_RATE_LIMIT_BACKEND=db`, migration 0005, ADR 0022). Old windows are pruned as it goes |
| `audit_event` | Tamper-evident record | Text columns, not foreign keys, so audit survives deletes elsewhere (ADR 0007) |

Phase 4 adds no tables or columns. Anomaly stops are recorded in `audit_event`
(`run/auto-stop`, `agent/anomaly`) and in `run.result.stop_reason`; tool-result flags in
`audit_event.detail.result_flags`; notifications live in the outbox file or the webhook
receiver, not in the database, so a delivery problem never touches a transaction.

Models are in `packages/interlock-core/src/interlock_core/models.py`. They run on
PostgreSQL in production and SQLite in fast tests; PostgreSQL-only features (advisory
locks, the append-only trigger, pgvector later) are guarded by dialect checks. A test
asserts that autogenerate finds no difference between the models and the migrations.

v1.0 (Phase 5) adds `rate_limit_window` (migration 0005) and nothing else. Workloads
reuse the existing tables. Their projects, people, tool servers, policies and agents are
ordinary rows, written through the API by `interlock-admin apply` (ADR 0023). Migrations
and the seed take a Postgres advisory lock, so replicas that start together take turns.
