# Interlock

**A self-hosted, governed runtime for enterprise AI agents.** No agent action happens
unless the runtime can say who did it, on whose behalf, under which policy, with what
evidence, and who approved it.

Agents built with any framework call tools and models through one gateway. The gateway
checks every call against Cedar policies that consider both the agent and the person it
acts for. It routes risky actions to the right human, runs durable work on Temporal, and
writes a hash-chained audit ledger with signed anchors. Agents never hold a model key or
a tool credential.

![A run in the console: a poisoned invoice's email is denied, and the email the person asked for waits for approval](assets/screenshots/01-run-detail.png)

<div class="grid" markdown>

- **[Quick start](quickstart.md)**: the whole stack on a laptop in ten minutes, and the
  v1.0 demo.
- **[Concepts](concepts.md)**: runs, run tokens, the gateway, policies, approvals, audit.
- **[Policy cookbook](policy-cookbook.md)**: recipes for the controls people ask for.
- **[Writing an agent](writing-an-agent.md)**: the SDK, a model loop, approvals.
- **[Bringing a workload](workloads.md)**: a tool server, policies, people and an agent in
  one manifest, applied through the API.
- **[Operating in production](operating/production.md)**: AWS with Terraform in under an
  hour, or Kubernetes with Helm.

</div>

## What v1.0 proves

Two workloads the runtime was not written for run on it unchanged:

- **Bid Intelligence.** An analyst agent ranks vendor bids on a request for quotation
  and recommends an award. Who must approve depends on the amount. Planted vendor
  instructions get nowhere.
- **A coding-agent factory.** A coding agent runs a repository's tests in Interlock's
  sandbox, fixes the bug and merges after review. It cannot touch the CI workflow.

Each workload brings its own tool server, Cedar policies, people and agent. A team applies
them through the public API with `interlock-admin apply`. The runtime packages contain no
workload code, and a test checks that they never will.

## The controls, on every call

1. **Identity.** The control plane issues short-lived RS256 run tokens, signed in AWS KMS
   in production. Each call re-reads the run, the agent version and the human from the
   registry.
2. **Agent AND human.** Cedar decides with both. The agent's version must allow the tool,
   and the person it acts for must be active, on the project, and in the right discipline.
3. **Supply chain.** Each tool's description and schema are hash-pinned, and a changed
   manifest is refused until an admin approves it.
4. **Models and money.** Agents never hold a provider key. The model gateway checks the
   model allow-list and the run's budget.
5. **Approvals.** An approval is bound to the exact argument hash, is single use and
   expires. It goes to the role the delegation of authority names, and the requester can
   never approve their own action.
6. **Accountability.** Every decision is an audit row in a hash chain, and an
   OpenTelemetry span with the same id. Anchors under S3 Object Lock catch a rewritten
   tail.

All data in the repository is synthetic. Apache-2.0.
