import { useEffect, useMemo, useState } from "react";
import { api, type Me } from "./api";
import { currentSession, oidc, signOut, devKeySession, type Session } from "./auth";
import { Agents } from "./pages/Agents";
import { Approvals } from "./pages/Approvals";
import { Memory } from "./pages/Memory";
import { Notifications } from "./pages/Notifications";
import { AuditLog } from "./pages/AuditLog";
import { Policies } from "./pages/Policies";
import { RunDetail } from "./pages/RunDetail";
import { Runs } from "./pages/Runs";

type Route = { page: "runs" | "run" | "approvals" | "memory" | "notifications" | "audit" | "agents" | "policies"; id?: string };

function parse(hash: string): Route {
  const [page, id] = hash.replace(/^#\/?/, "").split("/");
  if (page === "run" && id) return { page: "run", id };
  if (["approvals", "memory", "notifications", "audit", "agents", "policies"].includes(page)) return { page: page as Route["page"] };
  return { page: "runs" };
}

export function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [me, setMe] = useState<Me | null>(null);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [route, setRoute] = useState<Route>(parse(window.location.hash));

  useEffect(() => {
    currentSession()
      .then(setSession)
      .catch((e) => setError(String(e)))
      .finally(() => setReady(true));
    const onHash = () => setRoute(parse(window.location.hash));
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  const client = useMemo(() => (session ? api(session.token) : null), [session]);

  useEffect(() => {
    if (!client) return;
    client
      .me()
      .then(setMe)
      .catch((e) => {
        setError(`Sign-in was not accepted: ${e.message}`);
        setSession(null);
      });
  }, [client]);

  if (!ready) return <p className="muted pad">Loading…</p>;
  if (!session || !client) return <SignIn error={error} onDevKey={(k) => setSession(devKeySession(k))} />;
  if (!me) return <p className="muted pad">Checking your access…</p>;

  const isApprover = me.roles.includes("approver") || me.roles.includes("admin");
  const nav: [Route["page"], string][] = [
    ["runs", "Runs"],
    ["approvals", "Approvals"],
    ["memory", "Memory"],
    ["notifications", "Notifications"],
    ["audit", "Audit"],
    ["agents", "Agents"],
    ["policies", "Policies"],
  ];
  return (
    <div className="shell">
      <header>
        <strong>Interlock</strong>
        <nav>
          {nav.map(([page, label]) => (
            <a key={page} href={`#/${page}`} className={route.page === page ? "active" : ""}>
              {label}
            </a>
          ))}
        </nav>
        <span className="who">
          {me.email} · {me.roles.join(", ")}
          <button className="link" onClick={() => void signOut(session).then(() => setSession(null))}>
            Sign out
          </button>
        </span>
      </header>
      <main>
        {route.page === "runs" && <Runs api={client} me={me} />}
        {route.page === "run" && route.id && <RunDetail api={client} runId={route.id} me={me} />}
        {route.page === "approvals" &&
          (isApprover ? <Approvals api={client} me={me} /> : <p>Approvals need the approver role.</p>)}
        {route.page === "memory" && <Memory api={client} me={me} />}
        {route.page === "notifications" && <Notifications api={client} />}
        {route.page === "audit" && <AuditLog api={client} />}
        {route.page === "agents" && <Agents api={client} me={me} />}
        {route.page === "policies" && <Policies api={client} me={me} />}
      </main>
    </div>
  );
}

function SignIn({ error, onDevKey }: { error: string | null; onDevKey: (key: string) => void }) {
  const [key, setKey] = useState("dev-pm");
  return (
    <div className="signin">
      <h1>Interlock</h1>
      <p className="muted">Governed runtime for enterprise AI agents.</p>
      {error && <p className="error">{error}</p>}
      <button onClick={() => void oidc.signinRedirect()}>Sign in</button>
      <details>
        <summary>Sign in with a key</summary>
        <p className="muted">
          Development and trial keys only: refused when the control plane runs in production.
        </p>
        <input
          aria-label="Sign-in key"
          list="dev-keys"
          type="text"
          spellCheck={false}
          autoComplete="off"
          value={key}
          onChange={(e) => setKey(e.target.value.trim())}
        />
        <datalist id="dev-keys">
          <option value="dev-pm">operator, Aurora</option>
          <option value="dev-lead">approver, Aurora</option>
          <option value="dev-director">project director, Aurora</option>
          <option value="dev-procurement">procurement lead, Bid Intelligence</option>
          <option value="dev-reviewer">code reviewer, coding factory</option>
          <option value="dev-admin">admin</option>
          <option value="dev-field">operator, engineering</option>
          <option value="dev-borealis">Borealis</option>
        </datalist>
        <button disabled={!key} onClick={() => onDevKey(key)}>
          Use key
        </button>
      </details>
    </div>
  );
}
