// Coding factory guard policies, written against the v1.0 context slots only.

// Agents never touch CI, policy, ownership or secrets files. The gateway normalises the
// path first, so "calcs/../.github/workflows/ci.yml" is seen as ".github/workflows/ci.yml".
@id("factory-protected-paths")
forbid (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource is Interlock::Tool
)
when {
  ["repo/propose_change", "repo/merge_change"].contains(resource.name) &&
  context has item &&
  (context.item like ".github/*" || context.item like "policies/*" ||
   context.item == "CODEOWNERS" || context.item like "*.env" || context.item like "*.pem")
};

// A path the gateway cannot normalise (for example one that leaves the repository) is
// refused rather than passed through.
@id("factory-changes-need-a-clean-path")
forbid (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource is Interlock::Tool
)
when { ["repo/propose_change", "repo/merge_change"].contains(resource.name) }
unless { context has item };

// Only software people may have an agent change code.
@id("factory-changes-require-software")
forbid (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource is Interlock::Tool
)
when { ["repo/propose_change", "repo/merge_change"].contains(resource.name) }
unless { context.user.disciplines.contains("software") };
