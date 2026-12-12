// An agent never has more reach than the human it acts for (OWASP ASI03, confused deputy).

@id("user-must-be-active")
forbid (principal, action, resource)
unless { context.user.active };

@id("user-must-belong-to-project")
forbid (principal, action, resource)
unless { context.user.projects.contains(context.project) };

// Cost and commitment data is restricted to project controls staff. The same agent sees
// the sql tools for a cost engineer and does not see them for a field engineer.
@id("cost-data-requires-project-controls")
forbid (
  principal,
  action in [Interlock::Action::"list_tool", Interlock::Action::"invoke_tool"],
  resource is Interlock::Tool
)
when { resource.server == "sql" }
unless { context.user.disciplines.contains("project_controls") };
