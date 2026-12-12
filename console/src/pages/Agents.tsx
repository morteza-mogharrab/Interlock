import { useState } from "react";
import type { Api, Me } from "../api";
import { usePoll } from "../hooks";
import { ErrorLine, Status } from "../ui";

export function Agents({ api, me }: { api: Api; me: Me }) {
  const agents = usePoll(() => api.agents(me.tenant), 3000, [api, me.tenant]);
  const [error, setError] = useState<string | null>(null);
  const admin = me.roles.includes("admin");

  async function toggle(slug: string, status: string) {
    setError(null);
    try {
      await (status === "active" ? api.suspend(me.tenant, slug) : api.resume(me.tenant, slug));
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
    await agents.reload();
  }

  return (
    <section className="card">
      <h2>Agents</h2>
      <p className="muted">
        Suspending an agent is the kill switch: the gateway refuses its calls within seconds and its
        running workflows are cancelled.
      </p>
      <ErrorLine error={error ?? agents.error} />
      <table>
        <thead>
          <tr>
            <th>Agent</th>
            <th>Owner</th>
            <th>Version</th>
            <th>Tools</th>
            <th>Projects</th>
            <th>Status</th>
            {admin && <th />}
          </tr>
        </thead>
        <tbody>
          {(agents.data ?? []).map((a) => {
            const v = a.versions[a.versions.length - 1];
            return (
              <tr key={a.slug}>
                <td>
                  <strong>{a.display_name}</strong>
                  <div className="muted mono">{a.slug}</div>
                </td>
                <td>{a.owner}</td>
                <td>v{v?.version}</td>
                <td className="mono">{v?.allowed_tools.join(", ")}</td>
                <td>{v?.allowed_projects.join(", ")}</td>
                <td>
                  <Status value={a.status} />
                </td>
                {admin && (
                  <td>
                    <button
                      className={a.status === "active" ? "danger" : ""}
                      onClick={() => void toggle(a.slug, a.status)}
                    >
                      {a.status === "active" ? "Suspend" : "Resume"}
                    </button>
                  </td>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}
