# Architecture (Phase 0 view)

```
            ┌──────────────── control plane :8000 ────────────────┐
  human ──▶ │ agents · versions · runs · run tokens · audit · kill │
            └───────────────┬──────────────────────────────────────┘
                            │ run token (JWT, 15 min)
  agent (SDK) ──────────────▼
            ┌──────────── mediation gateway :8080 ────────────────┐
            │ 1 verify token + registry re-check (identity)        │
            │ 2 Mcp-Method/Mcp-Name == body, no batches (shape)    │
            │ 3 Cedar guard set → approval set (authorization)     │
            │ 4 audit row (hash chain) + execute_tool span         │
            │ 5 forward without agent token, label result untrusted│
            └───────┬──────────────────────────┬───────────────────┘
        internal "tools" network       internal "data" network
            ┌───────▼───────┐ ┌────────┐   ┌──────────▼─────────┐
            │ documents MCP │ │ email  │   │ Postgres           │
            └───────────────┘ └────────┘   └────────────────────┘
  traces ──▶ OTel Collector ──▶ Tempo ──▶ Grafana :3000
```

The full target architecture (model gateway, context broker, A2A router, Temporal,
approval inbox, console) is in the implementation plan; each later phase adds one box
to this picture without changing the five gateway steps.

## Request walk-through: `tools/call`

1. Agent calls `AgentOSClient.call_tool("email", "send_email", {...})`. The official MCP
   client sends `POST /mcp/email` with `Mcp-Method: tools/call`, `Mcp-Name: send_email`.
2. Gateway verifies the JWT, loads the agent version and run, and refuses if the agent is
   suspended or the run is not live.
3. It derives `recipient_domain` from `to` (per `policies/tools.json`) and evaluates the
   guard set. External domain: `deny` by `email-internal-recipients-only`.
4. Internal domain: guard allows, approval set matches `approve-outbound-email`, so the
   gateway files an `approval` row and returns a structured refusal with its id.
5. Each outcome appends one audit row and closes one span; nothing reaches the email
   server unless the decision is `allow`.
