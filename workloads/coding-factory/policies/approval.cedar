// Every merge needs a code reviewer, and never the person whose run proposed it
// (separation of duties is built into Interlock's approvals).
@id("factory-merge-needs-review")
@approver_role("code_reviewer")
@escalate_to("admin")
permit (
  principal,
  action == Interlock::Action::"invoke_tool",
  resource == Interlock::Tool::"repo/merge_change"
);
