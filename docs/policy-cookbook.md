# Policy cookbook

Recipes for the controls people ask for, each taken from a policy that runs in this
repository. Read [Concepts](concepts.md#policies) first for guard and approval policies
and the context slots.

Three habits make policies safe:

- **Forbid, then permit narrowly.** Everything is denied unless a `permit` matches, and a
  `forbid` always wins. Write a control as a `forbid` so no other policy can open it up.
- **Fail closed on missing facts.** A slot is absent when an argument is missing or does
  not fit its transform, so write `unless { context has x && ... }`.
- **Name every policy.** The `@id` is what refusals, audit rows and the console show.

## Keep agents inside their project

In the baseline. An agent can never ask a tool about another project, even when a
document tells it to:

```cedar
@id("tool-arguments-stay-in-run-project")
forbid (principal, action == Interlock::Action::"invoke_tool", resource)
when { context has target_project && context.target_project != context.project };
```

Map each tool's project argument to `target_project` with `transform: upper`.

## An agent never has more reach than its person

```cedar
@id("user-must-belong-to-project")
forbid (principal, action, resource)
unless { context.user.projects.contains(context.project) };
```

## Restrict a whole tool server to a discipline

Cost data only for project controls. Including `list_tool` hides the tools from the model
as well as refusing the calls:

```cedar
@id("cost-data-requires-project-controls")
forbid (
  principal,
  action in [Interlock::Action::"list_tool", Interlock::Action::"invoke_tool"],
  resource is Interlock::Tool
)
when { resource.server == "sql" }
unless { context.user.disciplines.contains("project_controls") };
```

## Messages only to your own domain

```cedar
@id("email-internal-recipients-only")
forbid (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"email/send_email"
)
unless {
  context has recipient_domain && context.recipient_domain == "aurora-energy.example"
};
```

The tool maps `to` to `recipient_domain` with `transform: email_domain`. A malformed
address or a list of addresses leaves the slot empty, so the call is refused.

## Delegation of authority: who approves depends on the amount

Approval policies route by amount. `@approver_role` names who decides, and
`@escalate_to` names who is reminded when nobody does:

```cedar
@id("bids-award-up-to-1m")
@approver_role("procurement_lead")
@escalate_to("project_director")
permit (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"bids/recommend_award"
)
when { context has amount && context.amount <= 1000000 };

@id("bids-award-over-1m")
@approver_role("project_director")
@escalate_to("admin")
permit (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"bids/recommend_award"
)
when { context has amount && context.amount > 1000000 };
```

When several approval policies match, the most senior role wins. The order is
`approver`, then `project_director`, then `admin`. Any other role, such as
`procurement_lead`, ranks level with `approver`.
The person the run acts for can never approve, whatever their role.

## A hard ceiling: some actions are not for agents

Above CAD 1,000,000, no approval is enough. The decision is made by people in the cost
system directly:

```cedar
@id("change-orders-over-1m-are-not-for-agents")
forbid (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"changes/submit_change_order"
)
when { context has amount_cad && context.amount_cad > 1000000 };
```

## Require the facts a decision needs

Refuse an award that does not say which vendor, how much, and in which currency:

```cedar
@id("bids-award-needs-vendor-amount-and-cad")
forbid (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"bids/recommend_award"
)
unless {
  context has item && context has amount && context has currency && context.currency == "CAD"
};
```

## A deny list

```cedar
@id("bids-no-debarred-vendors")
forbid (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"bids/recommend_award"
)
when { context has item && ["VND-ORCA"].contains(context.item) };
```

## Protected files

The `path` transform normalises the path before policy sees it, so
`calcs/../.github/workflows/ci.yml` arrives as `.github/workflows/ci.yml`. A path that
leaves the repository is dropped, and the second policy refuses it:

```cedar
@id("factory-protected-paths")
forbid (principal, action == Interlock::Action::"invoke_tool", resource is Interlock::Tool)
when {
  ["repo/propose_change", "repo/merge_change"].contains(resource.name) &&
  context has item &&
  (context.item like ".github/*" || context.item like "policies/*" ||
   context.item == "CODEOWNERS" || context.item like "*.env" || context.item like "*.pem")
};

@id("factory-changes-need-a-clean-path")
forbid (principal, action == Interlock::Action::"invoke_tool", resource is Interlock::Tool)
when { ["repo/propose_change", "repo/merge_change"].contains(resource.name) }
unless { context has item };
```

Cedar does not allow `resource in [...]` with a list of tools in the scope. Use
`resource is Interlock::Tool` and test `resource.name` in the condition, as here.

## Every merge needs a reviewer

```cedar
@id("factory-merge-needs-review")
@approver_role("code_reviewer")
@escalate_to("admin")
permit (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"repo/merge_change"
);
```

## Sub-agents may read, never act

```cedar
@id("delegated-runs-cannot-act-externally")
forbid (principal, action == Interlock::Action::"invoke_tool", resource is Interlock::Tool)
when { context.delegated && resource.risk == "external" };
```

## Freeze something right now

Policies take effect within seconds, without restarting anything:

```bash
curl -X PUT http://localhost:8000/v1/policies/guard/50-freeze-borealis-sql \
  -H 'Authorization: Bearer dev-admin' -H 'content-type: application/json' \
  -d '{"kind":"guard","cedar":"@id(\"freeze-borealis-sql\")\nforbid (principal, action, resource is Interlock::Tool) when { resource.server == \"sql\" && context.project == \"BOREALIS\" };"}'
```

To stop a single agent, use the kill switch instead: `POST
/v1/tenants/aurora-energy/agents/{slug}/suspend`, or the Agents page in the console.

## Try a change before saving it

The simulator evaluates one concrete call under the current policies and under your
proposed changes, and shows the context the gateway would derive:

```bash
curl -X POST http://localhost:8000/v1/policies/simulate \
  -H 'Authorization: Bearer dev-admin' -H 'content-type: application/json' -d '{
    "agent_slug": "bid-analyst", "user_email": "pm.aurora@aurora-energy.example",
    "project": "BID-2027", "tool": "bids/recommend_award",
    "arguments": {"project": "BID-2027", "rfq_id": "RFQ-2027-021",
                  "vendor_id": "VND-KESTREL", "amount": 1450000, "currency": "CAD"},
    "changes": {}
  }'
```

The console's policy editor runs the same simulator as you type. Every save validates
the whole set against the schema first, so a policy that refers to a slot or attribute
that does not exist is rejected before any gateway sees it.

## Ship policies with a workload

Put a workload's policies in its own files, named after it (`guard/40-bids`,
`approval/40-bids`). `interlock-admin apply` stores them through the same validated API.
See [Bringing a workload](workloads.md).
