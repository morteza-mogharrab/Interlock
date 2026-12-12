// Approval policies run only after the guard set allows a call.
// A matching permit here means "allowed, but only after a human approves" (ADR 0004).

@id("approve-outbound-email")
permit (
  principal,
  action == AgentOS::Action::"invoke_tool",
  resource == AgentOS::Tool::"email/send_email"
);

@id("approve-commitments-over-50k")
permit (principal, action == AgentOS::Action::"invoke_tool", resource)
when { context has amount_usd && context.amount_usd > 50000 };
