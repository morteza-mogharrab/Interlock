import { useState } from "react";
import type { Api, Verify } from "../api";
import { usePoll } from "../hooks";
import { Decision, ErrorLine, when } from "../ui";

export function AuditLog({ api }: { api: Api }) {
  const events = usePoll(() => api.audit(), 3000, [api]);
  const [verify, setVerify] = useState<Verify | null>(null);
  const [filter, setFilter] = useState("");
  const rows = (events.data ?? []).filter((e) =>
    filter ? `${e.action} ${e.resource} ${e.decision} ${e.agent} ${e.policy_ids}`.includes(filter) : true,
  );
  return (
    <section className="card">
      <h2>Audit ledger</h2>
      <div className="row">
        <button onClick={() => void api.verify().then(setVerify)}>Verify hash chain</button>
        {verify && (
          <span className={verify.ok ? "ok" : "error"}>
            {verify.ok
              ? `Intact: ${verify.checked} events checked.`
              : `Broken at #${verify.first_bad_seq}: ${verify.reason}`}
          </span>
        )}
        <input placeholder="Filter" value={filter} onChange={(e) => setFilter(e.target.value)} />
      </div>
      <ErrorLine error={events.error} />
      <table>
        <thead>
          <tr>
            <th>#</th>
            <th>Time</th>
            <th>Who</th>
            <th>For</th>
            <th>Action</th>
            <th>Resource</th>
            <th>Decision</th>
            <th>Policies</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((e) => (
            <tr key={e.seq}>
              <td>{e.seq}</td>
              <td>{when(e.occurred_at)}</td>
              <td>{e.agent}</td>
              <td>{e.on_behalf_of}</td>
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
  );
}
