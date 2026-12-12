import type { Api } from "../api";
import { usePoll } from "../hooks";
import { ErrorLine } from "../ui";

export function Policies({ api }: { api: Api }) {
  const policies = usePoll(() => api.policies(), 0, [api]);
  return (
    <section className="card">
      <h2>Policies</h2>
      <p className="muted">
        Cedar policies in force. Admins change them through the API; every change is validated as a whole
        set and written to the audit ledger. The editor and simulator arrive in Phase 3.
      </p>
      <ErrorLine error={policies.error} />
      {(policies.data ?? []).map((p) => (
        <details key={p.name}>
          <summary>
            <span className="mono">{p.name}</span> v{p.version} · {p.kind} · by {p.author}
          </summary>
          <pre>{p.cedar}</pre>
        </details>
      ))}
    </section>
  );
}
