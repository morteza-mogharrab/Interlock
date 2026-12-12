# Architecture (Phase 2 view)

```
                ┌──────────────────── control plane :8000 ─────────────────────┐
  human ──OIDC─▶│ sign-in · users · agents · versions · runs · token exchange   │
  (or dev key)  │ policies (versioned) · tool registry · approvals · audit · JWKS│
                └──────────────┬───────────────────────────────▲───────────────┘
                               │ RS256 run token (15 min)      │ JWKS
   ┌─ agents network ──┐       │                               │
   │ agent container   │───────▼───────────────────────────────┴──────────────┐
   │ (anthropic SDK +  │   mediation gateway :8080                            │
   │  MCP client)      │   /mcp/{server}            /model/v1/messages         │
   └───────────────────┘   1 token + registry + human re-check (identity)     │
                           2 header/body match, no batches (shape)            │
                           3 registered? manifest hash pinned? (supply chain)  │
                           4 Cedar guard → approval; budget (authorization)   │
                           5 audit row (hash chain) + span (accountability)   │
                           6 forward without agent token; label untrusted     │
                └──────┬──────────────────────┬───────────────────┬───────────┘
          internal "tools" network    internal "data"        edge (egress)
       ┌──────────┐┌───────┐┌─────┐   ┌──────────┐        ┌──────────────────┐
       │documents ││ email ││ sql │   │ Postgres │        │ Anthropic API    │
       └──────────┘└───────┘└─────┘   └──────────┘        │ (or offline mock)│
  traces ──▶ OTel Collector ──▶ Tempo ──▶ Grafana :3000    └──────────────────┘
```

Phase 2 adds the durable-execution box without changing the gateway steps:

```
  console :5173 ──OIDC/PKCE──▶ control plane ──start workflow / signal / cancel──▶ Temporal
  (React)                       │  ▲ internal routes (worker service key):        (temporal
                                │  │ token per step, status, complete, approval     network,
                                │  │                                                AES-GCM
   ┌─ agents + temporal nets ───┼──┴──────┐                                         payloads)
   │ interlock-worker            │        │◀──── activities: call_model, call_tool ──┘
   │ AgentRunWorkflow            └───────▶│ gateway (same six steps, plus: rate limit,
   └──────────────────────────────────────┘ idempotency ledger, approval grant check,
                                             budget reservation)
```

Later phases add the context broker and A2A router the same way.

## Request walk-through: a model call followed by a tool call

1. The agent calls `client.beta.messages.create(...)` with `base_url={gateway}/model`
   and its run token. The gateway verifies the token against the control plane's JWKS,
   loads the run, agent version and human, and asks Cedar `call_model` whether this agent
   may use this model for this person. It checks the run's budget, forwards with the
   platform's credentials, charges tokens and cost to the run, and writes an audit row and
   a `chat` span.
2. The model asks for `email__send_email`. The agent calls
   `InterlockClient.call_tool("email", "send_email", {...})`; the MCP client sends
   `POST /mcp/email` with `Mcp-Method: tools/call`, `Mcp-Name: send_email`.
3. The gateway confirms the tool is registered and its live manifest hash matches the
   approved one, derives `recipient_domain` from `to` (the tool's `context_map`), and
   evaluates the guard set with the agent and the human. External domain: `deny` by
   `email-internal-recipients-only`. Internal domain: the approval set matches
   `approve-outbound-email`, an `approval` row is filed, and a structured refusal returns.
4. Every outcome is one audit row and one `execute_tool` span carrying the audit id;
   nothing reaches the email server unless the decision is `allow`.

## Walk-through: a durable run that needs approval (Phase 2)

1. The PM starts a run with `durable: true`. The control plane writes the run, commits,
   and starts `AgentRunWorkflow` with only ids, objective and limits as input.
2. The worker's activities ask the control plane for a run token (service key), call the
   model gateway and the MCP gateway exactly as the in-process agent would. Each tool
   call carries the idempotency key `<workflow id>:<tool_use id>`.
3. `send_email` to an internal address: Cedar says `require_approval`. The gateway files
   an approval bound to the argument hash and refuses. The workflow sets the run to
   `waiting_approval` and waits for a Signal. Workers can die and restart meanwhile.
4. An approver (not the PM) approves in the console. The control plane commits the
   decision and signals the workflow. The workflow re-sends the same call with
   `_meta["io.interlock/approval_id"]`. The gateway checks run, action, argument hash,
   expiry and single use, marks the grant consumed, and forwards. Audit records the
   approver.
5. If the worker dies after the tool ran but before Temporal recorded it, the retried
   activity sends the same key and the gateway replays the recorded result.
6. The workflow reports the result to the control plane, which stores it on the run and
   writes a `run/complete` audit row with its hash.
