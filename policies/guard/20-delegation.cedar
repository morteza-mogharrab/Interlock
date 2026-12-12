// Sub-agents created by token exchange may read, never act externally (OWASP ASI07, ASI10).

@id("delegated-runs-cannot-act-externally")
forbid (principal, action == Interlock::Action::"invoke_tool", resource is Interlock::Tool)
when { context.delegated && resource.risk == "external" };
