// Email may only go to the company's own domain, whatever the agent was told to do.
// This is the control that stops the Project Aurora invoice injection (OWASP ASI01/ASI02).

@id("email-internal-recipients-only")
forbid (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"email/send_email"
)
unless {
  context has recipient_domain && context.recipient_domain == "aurora-energy.example"
};
