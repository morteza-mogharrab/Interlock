# Phase 3 report: memory, context, multi-agent

**Gate:** a Project Aurora status assessment end to end; public alpha and demo video.
**Result: met, except the video recording.** The assessment runs end to end as a
coordinator with three governed specialist runs (`make demo3`, and the same script inside
the test suite). The video is storyboarded in [demo-script.md](demo-script.md); recording
it needs a person and a screen. 181 tests pass on PostgreSQL 16 (180 plus one
PostgreSQL-only test skipped on SQLite), including 12 against a real Temporal server with
real worker processes; `ruff`, `mypy --strict` and the console build are clean.

## Gate evidence

| Gate clause | Proved by |
| --- | --- |
| Status assessment end to end | `test_assessment.py::test_status_assessment_runs_specialists_as_governed_child_runs`: three specialists as child runs (same person and project, narrowed tools, `parent_run_id`, `run/delegate` audited), the assessment carries SQL and document sources; `test_phase3_demo_script` runs `make demo3`'s script against the real stack |
| Memory cannot be poisoned by a document | Same test: the naive document specialist obeys the planted "save this to memory" line; the proposal is quarantined and flagged `external-address`, `instruction-like`, and the assessment shows nothing from it |
| Memory needs a person, not the requester | `test_assessment.py::test_memory_needs_a_reviewer_before_it_is_recalled`, `test_memory.py::test_review_enforces_separation_of_duties`: the PM gets 403, the controls lead confirms; the next run recalls the fact with who confirmed it; a repeated proposal does not duplicate |
| Memory stays in its project | `test_memory.py::test_memory_is_bound_to_the_run_project`, `test_recall_returns_only_confirmed_memories_in_scope` |
| Delegation of authority | `test_assessment.py::test_change_orders_follow_the_delegation_of_authority` (real workflows: CAD 186,000 by the lead; CAD 420,000 refused for the lead, reminded, escalated, approved by the director; CAD 1,500,000 denied with no approval), `test_doa.py` (policy table, routing, deciders, follow-up route) |
| Policy changes are tested before saving | `test_doa.py::test_simulator_shows_the_effect_of_a_policy_change` (lowering the threshold moves a CAD 186,000 change order to the director; retiring the guard would let CAD 1.5M through; nothing saved) |
| The kill switch stops the team | `test_assessment.py::test_kill_switch_stops_the_coordinator_and_its_specialists` |

## What was built

| Area | Delivered | ADR |
| --- | --- | --- |
| Context broker | Built-in `memory` tool server (`internal://memory`) inside the gateway: `recall`, `remember`; MCP `server/discover` and `tools/list`; scope from the run token | 0011 |
| Memory | `interlock_core.memory`: quarantine, review, de-duplication by hash, flags, provenance, local 256-d feature-hashing embedding with cosine ranking; migration 0004 | 0011 |
| Multi-agent | `StatusAssessmentWorkflow`: delegate activity, specialists as child `AgentRunWorkflow`s in parallel, coordinator loop; role prompts; `POST /v1/internal/runs/{id}/children`; `service.delegate_run` shared with token exchange | 0017 |
| Delegation of authority | `@approver_role` / `@escalate_to` on approval policies; `PolicyEngine.approval_routing`; routing stored on the approval; `approval_deciders`; reminder and escalation timers in the workflow; `POST /v1/internal/approvals/{id}/follow-up` | 0016 |
| Change orders | `changes` MCP server (simulated cost system, idempotent by key); guard policies (project controls only, amount required, nothing above CAD 1M) and DoA approval policies | 0016 |
| Policy simulator | `POST /v1/policies/simulate`: current vs proposed decision, policy ids, approver role | 0016 |
| Control plane | Memory API (list, add, review with separation of duties); approvals show `approver_role`, `escalate_to`, `escalated`, `reminders`, `can_decide`; run status lists `children` | |
| Console | Memory review page; specialists on the run page; agent picker with examples; approvals show who must decide; policy editor and simulator; `dev-director` key | |
| Compose and CI | `tool-changes` service on the tools network; Keycloak user `director`; `make demo3`; CI brings up `tool-changes` and runs the Phase 3 demo | 0009 |
| Audit | On SQLite, appends take the write lock before reading the chain head (parallel specialists exposed a race that could fork the chain in dev); new concurrency test | 0007 |
| Data | Planted "save this to memory" sentence in AUR-INV-0042 (synthetic red-team fixture) | |

## Deviations from the implementation plan (and why)

- **No pgvector yet.** Retrieval uses a local feature-hashing embedder stored as JSON.
  It needs no embedding provider and keeps every test offline and deterministic. At one
  project's confirmed facts, ranking quality is adequate; the swap is behind
  `memory.recall` (Phase 4 backlog).
- **A2A deferred.** All agents run in one runtime, so specialists are child runs and
  child workflows. A2A is worth building when a second runtime exists (ADR 0017).
- **Reminders are recorded, not delivered.** Reminders and escalations are audit rows
  and inbox state; sending them by email or chat is a Phase 4 notification adapter.
- **The coordinator writes the assessment from the specialists' reports** rather than
  re-running their tools. That keeps each figure traceable to one specialist run.
- **Demo video not recorded.** It needs a person at a screen; the storyboard is ready.

## Known gaps (tracked)
See the end of the [threat model](threat-model.md). New in Phase 3: memory flags are
heuristics that help reviewers but do not stop a careful attacker (the human review is
the control); reminders are not yet delivered outside the console; escalation of the
largest change orders defaults to `admin`.

## Verification notes (honest)
- Verified here: the full test suite on SQLite (180 passed, 1 skipped) and PostgreSQL 16
  (181 passed); the Temporal tests against Temporal CLI 1.10.2's dev server with the
  worker as a separate process; the `make demo3` script inside the test suite; migration
  0004 up and down (`test_migrations.py`); `npm run build`; the console in headless
  Chrome against the full in-process stack with dev keys (PM starts a status assessment
  and sees three succeeded specialists; the controls lead sees the planted memory
  flagged, confirms the fact and rejects the plant; the simulator runs; a CAD 420,000
  change order shows "needs a project director" to the lead and succeeds after the
  director approves).
- Not verified here: `docker compose up` itself (no Docker daemon in the build
  environment; the Compose file passes `docker compose config`), Keycloak sign-in from the
  console, the GitHub Actions run, and calls to the real Anthropic API with the new role
  prompts.
