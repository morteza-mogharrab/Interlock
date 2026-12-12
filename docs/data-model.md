# Data model (migration 0001)

```
tenant ─┬─ project
        ├─ agent ── agent_version (immutable: allowed_tools, allowed_projects, model)
        │              │
        ├─ run ────────┘   (agent_version, project_code, on_behalf_of, budget, status)
        │   ├─ task        (sub-tasks, attempts, deadlines; durable in Phase 2)
        │   └─ approval    (pending | approved | rejected | expired)
        ├─ policy          (versioned Cedar text; files in Phase 0, table from Phase 1)
        └─ memory_item     (scope, provenance, trust, quarantine; embeddings in Phase 3)
tool_server ── tool        (risk, schema; manifest hash for supply-chain pinning)
audit_event                (append-only, hash-chained; no foreign keys on purpose)
```

| Table | Why it exists | Notes |
| --- | --- | --- |
| `tenant`, `project` | Hard boundaries for data and policy | Project `code` (e.g. `AURORA`) is what tokens and policies use |
| `agent` | Accountable principal | `owner` answers for it, `sponsor` approved its scope; `status=suspended` is the kill switch |
| `agent_version` | Reviewable, immutable definition | Changing scope means a new version; runs pin a version |
| `run` | One objective, one human, one project | Token claims must match the run row on every call |
| `task` | Units of work in a run | Execution moves to Temporal in Phase 2 (ADR 0006) |
| `approval` | Human gate on consequential actions | Created by `require_approval` decisions (ADR 0004) |
| `policy` | Versioned policy history | Phase 1 loads policies from here with author and version |
| `tool_server`, `tool` | Tool registry | Phase 1 replaces `policies/tools.json` and `AGENTOS_TOOL_SERVERS` |
| `memory_item` | Scoped memory | Quarantined by default when derived from untrusted input (ADR 0011) |
| `audit_event` | Tamper-evident record | Text columns, not foreign keys, so audit survives deletes elsewhere (ADR 0007) |

Models are in `packages/agentos-core/src/agentos_core/models.py`. They run on
PostgreSQL in production and SQLite in fast tests; PostgreSQL-only features (advisory
locks, the append-only trigger, pgvector later) are guarded by dialect checks.
