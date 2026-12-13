# 0017. Multi-agent work as governed child runs

- Status: accepted
- Date: 2026-12-12 (Phase 3)

## Context
The Phase 3 gate is a Project Aurora status assessment: cost, schedule and documents,
combined for a leadership review. One agent with every tool is the easy build and the
wrong one: a single prompt injection then reaches every tool, and nobody can say which
part of the answer came from where.

## Decision
- **`StatusAssessmentWorkflow`** runs a coordinator and three specialists: cost analyst
  (`sql/*`), schedule analyst (`sql/*`, `documents/*`) and document agent (`documents/*`,
  `memory/remember`). It is chosen when the agent version's config says
  `workflow: status_assessment`.
- **Each specialist is a real child run**, created through the same delegation path as
  token exchange (`service.delegate_run`, ADR 0005): same tenant, project and human,
  tools narrowed to the intersection of the parent's and the specialist's, a share of the
  parent's budget, shorter life, `parent_run_id` set, the delegation allow-list enforced.
  The worker asks for it on an internal route (`POST /v1/internal/runs/{id}/children`),
  audited as `run/delegate`.
- **Each specialist is a Temporal child workflow** (`AgentRunWorkflow`) with its own
  history, retries and idempotency keys. Specialists run in parallel; the coordinator
  then runs its own loop over their reports, plus `memory/recall` and the documents it
  needs, and writes the assessment with sources.
- **The coordinator never gets a specialist's tools by delegation.** Delegated runs
  cannot act externally (`delegated-runs-cannot-act-externally`), and specialists cannot
  delegate further.
- **The kill switch reaches the team.** Suspending the coordinator cancels its run and
  workflow; finishing a parent cancels its children (Phase 1 rule), and child workflows
  are cancelled with their parent.
- **A2A is deferred.** All agents here run in one runtime. Agent-to-agent calls between
  runtimes are worth building once a second runtime exists to talk to; the child-run
  model above is what an A2A router would map remote calls onto.

## Consequences
Every line of the assessment traces to a specialist run, its tool calls and its audit
rows. Costs more model calls than one agent; budgets are split explicitly. The mock
model plays each role deterministically from its system prompt, so the whole team is
tested end to end without a provider key.
