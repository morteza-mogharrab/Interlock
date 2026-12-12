import type { Api } from "../api";
import { usePoll } from "../hooks";
import { ErrorLine, when } from "../ui";

const LABEL: Record<string, string> = {
  "approval/requested": "Approval needed",
  "approval/remind": "Reminder",
  "approval/escalate": "Escalated",
  "run/auto-stop": "Run stopped",
  "agent/anomaly": "Agent flagged",
};

export function Notifications({ api }: { api: Api }) {
  const notes = usePoll(() => api.notifications(), 5000, [api]);
  return (
    <section className="card">
      <h2>Notifications</h2>
      <p className="muted">
        What Interlock told people: approval requests go only to the roles that may decide, reminders and
        escalations follow the delegation of authority, and agent owners hear when a run was stopped for
        repeated refusals. Notifications never carry tool arguments.
      </p>
      <ErrorLine error={notes.error} />
      {(notes.data ?? []).length === 0 && <p className="muted">Nothing yet.</p>}
      <table>
        <thead>
          <tr>
            <th>When</th>
            <th>What</th>
            <th>To</th>
            <th>Subject</th>
          </tr>
        </thead>
        <tbody>
          {(notes.data ?? []).map((n) => (
            <tr key={n.id}>
              <td>{when(n.at)}</td>
              <td>{LABEL[n.kind] ?? n.kind}</td>
              <td>{n.to.join(", ")}</td>
              <td>
                <a href={n.link.slice(n.link.indexOf("#"))}>{n.subject}</a>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
