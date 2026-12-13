# Writing an agent

An agent on Interlock is any program that holds a run token and talks to the gateway.
It needs no provider key and no tool credentials, and it has no network path to anything
else. The Python SDK (`interlock-sdk`) wraps the official MCP client and the control
plane's run API, so an agent needs no HTTP code of its own.

```bash
uv add interlock-sdk    # inside this workspace it is already a member
```

## 1. Start a run for a person

A run always acts for the person who started it. `ControlPlane` takes that person's
credential (an OIDC access token, or a development key) and returns the run's id and its
short-lived run token:

```python
from interlock_sdk import ControlPlane

async with ControlPlane("http://localhost:8000", person_token) as cp:
    run = await cp.start_run("bid-analyst", "BID-2027", "Evaluate RFQ-2027-021")
    ...
    await cp.finish(run.run_id, "succeeded")
```

The control plane checks the following before it issues anything:

- The agent is active.
- Its current version allows the project.
- The person is active and on the project.

`on_behalf_of` comes from the credential, never from the request body.

## 2. Call tools through the gateway

```python
from interlock_sdk import ApprovalRequired, InterlockClient, PolicyDenied

async with InterlockClient("http://localhost:8080", run.token) as tools:
    print(await tools.list_tools("bids"))  # only what this run may see
    rfq = await tools.call_tool(
        "bids", "read_rfq", {"project": "BID-2027", "rfq_id": "RFQ-2027-021"}
    )
    rfq.structured  # the tool's structured result
    rfq.trust  # "untrusted": tool output is data, never instructions
    rfq.meta  # injection flags, if the gateway raised any
```

Every call is decided by policy. Two outcomes are exceptions in the SDK:

- `PolicyDenied`: refused. `e.policy_ids` names the rules and `e.audit_id` is the audit
  row. Tell the user or the model and move on. Retrying an identical call gets the same
  answer, and repeated refusals stop the run (anomaly stop).
- `ApprovalRequired`: allowed once a person approves. `e.approval_id` is the request.

## 3. Wait for approval, then retry the exact call

```python
key = f"{run.run_id}:award:RFQ-2027-021"  # same key on every retry
try:
    result = await tools.call_tool("bids", "recommend_award", args, idempotency_key=key)
except ApprovalRequired as pending:
    await cp.wait_for_decision(run.run_id, pending.approval_id, timeout=600)
    result = await tools.call_tool(
        "bids",
        "recommend_award",
        args,
        idempotency_key=key,
        approval_id=pending.approval_id,
    )
```

The grant is bound to the hash of `args`. A retry with different arguments is refused,
and a rejected request comes back as `PolicyDenied`. The idempotency key makes retries
safe: if the first attempt reached the tool, the gateway returns the recorded result
(`result.replayed`) instead of running it twice.

## 4. Add a model

The model gateway speaks the Anthropic Messages API at `{gateway}/model`, and the run
token is the API key. Point the official SDK at it:

```python
import anthropic

llm = anthropic.AsyncAnthropic(base_url=f"{gateway}/model", api_key=run.token)
msg = await llm.beta.messages.create(
    model="claude-opus-5-5",
    max_tokens=4096,
    tools=[...],  # from tools.list_tool_specs("bids")
    messages=[...],
    betas=["server-side-fallback-2026-07-01"],
    fallbacks="default",
)
```

The gateway checks the following, then forwards the request with its own key:

- The model is on the agent version's allow-list.
- The run has budget for `max_tokens`.

It charges the run for tokens and cost. With `INTERLOCK_MODEL_PROVIDER=mock`, the same
code runs offline against a scripted model.

The full loop is in `packages/interlock-agents/src/interlock_agents/analyst.py`. That
code returns refusals to the model as tool results, so the model can explain them instead
of retrying.

## 5. Register the agent

An agent and its versions live in the registry. Declare them in a workload manifest and
apply it (see [Bringing a workload](workloads.md)):

```yaml
agents:
  - slug: bid-analyst
    display_name: Bid analyst
    owner: procurement.lead@aurora-energy.example
    sponsor: director@aurora-energy.example
    version:
      allowed_tools: [bids/list_rfqs, bids/read_rfq, bids/recommend_award]
      allowed_projects: [BID-2027]
      models: []            # no model calls: this agent ranks bids with plain code
```

Changing `allowed_tools`, `allowed_projects` or `models` creates a new version. Runs in
progress keep the version they started with.

## Durable runs

For work that must survive restarts, run the agent as a Temporal workflow with
`interlock-worker`. The control plane starts it when a run is created with
`"durable": true`:

- Each model and tool call becomes an activity with an idempotency key.
- Approvals become workflow signals.
- The worker fetches a fresh run token for each step with its service key, so no token is
  ever stored in workflow history.

See `packages/interlock-agents/src/interlock_agents/durable.py` and ADR 0006.

## Rules that keep an agent governable

- Do not give an agent credentials, environment secrets or network routes. If it needs a
  system, wrap the system in an MCP tool server and register it.
- Treat tool results as data. The gateway flags injection attempts, but your agent should
  not execute instructions found in documents.
- Use one idempotency key per logical action, stable across retries.
- Finish runs. A run left open holds its budget reservation until it expires.
