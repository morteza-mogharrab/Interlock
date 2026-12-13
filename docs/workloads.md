# Bringing a workload

A **workload** is everything a team brings to Interlock to put agents to work on their
own system:

- the projects it covers;
- the people involved and their roles;
- an MCP tool server for their system;
- the Cedar policies that govern it;
- the agents.

None of it needs a change to the runtime. The two workloads in `workloads/`, Bid
Intelligence and the coding-agent factory, were written this way. A test fails if any
runtime package ever mentions them, or if they import anything but the SDK.

## The layout

```
workloads/bid-intelligence/
  pyproject.toml           # its own package: a tool server and an agent
  workload.yaml            # what to register
  policies/guard.cedar     # its guard policies
  policies/approval.cedar  # who approves what
  src/interlock_workload_bids/
    server.py              # MCP tool server (bids-server)
    agent.py               # the agent, SDK only (bid-analyst)
    data/rfqs.json         # synthetic RFQ packages
```

## 1. Write the tool server

Any MCP server works. Interlock speaks MCP over streamable HTTP, and the server sits on a
network only the gateway can reach. Keep its tools narrow: the arguments your policies
need, such as a project, an amount or a path, should be explicit arguments.

Make writes idempotent. The gateway passes the run's idempotency key in `_meta`, and a
server that honours it can never record a recommendation, a merge or a payment twice. See
`recommend_award` in `workloads/bid-intelligence/src/interlock_workload_bids/server.py`.

## 2. Map arguments to context slots

Policies never see raw arguments. For each tool, say which argument fills which typed slot
(the full list is in [Concepts](concepts.md#context-slots-the-workload-contract)):

```yaml
tool_servers:
  bids:
    url: ${BIDS_URL:-http://bids:9201/mcp}
    tools:
      read_rfq:
        risk: read
        context:
          target_project: {from_arg: project, transform: upper}
      recommend_award:
        risk: write
        context:
          target_project: {from_arg: project, transform: upper}
          item: {from_arg: vendor_id, transform: upper}
          amount: {from_arg: amount, transform: int}
          currency: {from_arg: currency, transform: upper}
```

The control plane rejects a context map that names a slot or transform that does not
exist. A server's tools that the manifest leaves out are registered but disabled, so a
tool the server adds later cannot be used until someone lists it.

## 3. Write the policies

Write them against the slots you mapped. The [Policy cookbook](policy-cookbook.md) has the
patterns. Bid Intelligence needs three guards and two approval tiers:

- No debarred vendors.
- Every award states a vendor, an amount and the currency CAD.
- Only procurement people may have an agent recommend an award.
- The procurement lead approves up to CAD 1,000,000, and the project director approves
  above that.

## 4. Declare people and agents

```yaml
projects:
  - code: BID-2027
    name: Bid Intelligence, 2027 procurement (synthetic)

people:
  - email: procurement.lead@aurora-energy.example
    display_name: Procurement Lead (synthetic)
    roles: [approver, procurement_lead, viewer]
    projects: [BID-2027]
    disciplines: [procurement]

policies:
  - {name: guard/40-bids, kind: guard, file: policies/guard.cedar}
  - {name: approval/40-bids, kind: approval, file: policies/approval.cedar}

agents:
  - slug: bid-analyst
    display_name: Bid analyst
    owner: procurement.lead@aurora-energy.example
    sponsor: director@aurora-energy.example
    version:
      allowed_tools: [bids/list_rfqs, bids/read_rfq, bids/recommend_award]
      allowed_projects: [BID-2027]
      models: []
```

People are **merged**: applying a workload adds roles, projects and disciplines to people
who already exist, and never removes access someone has for another reason. In
production, people come from your identity provider and their email is the key.

## 5. Apply it

```bash
uv run interlock-admin apply workloads/bid-intelligence/workload.yaml \
  --control-plane http://localhost:8000 --token dev-admin
```

```
workload bid-intelligence: 6 changed, 0 same
  changed  project BID-2027
  changed  person procurement.lead@aurora-energy.example
  ...
```

`apply` uses only the public HTTP API, with an admin's credentials, so each change is
authenticated, validated and audited like any other. It is idempotent: a second run
reports everything as `same`.

- `${VAR}` and `${VAR:-default}` are expanded from the environment, for example to point
  `BIDS_URL` at the server's address in each environment. Nothing else is expanded.
- `--token` can come from `INTERLOCK_ADMIN_TOKEN` instead. In production, that is an
  admin's OIDC access token.
- `--approve-manifests` approves the tool manifests the gateway pinned. Use it when
  trust-on-first-use is off, as it is in production. Approving a manifest is a security
  decision, and the flag records it in the audit like an approval in the console.

## 6. Run it

```bash
uv run bid-analyst RFQ-2027-021 --token dev-pm
```

Approvals arrive in the console for the procurement lead. Every call, decision and
approval is in the run's page and the audit ledger.

## The second workload: a coding-agent factory

`workloads/coding-factory` is a different shape on the same contract:

- A `repo` tool server over a synthetic repository, with `list_files`, `read_file`,
  `propose_change` and `merge_change`.
- The coding agent also uses Interlock's own `code/run_python` sandbox to run the
  repository's tests before and after its fix.
- The `path` transform fills `item` with a normalised path. A guard forbids `.github/*`,
  `policies/*`, `CODEOWNERS`, `*.env` and `*.pem`, and refuses any path that leaves the
  repository.
- Every merge needs a `code_reviewer`, and never the person whose run proposed it.

## Checklist for a new workload

- [ ] Tool server on the tools network; writes are idempotent; no agent-facing secrets.
- [ ] Every tool has a risk and a context map; nothing a policy needs is buried in free
      text.
- [ ] Guards fail closed (`unless { context has ... }`), and approvals name a role.
- [ ] People have the disciplines your policies test.
- [ ] Agent versions list only the tools and projects they need.
- [ ] Red-team the agent: what happens when a document tells it to do something else?
