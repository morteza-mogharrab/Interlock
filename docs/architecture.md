# Architecture (Phase 1 view)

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

Each later phase adds one box (Temporal, context broker, A2A router, console) without
changing the gateway steps.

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
