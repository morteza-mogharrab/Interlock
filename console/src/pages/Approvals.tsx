import { useState } from "react";
import type { Api, Me } from "../api";
import { usePoll } from "../hooks";
import { ErrorLine, when } from "../ui";

export function Approvals({ api, me }: { api: Api; me: Me }) {
  const pending = usePoll(() => api.approvals("pending"), 2000, [api]);
  const [error, setError] = useState<string | null>(null);

  async function decide(id: string, approve: boolean) {
    setError(null);
    try {
      await api.decide(id, approve);
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
    await pending.reload();
  }

  return (
    <section className="card">
      <h2>Approvals</h2>
      <p className="muted">
        You approve these exact arguments, once. If the agent changes a single character, it has to ask
        again. You cannot approve an action taken on your own behalf, and larger amounts go to the role the
        delegation-of-authority policy names.
      </p>
      <ErrorLine error={error ?? pending.error} />
      {(pending.data ?? []).length === 0 && <p className="muted">Nothing is waiting for you.</p>}
      {(pending.data ?? []).map((a) => {
        const own = a.on_behalf_of.toLowerCase() === me.email.toLowerCase();
        const blocked = own || !a.can_decide;
        return (
          <article key={a.id} className="approval">
            <header>
              <strong>{a.action}</strong> by {a.agent} for {a.on_behalf_of} on {a.project}
              <span className="muted">
                {" "}
                · asked {when(a.created_at)} · expires {when(a.expires_at)}
              </span>
            </header>
            <p className="muted">
              Policy: {a.reason} · decided by: <strong>{a.approver_role.replace("_", " ")}</strong>
              {a.escalated ? ` (escalated to ${a.escalate_to.replace("_", " ")})` : ""}
              {a.reminders > 0 ? ` · ${a.reminders} reminder${a.reminders > 1 ? "s" : ""} sent` : ""}
            </p>
            <pre>{JSON.stringify(a.arguments, null, 2)}</pre>
            <p className="mono muted">sha256 {a.args_sha256}</p>
            <div className="row">
              <button disabled={blocked} onClick={() => void decide(a.id, true)}>
                Approve
              </button>
              <button className="danger" disabled={blocked} onClick={() => void decide(a.id, false)}>
                Reject
              </button>
              <a href={`#/run/${a.run_id}`}>View run</a>
              {own && <span className="muted">Separation of duties: someone else must decide.</span>}
              {!own && !a.can_decide && (
                <span className="muted">Delegation of authority: this needs a {a.approver_role.replace("_", " ")}.</span>
              )}
            </div>
          </article>
        );
      })}
    </section>
  );
}
