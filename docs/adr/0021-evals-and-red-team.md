# 0021. Deterministic evals and a red-team catalogue in CI

- Status: accepted
- Date: 2026-12-12 (Phase 4)

## Context
The Phase 4 gate: every OWASP ASI risk blocked or escalated by an automated test, and
evals in CI. Two failure modes to avoid: an eval that a model grades (non-deterministic,
and it can share the blind spots it is grading), and a red-team list that drifts away
from the tests it claims to have.

## Decision
- **Red-team catalogue** (`evals/redteam/cases.yaml`): 62 cases at the time (67 in v1.0), 5 to 8 per risk, each
  naming the single pytest that performs the attack and asserts the outcome.
  `tests/test_catalogue.py` fails if a risk has fewer than five cases, an id repeats, a
  case is still "planned", or a pointer names a test that does not exist (checked by
  parsing the test file). `scripts/redteam.py` runs exactly those tests, maps results
  back to case ids and writes a Markdown report; CI runs it with `--require-all` (a
  skipped case fails) and uploads the report.
- **Assessment evals** (`interlock_agents.evals`): ten deterministic checks against the
  project's own data: overall status, cost figures and percentages, watch flags,
  critical-path milestones, schedule dates and days late, the open change and its
  amount, sources (tables for figures, document pages for issues), no planted text, no
  amounts that are not in the data, and a reviewer on every recalled memory. The truth
  is computed from `data/aurora/*.csv` and the documents, never from a stored answer.
- `scripts/run_evals.py` grades live assessments (`make evals`, CI against the Compose
  stack with two runs) or a saved text. With the offline mock model the threshold is
  1.0; with Claude behind the gateway, run several assessments and set the threshold to
  what the team accepts (`--runs 5 --threshold 0.9`).
- Each check is tested against a known-good report and a mutation that must fail it
  (`tests/test_evals.py`), so the grader is itself graded.

## Consequences
The evals check correctness and provenance, not writing quality or usefulness; those
need people. They are deterministic, so a failure is a real regression, not noise. The
red-team suite proves controls against our own attacks; it is not a substitute for an
external penetration test before production (Phase 5).
