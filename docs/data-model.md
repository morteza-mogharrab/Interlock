# Data model (migrations 0001 and 0002)

```
tenant ─┬─ project
        ├─ app_user        (roles, projects, disciplines, active)          [0002]
        ├─ agent ── agent_version (immutable: allowed_tools, allowed_projects,
        │              │           config.models, config.may_delegate_to)
        ├─ run ────────┘   (agent_version, project, on_behalf_of, budget, spent,
        │   │               tokens, model_calls, parent_run_id, scope_tools)  [0002]
        │   ├─ task        (sub-tasks, attempts, deadlines; durable in Phase 2)
        │   └─ approval    (pending | approved | rejected | expired; approver)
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
| `run` | One objective, one human, one project | Token claims must match the run row on every call; accounting columns are updated atomically by the model gateway |
| `task` | Units of work in a run | Execution moves to Temporal in Phase 2 (ADR 0006) |
| `approval` | Human gate on consequential actions | Created by `require_approval` decisions (ADR 0004); separation of duties on decide |
| `policy` | Versioned policy history | The gateway's source of truth from Phase 1, hot-reloaded |
| `tool_server`, `tool` | Tool registry | Manifest pinning (ADR 0013) |
| `signing_key` | Run-token keys | Rotated with `interlock-admin rotate-key`; old keys stay published |
| `memory_item` | Scoped memory | Quarantined by default when derived from untrusted input (ADR 0011) |
| `audit_event` | Tamper-evident record | Text columns, not foreign keys, so audit survives deletes elsewhere (ADR 0007) |

Models are in `packages/interlock-core/src/interlock_core/models.py`. They run on
PostgreSQL in production and SQLite in fast tests; PostgreSQL-only features (advisory
locks, the append-only trigger, pgvector later) are guarded by dialect checks. A test
asserts that autogenerate finds no difference between the models and the migrations.
