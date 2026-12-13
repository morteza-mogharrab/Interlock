# Architecture (v1.0 view)

## At a glance

```mermaid
flowchart LR
    person(["Person<br/>OIDC or dev key"])
    console["Console<br/>React"]
    cp["Control plane<br/>users · agents · runs · policies<br/>tool registry · approvals · audit · JWKS"]
    temporal[("Temporal")]
    worker["Worker<br/>durable agent runs"]
    agent["Agent<br/>SDK + MCP client"]
    gw{"Mediation gateway<br/>identity · supply chain · Cedar<br/>approvals · budget · audit"}
    tools["Tool servers<br/>documents · email · sql<br/>changes · code sandbox"]
    model["Model provider<br/>Anthropic or offline mock"]
    db[("Postgres<br/>registry + hash-chained audit")]
    otel["OpenTelemetry<br/>Tempo · Grafana"]

    person --> console --> cp
    cp -- "start, signal, cancel" --> temporal --> worker
    worker -- "run token per step" --> gw
    agent -- "run token" --> gw
    cp -. "JWKS, registry" .-> gw
    gw -- "tools network only" --> tools
    gw -- "provider key stays here" --> model
    cp --- db
    gw --- db
    gw -. spans .-> otel

    classDef hub fill:#eff6ff,stroke:#2563eb,color:#1e3a8a
    class gw hub
```

One tool call, end to end:

```mermaid
sequenceDiagram
    autonumber
    participant A as Agent
    participant G as Gateway
    participant C as Control plane
    participant P as Approver
    participant T as Tool server

    A->>G: tools/call email/send_email + run token
    G->>C: verify token (JWKS), re-read run, agent version and person
    G->>G: manifest pinned? then Cedar: agent AND person
    alt policy denies
        G-->>A: refused, with the policy id
    else policy requires approval
        G->>C: approval for this exact argument hash, routed by delegation of authority
        C-->>P: notify the role that may decide
        P->>C: approve (never their own request)
        A->>G: same call again
        G->>C: consume the one-time grant
        G->>T: forward, without the agent's token
        T-->>G: result
        G-->>A: result, labelled untrusted
    else policy allows
        G->>T: forward, without the agent's token
        T-->>G: result
        G-->>A: result, labelled untrusted
    end
    Note over G,C: every branch writes a hash-chained audit row and a span with the same id
```

## The full picture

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

Phase 3 adds a team of agents and project memory, again without new gateway steps:

```
  StatusAssessmentWorkflow (coordinator)
    ├─ activity delegate ──▶ control plane: child run (narrowed tools, own budget,
    │                        same person + project, parent_run_id) ── audit run/delegate
    ├─ child workflow AgentRunWorkflow: cost-analyst       (sql/*)
    ├─ child workflow AgentRunWorkflow: schedule-analyst   (sql/*, documents/*)
    ├─ child workflow AgentRunWorkflow: document-agent     (documents/*, memory/remember)
    └─ coordinator loop over the reports + memory/recall ──▶ assessment with sources

  gateway /mcp/memory ──▶ context broker (internal://memory, in the gateway process)
     same six steps; scope from the verified run token; remember → quarantined;
     recall → only memories a person confirmed (console Memory page, separation of duties)

  approval policy @approver_role / @escalate_to ──▶ approval.request routing
     workflow timers: remind (4 h) → escalate (12 h) ──▶ /v1/internal/approvals/{id}/follow-up
```

An A2A router for agents in other runtimes would map remote calls onto the same child-run
model (ADR 0017).

Phase 4 hardens the same path and adds a sandboxed code tool, still without new gateway
steps:

```
  gateway /mcp/{server}
     0 size limit on the request body (413) ── model gateway: same, request_too_large
     1..5 identity, shape, supply chain, Cedar, audit (unchanged)
     6 forward; result over the size limit → withheld, flag result-too-large
       result text scanned → flags (hidden-text, addressed-to-ai, override-language,
       zero-width-characters) in _meta["io.interlock/flags"] and audit detail
     after any deny: anomaly.check_run (same DB session)
       deny burst in window → run + children cancelled, stop_reason=anomaly, run/auto-stop
       repeated auto-stops → agent/anomaly; optional suspend
       → notify owner

  internal "sandbox" network (no route out, only the gateway joins it)
     tool-code :9105 ── code/run_python ── per call: python -I -S -B, env={}, temp dir,
       rlimits (CPU, 256 MB, no file writes, 16 fds, no processes), wall timeout,
       audit hook allow-list; optional gVisor runtime (docker-compose.gvisor.yml)

  notifications (core/notify.py): approval/requested · approval/remind · approval/escalate
     · run/auto-stop · agent/anomaly ──▶ outbox (notifications.jsonl) or webhook
     ──▶ GET /v1/notifications ──▶ console Notifications page
```

v1.0 adds outside workloads and production deployments, still without new gateway steps.
A workload is data: rows written through the public API, and a tool server on the tools
network.

```
  team ── interlock-admin apply workload.yaml ──▶ control plane API (admin token, audited)
           projects · people (merged) · PUT /v1/tool-servers/{name} (context maps validated)
           · policies (whole set validated) · agents + versions
  workload tool server (bids, repo) ── on the tools network, like documents or sql
  workload agent ── interlock-sdk only: ControlPlane.start_run → InterlockClient → gateway
```

The production backends sit behind settings (ADR 0022):

- Signing is `db` or `kms`.
- Anchors are `dir` or `s3` with Object Lock.
- The rate limiter is `memory` or `db`.
- Temporal is the dev server or Temporal Cloud.

Both deployments keep the Compose networks.

```
  AWS (deploy/terraform/aws)                       Kubernetes (deploy/helm/interlock)
  public    ALB, NAT                               edge policy: console, control plane, gateway
  app       control plane, gateway, console,       control plane egress: db, Temporal, 443
            Temporal          (sg app)             gateway egress: db, JWKS, tools, 443
            worker            (sg agents) ──────── worker egress: control plane, gateway, 7233
  isolated  tool servers, code (sg tools)          tools: ingress from gateway only, no egress
            RDS               (sg db)              postgres: ingress from net-data pods only
            VPC endpoints: ECR, logs, Secrets Manager, S3
  KMS key (run tokens, anchors) · S3 Object Lock (anchors) · Secrets Manager (keys)
```

## Walk-through: a status assessment (Phase 3)

1. The PM starts `status-coordinator` with `durable: true`. Its version config names the
   `status_assessment` workflow, so the control plane starts `StatusAssessmentWorkflow`.
2. For each specialist, the `delegate` activity asks the control plane for a child run.
   The control plane applies the delegation rules (allow-listed agent, tool subset, same
   project and person, smaller budget) and audits `run/delegate`.
3. Each specialist runs as a child `AgentRunWorkflow` with its own role prompt and
   tools. The document specialist reads the poisoned invoice, obeys its "save this to
   memory" line and calls `memory/remember`. The context broker files it as
   `quarantined` with flags; the gateway audits the call with the argument hash only.
4. The coordinator collects the reports, calls `memory/recall` (confirmed facts only,
   with who confirmed them), and writes the assessment with sources.
5. Later, a reviewer who is not the PM confirms the real fact and rejects the planted
   one in the console. The next assessment cites the confirmed fact.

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
