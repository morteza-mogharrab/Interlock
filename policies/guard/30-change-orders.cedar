// Change orders move project money. Only people in project controls may have an agent
// submit one, and nothing above CAD 1,000,000 goes through an agent at all: that is a
// board decision, made by people in the cost system directly (ADR 0016).

@id("change-orders-require-project-controls")
forbid (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"changes/submit_change_order"
)
unless { context.user.disciplines.contains("project_controls") };

@id("change-orders-need-an-amount")
forbid (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"changes/submit_change_order"
)
unless { context has amount_cad && context.amount_cad > 0 };

@id("change-orders-over-1m-are-not-for-agents")
forbid (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"changes/submit_change_order"
)
when { context has amount_cad && context.amount_cad > 1000000 };
