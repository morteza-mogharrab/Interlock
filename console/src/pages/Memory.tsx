import { useState } from "react";
import type { Api, Me } from "../api";
import { usePoll } from "../hooks";
import { ErrorLine, when } from "../ui";

const FLAG_HELP: Record<string, string> = {
  "external-address": "mentions an address outside the company",
  link: "contains a link",
  "instruction-like": "reads like an instruction, not a fact",
  "secret-like": "mentions a password, key or bank detail",
};

export function Memory({ api, me }: { api: Api; me: Me }) {
  const [state, setState] = useState("quarantined");
  const items = usePoll(() => api.memories(state), 3000, [api, state]);
  const [error, setError] = useState<string | null>(null);
  const [project, setProject] = useState(me.projects[0] ?? "");
  const [content, setContent] = useState("");
  const [source, setSource] = useState("");
  const isApprover = me.roles.includes("approver") || me.roles.includes("admin");

  async function act(fn: () => Promise<unknown>) {
    setError(null);
    try {
      await fn();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    }
    await items.reload();
  }

  return (
    <>
      <section className="card">
        <h2>Project memory</h2>
        <p className="muted">
          Agents can propose facts to remember, but nothing they propose is recalled by any run until a
          person on the project confirms it. Text planted in a document cannot become a lasting
          instruction this way. You cannot confirm a memory that came from your own run.
        </p>
        <div className="row">
          {["quarantined", "active", "rejected"].map((s) => (
            <button key={s} className={s === state ? "" : "link"} onClick={() => setState(s)}>
              {s === "quarantined" ? "Waiting for review" : s}
            </button>
          ))}
        </div>
        <ErrorLine error={error ?? items.error} />
        {(items.data ?? []).length === 0 && <p className="muted">Nothing here.</p>}
        {(items.data ?? []).map((m) => (
          <article key={m.id} className="approval">
            <header>
              <strong>{m.project}</strong> · {m.scope} · from {m.author}
              <span className="muted"> · {when(m.created_at)}</span>
            </header>
            <blockquote>{m.content}</blockquote>
            <p className="muted">
              Source: <span className="mono">{m.source_ref || "none"}</span>
              {m.source_run_id && (
                <>
                  {" "}
                  · <a href={`#/run/${m.source_run_id}`}>proposing run</a>
                </>
              )}
              {m.reviewed_by && (
                <>
                  {" "}
                  · reviewed by {m.reviewed_by} {when(m.reviewed_at)}
                </>
              )}
            </p>
            {m.flags.length > 0 && (
              <p className="notice">
                Look twice: {m.flags.map((f) => FLAG_HELP[f] ?? f).join("; ")}.
              </p>
            )}
            {m.state === "quarantined" && isApprover && (
              <div className="row">
                <button onClick={() => void act(() => api.reviewMemory(m.id, true))}>Confirm</button>
                <button className="danger" onClick={() => void act(() => api.reviewMemory(m.id, false))}>
                  Reject
                </button>
              </div>
            )}
          </article>
        ))}
      </section>
      {isApprover && (
        <section className="card">
          <h3>Add a fact yourself</h3>
          <p className="muted">Facts you add are active at once and recorded in the audit ledger.</p>
          <div className="row">
            <label>
              Project
              <select value={project} onChange={(e) => setProject(e.target.value)}>
                {me.projects.map((p) => (
                  <option key={p}>{p}</option>
                ))}
              </select>
            </label>
            <label>
              Source
              <input value={source} onChange={(e) => setSource(e.target.value)} placeholder="e.g. kickoff minutes" />
            </label>
          </div>
          <label>
            Fact
            <textarea rows={2} value={content} onChange={(e) => setContent(e.target.value)} />
          </label>
          <button
            disabled={!content.trim()}
            onClick={() =>
              void act(async () => {
                await api.addMemory(project, content, source);
                setContent("");
              })
            }
          >
            Add
          </button>
        </section>
      )}
    </>
  );
}
