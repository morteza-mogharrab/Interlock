# 0016. Delegation of authority and approval follow-up

- Status: accepted
- Date: 2026-12-12 (Phase 3)

## Context
In EPCM work, who may approve a commitment depends on its size: the delegation-of-
authority (DoA) table. Phase 2 approvals went to "any approver on the project". That is
wrong for money: a CAD 420,000 change order must go to the project director, and an
approval that sits for days must not silently block a run or be forgotten.

## Decision
- **The DoA table is Cedar, in the approval set.** Each approval policy may carry
  `@approver_role("...")` (who may decide) and `@escalate_to("...")` (who may also decide
  once escalated). `PolicyEngine.approval_routing` reads the annotations of the matching
  policies; when several match, the most senior role in `ROLE_ORDER`
  (`approver` < `project_director` < `admin`) wins. Unannotated approvals keep the Phase 2
  rule (approver or admin).
- **Hard limits stay in the guard set.** `change-orders-over-1m-are-not-for-agents`
  denies above CAD 1,000,000: no approval is offered, because that decision belongs in
  the cost system with a board, not in an agent run. Only people in project controls may
  have an agent submit a change order at all.
- **Routing is stored on the approval** (`request.approver_role`, `escalate_to`) when it
  is filed, so later policy edits do not change who may decide a pending request.
- **The control plane enforces it.** `approval_deciders()` gives the roles allowed to
  decide; anyone else gets HTTP 403 "delegation of authority". Separation of duties and
  project membership still apply. The inbox shows `approver_role`, `escalated`,
  `reminders` and `can_decide` per item.
- **Follow-up is a workflow timer.** While a durable run waits, it sends a reminder
  after `approval_remind_seconds` (default 4 h) and escalates after
  `approval_escalate_seconds` (default 12 h), through the worker-only route
  `POST /v1/internal/approvals/{id}/follow-up`. Both are audited (`approval/remind`,
  `approval/escalate`). Temporal timers survive worker restarts, so no cron job is
  needed. The approval's own expiry still applies.
- **A simulator before every change.** `POST /v1/policies/simulate` evaluates one
  concrete call under the current set and under proposed edits, returning both
  decisions, the policy ids and the approver role. Nothing is saved. The console's
  policy editor uses it.

## Consequences
DoA thresholds are reviewable text with tests (`tests/test_doa.py`) instead of code.
Reminders are audit rows and inbox counters, and since Phase 4 also notifications
(`interlock_core.notify`: outbox or Slack-compatible webhook) to exactly the roles that
may decide, with no tool arguments in the message. New approvals notify the same way. Escalating to `admin` means a platform admin can
decide a stale large approval; organisations that do not want that set `@escalate_to`
to another business role.
