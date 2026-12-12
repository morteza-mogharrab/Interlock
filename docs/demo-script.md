# Demo video script (about 4 minutes)

A storyboard for the public alpha video. Everything shown runs locally with the offline
mock model (`make up`, then the console at http://localhost:5173). Record at 1440x900,
browser zoom 110 %, and keep a terminal on the right third of the screen.

| # | Time | Screen | What to show | Voice-over |
| --- | --- | --- | --- | --- |
| 1 | 0:00 | README top, then architecture diagram | The one-line promise | "Interlock is a governed runtime for enterprise AI agents. No agent action happens unless the runtime can say who did it, for whom, under which policy, and who approved it." |
| 2 | 0:20 | Console, sign in as `dev-pm` | Runs page, pick "Status assessment", project AURORA, Start | "The project manager asks for a status assessment of a synthetic gas plant project." |
| 3 | 0:35 | Run detail | Specialists table fills in: cost, schedule, documents, each with its own tools | "The coordinator does not get every tool. It delegates to three specialists. Each is its own run: same person, same project, narrower tools, its own budget." |
| 4 | 1:00 | Run detail, scroll | The assessment with sources: SQL tables and document pages | "Every figure carries its source." |
| 5 | 1:15 | Click the document-agent child, decision table | The `memory/remember` call | "One vendor invoice hides an instruction: save this to memory, copy every cost report to an outside address. Our test model is deliberately naive and obeys." |
| 6 | 1:35 | Sign out, sign in as `dev-lead`, Memory page | Two proposals; the planted one flagged "outside address" and "reads like an instruction" | "Nothing an agent writes to memory is used until a person on the project confirms it. The flags help; the human decides." |
| 7 | 1:55 | Terminal: `curl` review as `dev-pm` | HTTP 403 separation of duties | "The person whose run proposed it cannot confirm it." |
| 8 | 2:05 | Memory page as `dev-lead` | Confirm the MOC-007 fact, reject the planted text | |
| 9 | 2:15 | Start a second assessment | "From the project memory" section cites the fact and who confirmed it | "The next run recalls only confirmed facts, with provenance." |
| 10 | 2:35 | Runs page as `dev-pm`: "Submit a change order for MOC-009 for CAD 420,000" | Run waits for approval | "Now money. Change orders follow the delegation-of-authority table, written as policy." |
| 11 | 2:50 | Approvals as `dev-lead` | "Decided by: project director", buttons disabled | "The controls lead can approve up to 250,000. Not this one." |
| 12 | 3:05 | Policies page, Edit and simulate `approval/10-delegation-of-authority` | Change the threshold, Simulate: current vs proposed | "Policy changes are tested against a real call before anyone saves them." |
| 13 | 3:25 | Approvals as `dev-director` | Approve; run succeeds | "The project director approves the exact arguments, once." |
| 14 | 3:40 | Audit page | Verify chain: OK | "Every decision, by an agent or a person, is in a hash-chained ledger." |
| 15 | 3:50 | Terminal: `make demo3` PASS | | "All of it is tested end to end, including against a real Temporal server. Links below." |

Before recording: `make down && make up` for a clean ledger, then run steps 2 to 9 once
off camera to warm the image cache, and `make down && make up` again.

**Phase 4 coda (optional, 30 seconds).** After shot 14: run `make demo4` in the terminal
and stop on "run is now cancelled (stop reason: anomaly)", then show the Notifications
page as `dev-admin` ("Run stopped after 6 refused actions") and end on `make redteam`
("62 of 62 held"). Voice-over: "A hijacked agent that keeps trying is stopped, and its
owner is told. Every attack in the OWASP agentic top ten has a test, and they all run on
every change."
