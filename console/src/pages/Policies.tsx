import { useState } from "react";
import type { Api, Me, Simulation } from "../api";
import { usePoll } from "../hooks";
import { Decision, ErrorLine } from "../ui";

const DEFAULT_ARGS = JSON.stringify(
  { project: "AURORA", cost_code: "2100", amount_cad: 186000, description: "MOC-007 pipe rack" },
  null,
  2,
);

export function Policies({ api, me }: { api: Api; me: Me }) {
  const policies = usePoll(() => api.policies(), 0, [api]);
  const isAdmin = me.roles.includes("admin");
  const canSimulate = isAdmin || me.roles.includes("approver");

  const [name, setName] = useState("");
  const [kind, setKind] = useState("guard");
  const [cedar, setCedar] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);

  const [agent, setAgent] = useState("project-analyst");
  const [user, setUser] = useState("pm.aurora@aurora-energy.example");
  const [project, setProject] = useState("AURORA");
  const [tool, setTool] = useState("changes/submit_change_order");
  const [args, setArgs] = useState(DEFAULT_ARGS);
  const [sim, setSim] = useState<Simulation | null>(null);

  function edit(p: { name: string; kind: string; cedar: string }) {
    setName(p.name);
    setKind(p.kind);
    setCedar(p.cedar);
    setSim(null);
    setSaved(null);
  }

  async function simulate() {
    setError(null);
    try {
      const changes = name ? { [name]: { kind, cedar } } : {};
      setSim(
        await api.simulate({
          agent_slug: agent,
          user_email: user,
          project,
          tool,
          arguments: JSON.parse(args) as Record<string, unknown>,
          changes,
        }),
      );
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  async function save() {
    setError(null);
    try {
      const p = await api.putPolicy(name, kind, cedar);
      setSaved(`Saved ${p.name} v${p.version}. The gateway picks it up within seconds.`);
      await policies.reload();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
  }

  return (
    <>
      <section className="card">
        <h2>Policies</h2>
        <p className="muted">
          Cedar policies in force. Guard policies decide allow or deny; approval policies send a call to a
          person, and their <span className="mono">@approver_role</span> annotation says who
          (delegation of authority). Every change is validated as a whole set and audited.
        </p>
        <ErrorLine error={policies.error} />
        {(policies.data ?? []).map((p) => (
          <details key={p.name}>
            <summary>
              <span className="mono">{p.name}</span> v{p.version} · {p.kind} · by {p.author}
              {canSimulate && (
                <button className="link" onClick={() => edit(p)}>
                  Edit and simulate
                </button>
              )}
            </summary>
            <pre>{p.cedar}</pre>
          </details>
        ))}
      </section>
      {canSimulate && (
        <section className="card">
          <h3>Editor and simulator</h3>
          <p className="muted">
            Try a change against a concrete call before saving it. Nothing is saved until an admin presses
            Save. An empty policy text retires that policy.
          </p>
          <div className="row">
            <label>
              Name
              <input value={name} onChange={(e) => setName(e.target.value)} placeholder="approval/20-my-rule" />
            </label>
            <label>
              Kind
              <select value={kind} onChange={(e) => setKind(e.target.value)}>
                <option>guard</option>
                <option>approval</option>
              </select>
            </label>
          </div>
          <label>
            Cedar
            <textarea className="mono" rows={12} value={cedar} onChange={(e) => setCedar(e.target.value)} />
          </label>
          <h4>Call to test</h4>
          <div className="row">
            <label>
              Agent
              <input value={agent} onChange={(e) => setAgent(e.target.value)} />
            </label>
            <label>
              On behalf of
              <input value={user} onChange={(e) => setUser(e.target.value)} />
            </label>
            <label>
              Project
              <input value={project} onChange={(e) => setProject(e.target.value)} />
            </label>
            <label>
              Tool
              <input value={tool} onChange={(e) => setTool(e.target.value)} />
            </label>
          </div>
          <label>
            Arguments (JSON)
            <textarea className="mono" rows={6} value={args} onChange={(e) => setArgs(e.target.value)} />
          </label>
          <ErrorLine error={error} />
          {saved && <p className="notice">{saved}</p>}
          <div className="row">
            <button onClick={() => void simulate()}>Simulate</button>
            {isAdmin && name && (
              <button className="danger" onClick={() => void save()}>
                Save
              </button>
            )}
          </div>
          {sim && (
            <table>
              <thead>
                <tr>
                  <th></th>
                  <th>Decision</th>
                  <th>Who approves</th>
                  <th>Policies</th>
                </tr>
              </thead>
              <tbody>
                {(["current", "proposed"] as const).map((k) => (
                  <tr key={k}>
                    <td>{k}</td>
                    <td>
                      <Decision value={sim[k].decision} />
                    </td>
                    <td>{sim[k].approver_role ?? ""}</td>
                    <td className="mono">{sim[k].policy_ids.join(", ")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {sim && <p className="muted">{sim.changed ? "This change alters the decision." : "No change to the decision."}</p>}
        </section>
      )}
    </>
  );
}
