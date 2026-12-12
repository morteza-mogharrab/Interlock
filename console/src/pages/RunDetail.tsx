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
