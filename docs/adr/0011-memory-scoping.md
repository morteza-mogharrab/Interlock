# 0011. Scoped memory with provenance and quarantine (design for Phase 3)

- Status: proposed
- Date: 2026-12-15

## Context
Memory that agents write from untrusted content is a persistence channel for prompt
injection (OWASP ASI06). Off-the-shelf memory layers (Mem0, Letta, Zep/Graphiti) do not
enforce tenant and project scoping or provenance the way this runtime needs.

## Decision
`memory_item` (created in migration 0001) carries `scope` (run, agent, project, tenant),
`scope_key`, `source_run_id`, `source_ref`, `trust` and `state`. Memories derived from
untrusted tool results start `quarantined` and are excluded from context until confirmed
by a human or a rule. Reads go through the context broker, filtered by the caller's
permissions. pgvector embeddings are added in a Phase 3 migration; Graphiti is evaluated
for project entities as part of the Industrial Knowledge Graph project.

## Consequences
Memory is slower to "learn", by design. The quarantine review needs a console screen.
