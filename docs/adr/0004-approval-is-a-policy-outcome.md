# 0004. Human approval is a policy outcome, not agent code

- Status: accepted (resumption implemented in Phase 2)
- Date: 2026-12-12 (Phase 0, revised in Phase 2)

## Context
EPCM firms already run approvals through delegation-of-authority tables (for example,
change orders over CAD 50,000 need the owner's representative). Approvals coded inside
agents are invisible to auditors and easy to skip.

## Decision
Policy decisions have three outcomes: `allow`, `deny`, `require_approval`. The approval
set (`policies/approval/`) is evaluated only after the guard set allows; a matching
permit there means "allowed after a human approves".

On `require_approval` the gateway files one `approval` row per (run, tool, argument
hash), reusing a pending one so retries do not flood the inbox, and returns a structured
refusal with the approval id. Nothing is executed.

An approval is a **grant for these exact arguments, once, for a limited time**:

- `args_sha256` binds it to the arguments the approver saw (the raw arguments are kept
  with the approval and shown in the console inbox).
- `expires_at` (default 24 h, `INTERLOCK_APPROVAL_TTL_SECONDS`): an expired approval can
  be neither decided nor used.
- To execute, the caller re-sends the call with `_meta["io.interlock/approval_id"]`. The
  gateway checks run, action, argument hash, status `approved`, not expired, not
  consumed, then marks it consumed (`consumed_at`, `consumed_key`) and forwards. Any
  mismatch is `deny` with `approval-invalid`. The audit row records the approver.
- Separation of duties: the person the agent acts for cannot approve, and the approver
  must be on the run's project (ADR 0014).

The durable workflow waits for the decision as a Temporal Signal and resumes the parked
call with the grant (ADR 0006), so the agent does not re-ask and a worker restart in
between changes nothing.

## Consequences
- Approval rules are reviewable in one place and show up in audit with their ids.
- An agent cannot get "approved for one email, send a different one": swapping a single
  character of the body invalidates the grant (`test_grant_is_bound_to_the_exact_arguments`).
- Reminders and escalation chains are Phase 3 work.
