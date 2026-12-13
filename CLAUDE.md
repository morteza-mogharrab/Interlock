# Instructions for coding agents working on Interlock

Read `README.md`, `docs/architecture.md` and the ADR for the area you touch before
changing code. These rules are not optional.

## Non-negotiables
- The gateway is the only path from an agent to a tool (ADR 0001). Never add a code path
  that calls a tool server without a policy decision and an audit row.
- Deny by default. New MCP methods, tools or argument attributes are refused until a
  policy and a test cover them.
- Never put secrets, raw tool arguments or results into logs, span attributes or audit
  rows. Hash them (`interlock_core.audit.sha256_json`).
- `audit_event` is append-only. Never write UPDATE or DELETE against it.
- Every Cedar policy has a unique `@id`. Policy changes ship with tests in
  `tests/test_policy.py`.
- Agents never hold provider keys or tool credentials. Model calls go through the model
  gateway (ADR 0012); never give an agent container `ANTHROPIC_API_KEY`.
- Never store prompts or completions; the model gateway records hashes and counts only.
- New tools are registered in the `tool` table (seed: `policies/tools.json`) with a
  `context_map` for every argument a policy needs (ADR 0013).
- `on_behalf_of` always comes from the signed-in human, never from a request body.
- Data is synthetic. Never add real company, customer or employee data.
- Never put run tokens, API keys or other secrets into Temporal workflow inputs, signals
  or results: workers fetch tokens per step (ADR 0006). Workflow code stays
  deterministic: model and tool calls only as activities.
- Every tool call from a durable run carries an idempotency key, and new side-effecting
  tools must be safe to replay through the gateway's ledger (ADR 0015).
- Approvals are grants for exact arguments, used once, before expiry (ADR 0004). Never
  add a path that executes a `require_approval` action without consuming a grant.
- Memory an agent proposes is quarantined until a person confirms it (ADR 0011). Never
  add a path that makes agent-written memory recallable without human review, and never
  let an agent choose its memory scope: it comes from the run token.
- Who may decide an approval comes from `@approver_role` / `@escalate_to` on Cedar
  approval policies (ADR 0016). Never hard-code approval thresholds in Python.
- Specialists are child runs created through `service.delegate_run` (ADR 0017): never
  give a child a tool its parent does not hold.
- Model-written code runs only through the `code/run_python` tool and its sandbox
  (ADR 0020). Never `exec`, `eval` or shell out with agent-supplied text anywhere else,
  and never give the `code` container a network with a route out or any secret.
- Notifications carry a subject, a console link and non-sensitive facts only (ADR 0018,
  ADR 0019): never tool arguments, results, amounts from arguments, or tokens. Delivery
  is best effort and must never block or fail the action that triggered it.
- The runtime never knows about a workload (ADR 0023). Nothing in `packages/` may name or
  import anything in `workloads/`, and workloads use only `interlock-sdk` and the public
  API. A workload that needs a new policy fact maps it onto an existing context slot. Do
  not add one-off slots or transforms; changing `CONTEXT_SLOTS` or `TRANSFORMS` is a
  schema change for a major version.
- Production backends sit behind settings (ADR 0022): signing `db|kms`, anchors `dir|s3`,
  rate limits `memory|db`. New code calls `keys.signer(...)`, `admin.anchor_store(...)`
  and the `Limiter` protocol, never a concrete backend.
- Deployments keep the Compose isolation. The worker never receives the database URL or
  any secret beyond its service key and the payload key. Only the gateway receives the
  model key. Tool servers receive no secrets and reach nothing but their own system.
  `terraform test` and `tests/test_deploy.py` check this; extend them when you change
  `deploy/`.
- Migrations and the seed run on every control-plane replica at start-up, under
  `lock_schema`. Keep both idempotent.
- Every new control ships with a red-team case in `evals/redteam/cases.yaml` that points
  at the test performing the attack (ADR 0021). `make redteam` must stay at 100 %.

## Conventions
- Python 3.12+, typed (`mypy --strict` passes), Ruff for lint and format, line length 100.
- Packages live in `packages/*/src/<name>`; shared code goes in `interlock-core`.
- Database changes: edit `models.py`, then `uv run alembic revision --autogenerate`, then
  review the migration by hand. Migrations must downgrade cleanly.
- Tests: unit tests next to the area (`tests/test_<area>.py`); anything crossing HTTP
  boundaries goes in `tests/test_e2e.py`; anything needing a real Temporal server goes in
  `tests/test_durable.py`, `tests/test_assessment.py` or `tests/test_phase4_durable.py` (set `TEMPORAL_CLI_PATH` or put
  `temporal` on PATH).
- Console: `console/` (React + TypeScript + Vite). `npm run build` must pass. It is
  configured at run time (`/config.json`), so never bake URLs into the build.
- Versions: one version everywhere (`tests/test_deploy.py::test_one_version_everywhere`).
  A release bumps every `pyproject.toml`, `interlock_core.__version__`, the chart,
  the Terraform `image_tag` default and `console/package.json`, and adds a `CHANGELOG.md`
  section.
- Docs: `docs/` is the documentation site (`make docs`, strict). New pages go into the
  `nav` in `mkdocs.yml`; links must resolve.

## Before you say you are done
```bash
make check            # ruff, mypy, pytest
make redteam          # every red-team case must hold
make docs             # if you touched docs/
make deploy-check     # if you touched deploy/ (needs terraform and helm)
```
Report the result honestly, including failures. Update the relevant ADR if a decision
changed, and `docs/threat-model.md` if a control changed.
