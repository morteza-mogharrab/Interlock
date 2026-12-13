# 0011. Scoped memory with provenance and quarantine

- Status: accepted (implemented in Phase 3)
- Date: 2026-12-12 (Phase 0, revised in Phase 3)

## Context
Memory that agents write from untrusted content is a persistence channel for prompt
injection (OWASP ASI06): one poisoned document read once becomes an instruction every
later run obeys. Off-the-shelf memory layers (Mem0, Letta, Zep/Graphiti) do not enforce
tenant and project scoping, provenance or human review the way this runtime needs.

## Decision
- **The context broker is a tool server, not a side channel.** It is the built-in
  `memory` server (`internal://memory`, `interlock_gateway.context_broker`) with two
  tools, `recall` (read) and `remember` (write). Calls pass every gateway step:
  registry, manifest pinning, Cedar, audit and spans. Agents only get it if their
  version lists the tools.
- **Scope comes from the run token, never from the agent.** The broker uses the verified
  run's project, tenant and agent. The `project` argument must match the run's project
  (`tool-arguments-stay-in-run-project`). Scopes are `project` (`AURORA`) and `agent`
  (`document-agent@AURORA`).
- **Everything an agent proposes starts `quarantined`.** `recall` returns only `active`
  memories. A person on the project confirms or rejects each proposal in the console
  (`POST /v1/memories/{id}/review`). **Separation of duties:** the person whose run
  proposed it cannot confirm it. A person can add a fact directly; it is active at once
  and audited (`memory/add`).
- **Provenance travels with the fact.** `source_ref` (document and page, or table),
  `source_run_id`, `author`, `reviewed_by`, `reviewed_at`; `recall` returns who confirmed
  each memory, so the agent can cite it.
- **Reviewers get hints, not verdicts.** `flags` mark external addresses, links,
  instruction-like and secret-like text. Flags never auto-approve or auto-reject.
- **Duplicates are folded** by `content_sha256` over (scope, key, content), so retries and
  repeated runs do not pile up review work.
- **Retrieval uses a local embedder.** A 256-dimension feature-hashing embedding (tokens
  and bigrams) stored as JSON, ranked by cosine in the broker. No embedding provider, no
  network, deterministic tests. Swapping in pgvector and a real embedding model is a
  storage and function change behind `memory.recall` (Phase 4 backlog).
- The audit trail records the argument hash of `remember`, never the content.

## Consequences
Memory is slower to "learn", by design: a fact helps only after a person confirms it. The
review queue needs an owner on each project. Feature hashing is weaker than a learned
embedding for paraphrases; at the scale of one project's confirmed facts it is adequate,
and the interface does not change when it is replaced.
