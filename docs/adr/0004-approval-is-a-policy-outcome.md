# 0004. Human approval is a policy outcome, not agent code

- Status: accepted
- Date: 2026-12-15

## Context
EPCM firms already run approvals through delegation-of-authority tables (for example,
change orders over CAD 50,000 need the owner's representative). Approvals coded inside
agents are invisible to auditors and easy to skip.

## Decision
Policy decisions have three outcomes: `allow`, `deny`, `require_approval`. The approval
set (`policies/approval/`) is evaluated only after the guard set allows; a matching
permit there means "allowed after a human approves". In Phase 0 the gateway records an
`approval` row and returns a structured refusal with the approval id; nothing is
executed. In Phase 2 the run's Temporal workflow waits on a Signal, and approval or
expiry resumes or escalates it.

## Consequences
- Approval rules are reviewable in one place and show up in audit with their ids.
- Phase 2 must make the parked call resumable without the agent re-asking.
