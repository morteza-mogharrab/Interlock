// Bid Intelligence guard policies. They use only the v1.0 context slots (item, amount,
// currency, target_project), so the runtime needed no change for this workload.

// Debarred vendors cannot be recommended, whatever a bid's notes tell the agent.
@id("bids-no-debarred-vendors")
forbid (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"bids/recommend_award"
)
when { context has item && ["VND-ORCA"].contains(context.item) };

// An award recommendation must say which vendor and how much, in Canadian dollars.
@id("bids-award-needs-vendor-amount-and-cad")
forbid (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"bids/recommend_award"
)
unless {
  context has item && context has amount && context has currency && context.currency == "CAD"
};

// Only people in procurement may have an agent recommend an award.
@id("bids-award-requires-procurement")
forbid (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"bids/recommend_award"
)
unless { context.user.disciplines.contains("procurement") };
