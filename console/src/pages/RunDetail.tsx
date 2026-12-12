import type { Api, Me } from "../api";
import { usePoll } from "../hooks";
import { Decision, ErrorLine, Status, when } from "../ui";

export function RunDetail({ api, runId, me }: { api: Api; runId: string; me: Me }) {
  const run = usePoll(() => api.run(runId), 1500, [api, runId]);
  const audit = usePoll(() => api.audit(runId), 1500, [api, runId]);
  const r = run.data;
  const active = r && (r.status === "running" || r.status === "waiting_approval");
  const mine = r && r.on_behalf_of.toLowerCase() === me.email.toLowerCase();
  return (
    <>
      <a href="#/runs">← Runs</a>
      <ErrorLine error={run.error} />
      {r && (
        <section className="card">
          <h2>
            {r.agent} on {r.project} <Status value={r.status} />
          </h2>
          <p>{r.objective}</p>
          <p className="muted">
            For {r.on_behalf_of} · {r.model_calls} model calls · tokens {r.tokens_in}/{r.tokens_out} · $
            {r.spent_usd.toFixed(4)} of ${r.budget_usd.toFixed(2)}
            {r.workflow_id && <> · workflow {r.workflow_id}</>}
          </p>
          {r.result?.stop_reason === "anomaly" && (
            <p className="notice">
              Stopped by Interlock after repeated refused actions (anomaly-deny-burst). The agent&apos;s owner was
              notified; see the decisions below.
            </p>
          )}
          {r.status === "waiting_approval" && (
            <p className="notice">
              Waiting for an approver. {mine ? "You cannot approve actions taken for you." : ""}{" "}
              <a href="#/approvals">Open approvals</a>
            </p>
          )}
          {active && (mine || me.roles.includes("admin")) && (
            <button className="danger" onClick={() => void api.cancelRun(r.run_id).then(run.reload)}>
              Cancel run
            </button>
          )}
          {r.parent_run_id && (
            <p className="muted">
              Specialist of <a href={`#/run/${r.parent_run_id}`}>its coordinator run</a>. Tools:{" "}
              <span className="mono">{(r.scope_tools ?? []).join(", ")}</span>
            </p>
          )}
          {r.children.length > 0 && <Children api={api} ids={r.children} parentStatus={r.status} />}
          {r.result?.text && (
            <>
              <h3>Result</h3>
              <pre className="result">{r.result.text}</pre>
            </>
          )}
        </section>
      )}
      <section className="card">
        <h3>What Interlock decided</h3>
        <ErrorLine error={audit.error} />
        <table>
          <thead>
            <tr>
              <th>#</th>
              <th>Time</th>
              <th>Action</th>
              <th>Resource</th>
              <th>Decision</th>
              <th>Policies</th>
            </tr>
          </thead>
          <tbody>
            {[...(audit.data ?? [])]
              .sort((a, b) => a.seq - b.seq)
              .map((e) => (
                <tr key={e.seq}>
                  <td>{e.seq}</td>
                  <td>{when(e.occurred_at)}</td>
                  <td>{e.action}</td>
                  <td>{e.resource}</td>
                  <td>
                    <Decision value={e.decision} />
                  </td>
                  <td className="mono">{e.policy_ids.join(", ")}</td>
                </tr>
              ))}
          </tbody>
        </table>
      </section>
    </>
  );
}

function Children({ api, ids, parentStatus }: { api: Api; ids: string[]; parentStatus: string }) {
  // Reload when the coordinator's status changes, so a finished team never shows stale rows.
  const kids = usePoll(() => Promise.all(ids.map((id) => api.run(id))), 2000, [api, ids.join(","), parentStatus]);
  return (
    <>
      <h3>Specialists</h3>
      <p className="muted">Each is its own governed run: same person and project, narrower tools, own budget.</p>
      <table>
        <thead>
          <tr>
            <th>Agent</th>
            <th>Status</th>
            <th>Tools</th>
            <th>Spent</th>
          </tr>
        </thead>
        <tbody>
          {(kids.data ?? []).map((k) => (
            <tr key={k.run_id}>
              <td>
                <a href={`#/run/${k.run_id}`}>{k.agent}</a>
              </td>
              <td>
                <Status value={k.status} />
              </td>
              <td className="mono">{(k.scope_tools ?? []).join(", ")}</td>
              <td>${k.spent_usd.toFixed(4)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}
