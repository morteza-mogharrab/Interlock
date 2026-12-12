# Interlock console

React + TypeScript + Vite. Signs people in with Keycloak (authorization code + PKCE)
or, in dev, with a dev key, and talks to the control plane API with a bearer token.

| Page | What it does |
|---|---|
| Runs | Start a durable run of the project analyst for a project you belong to; see recent runs. |
| Run | Live status, cost, result, and every decision Interlock made for the run. Cancel. |
| Approvals | The approver inbox: the exact arguments, their hash, expiry, approve or reject. Separation of duties is enforced by the API and shown here. |
| Audit | The ledger, with a button that verifies the hash chain. |
| Agents | Registry, and the kill switch (admins). |
| Policies | The Cedar policies in force (read-only; the editor and simulator are Phase 3). |

```bash
npm install
npm run dev        # http://localhost:5173 (the control plane allows this origin by CORS)
npm run build      # type-check and build to dist/
```

`make up` also serves a production build at http://localhost:5173 via nginx.
Settings are build-time (`.env.example`). The access token is kept in sessionStorage,
never localStorage, and no cookies are used.
