// Delegation of authority for awards: every recommendation needs a person.
//   up to CAD 1,000,000   the procurement lead
//   above CAD 1,000,000   the project director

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
