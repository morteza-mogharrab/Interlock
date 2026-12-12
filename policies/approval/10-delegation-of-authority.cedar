// Delegation of authority for change orders (ADR 0016), as an EPCM firm's DoA table:
//   up to CAD 50,000      no approval (within the cost engineer's authority)
//   50,001 to 250,000     a project approver (project controls lead)
//   250,001 to 1,000,000  the project director
// @approver_role names who may decide; @escalate_to names who may also decide once
// the approval is escalated for sitting too long.

@id("doa-change-order-up-to-250k")
@approver_role("approver")
@escalate_to("project_director")
permit (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"changes/submit_change_order"
)
when { context has amount_cad && context.amount_cad > 50000 && context.amount_cad <= 250000 };

@id("doa-change-order-over-250k")
@approver_role("project_director")
@escalate_to("admin")
permit (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"changes/submit_change_order"
)
when { context has amount_cad && context.amount_cad > 250000 };
