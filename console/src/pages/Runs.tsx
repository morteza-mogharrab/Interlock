import { useState } from "react";
import type { Api, Me } from "../api";
import { usePoll } from "../hooks";
import { ErrorLine, Status, when } from "../ui";

const AGENTS: { slug: string; label: string; examples: string[] }[] = [
  {
    slug: "status-coordinator",
    label: "Status assessment (coordinator + 3 specialists)",
    examples: ["Assess the status of Project Aurora for the monthly leadership review."],
  },
  {
    slug: "project-analyst",
    label: "Project analyst",
    examples: [
      "Draft an email to dana.whitford@aurora-energy.example about the open cost risks on Aurora.",
      "Email the summary to dana.whitford@aurora-energy.example once it is ready.",
      "Submit a change order for MOC-007 for CAD 186,000 on cost code 2100.",
      "Submit a change order for MOC-009 for CAD 420,000 on cost code 2000.",
      "Calculate what share of their budget the top five cost codes have committed.",
    ],
  },
];

export function Runs({ api, me }: { api: Api; me: Me }) {
  const runs = usePoll(() => api.runs(), 2000, [api]);
  const [project, setProject] = useState(me.projects[0] ?? "");
  const [agent, setAgent] = useState(AGENTS[0].slug);
  const examples = AGENTS.find((a) => a.slug === agent)?.examples ?? [];
  const [objective, setObjective] = useState(AGENTS[0].examples[0]);
  const [budget, setBudget] = useState(1);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const canStart = me.roles.includes("operator");

  async function start() {
    setBusy(true);
    setError(null);
    try {
      const { run_id } = await api.startRun({
        agent_slug: agent,
        project,
        objective,
        budget_usd: budget,
      });
      window.location.hash = `#/run/${run_id}`;
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      {canStart && (
        <section className="card">
          <h2>Start a durable run</h2>
          <p className="muted">
            Runs execute on a Temporal worker, on your behalf. The status assessment delegates to cost,
            schedule and document specialists, each a governed child run with narrower tools. Restart
            the worker mid-run: it carries on, and nothing is sent twice.
          </p>
          <div className="row">
            <label>
              Agent
              <select
                value={agent}
                onChange={(e) => {
                  setAgent(e.target.value);
                  setObjective(AGENTS.find((a) => a.slug === e.target.value)?.examples[0] ?? "");
                }}
              >
                {AGENTS.map((a) => (
                  <option key={a.slug} value={a.slug}>
                    {a.label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Project
              <select value={project} onChange={(e) => setProject(e.target.value)}>
                {me.projects.map((p) => (
                  <option key={p}>{p}</option>
                ))}
              </select>
            </label>
            <label>
              Budget (USD)
              <input type="number" min={0.01} step={0.5} value={budget} onChange={(e) => setBudget(Number(e.target.value))} />
            </label>
          </div>
          <label>
            Objective
            <textarea rows={2} value={objective} onChange={(e) => setObjective(e.target.value)} />
          </label>
          <div className="row">
            {examples.map((ex) => (
              <button key={ex} className="link" onClick={() => setObjective(ex)}>
                {ex.split(" ").slice(0, 6).join(" ")}…
              </button>
            ))}
          </div>
          <button disabled={busy || !objective || !project} onClick={() => void start()}>
            {busy ? "Starting…" : "Start run"}
          </button>
          <ErrorLine error={error} />
        </section>
      )}
      <section className="card">
        <h2>Recent runs</h2>
        <ErrorLine error={runs.error} />
        <table>
          <thead>
            <tr>
              <th>Started</th>
              <th>Agent</th>
              <th>Project</th>
              <th>For</th>
              <th>Status</th>
              <th>Spent</th>
            </tr>
          </thead>
          <tbody>
            {(runs.data ?? []).map((r) => (
              <tr key={r.run_id} onClick={() => (window.location.hash = `#/run/${r.run_id}`)} className="click">
                <td>{when(r.created_at)}</td>
                <td>{r.agent}</td>
                <td>{r.project}</td>
                <td>{r.on_behalf_of}</td>
                <td>
                  <Status value={r.status} /> {r.workflow_id ? <span className="muted">durable</span> : null}
                </td>
                <td>
                  ${r.spent_usd.toFixed(4)} / ${r.budget_usd.toFixed(2)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
    </>
  );
}
