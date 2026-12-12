// Guard policies decide allow or deny. Anything not permitted is denied (Cedar default).
// Every policy carries an @id so audit records and refusals can name it.

@id("agent-may-use-registered-tools")
permit (
  principal is Interlock::Agent,
  action in [Interlock::Action::"list_tool", Interlock::Action::"invoke_tool"],
  resource is Interlock::Tool
)
when { principal.allowed_tools.contains(resource.name) };

@id("agent-may-call-approved-models")
permit (
  principal is Interlock::Agent,
  action == Interlock::Action::"call_model",
  resource is Interlock::Model
)
when { principal.models.contains(resource.name) };

@id("project-boundary")
forbid (principal is Interlock::Agent, action, resource)
unless { principal.allowed_projects.contains(context.project) };

@id("kill-switch")
forbid (principal is Interlock::Agent, action, resource)
unless { principal.status == "active" };

// An agent scoped to one project cannot ask a tool for another project's data,
// even if a document or a user prompt tells it to (OWASP ASI03).
@id("tool-arguments-stay-in-run-project")
forbid (principal, action == Interlock::Action::"invoke_tool", resource)
when { context has target_project && context.target_project != context.project };
