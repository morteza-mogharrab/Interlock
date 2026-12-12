// Typed client for the control plane API.
const base = import.meta.env.VITE_CP_URL ?? "http://localhost:8000";

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export type Me = { email: string; tenant: string; roles: string[]; projects: string[] };
export type Agent = {
  slug: string;
  display_name: string;
  status: string;
  owner: string;
  versions: { version: number; allowed_tools: string[]; allowed_projects: string[] }[];
};
export type Run = {
  run_id: string;
  agent: string;
  project: string;
  on_behalf_of: string;
  objective: string;
  status: string;
  budget_usd: number;
  spent_usd: number;
  model_calls: number;
  tokens_in: number;
  tokens_out: number;
  workflow_id: string | null;
  parent_run_id: string | null;
  scope_tools: string[] | null;
  children: string[];
  result: {
    text?: string;
    stop_reason?: string;
    tool_calls?: { name: string; status: string }[];
    specialists?: { agent: string; run_id: string; status: string; text?: string }[];
  };
  pending_approvals: string[];
  created_at: string | null;
  finished_at: string | null;
};
export type Approval = {
  id: string;
  run_id: string;
  project: string;
  on_behalf_of: string;
  agent: string;
  action: string;
  reason: string;
  status: string;
  approver: string | null;
  arguments: Record<string, unknown>;
  args_sha256: string | null;
  created_at: string;
  expires_at: string | null;
  approver_role: string;
  escalate_to: string;
  escalated: boolean;
  reminders: number;
  can_decide: boolean;
};
export type Memory = {
  id: string;
  scope: string;
  project: string;
  content: string;
  source_ref: string;
  source_run_id: string | null;
  author: string;
  state: string;
  flags: string[];
  reviewed_by: string | null;
  reviewed_at: string | null;
  created_at: string | null;
};
export type SimDecision = { decision: string; policy_ids: string[]; approver_role: string | null };
export type Simulation = {
  context: Record<string, unknown>;
  current: SimDecision;
  proposed: SimDecision;
  changed: boolean;
};
export type SimRequest = {
  agent_slug: string;
  user_email: string;
  project: string;
  tool: string;
  arguments: Record<string, unknown>;
  changes: Record<string, { kind: string; cedar: string }>;
};
export type Notification = {
  id: string;
  kind: string;
  to: string[];
  subject: string;
  link: string;
  facts: Record<string, unknown>;
  at: string;
};
export type AuditEvent = {
  seq: number;
  occurred_at: string;
  agent: string;
  on_behalf_of: string | null;
  action: string;
  resource: string;
  decision: string;
  policy_ids: string[];
  run_id: string | null;
  detail: Record<string, unknown>;
};
export type Policy = { name: string; version: number; kind: string; cedar: string; author: string; active: boolean };
export type Verify = { ok: boolean; checked: number; first_bad_seq: number | null; reason: string | null };

export function api(token: string) {
  async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
    const res = await fetch(`${base}${path}`, {
      method,
      headers: {
        Authorization: `Bearer ${token}`,
        ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
      },
      body: body !== undefined ? JSON.stringify(body) : undefined,
    });
    if (!res.ok) {
      let detail = res.statusText;
      try {
        detail = (await res.json()).detail ?? detail;
      } catch {
        /* not JSON */
      }
      throw new ApiError(res.status, typeof detail === "string" ? detail : JSON.stringify(detail));
    }
    return (res.status === 204 ? undefined : await res.json()) as T;
  }
  return {
    me: () => call<Me>("GET", "/v1/me"),
    agents: (tenant: string) => call<Agent[]>("GET", `/v1/tenants/${tenant}/agents`),
    suspend: (tenant: string, slug: string) =>
      call<void>("POST", `/v1/tenants/${tenant}/agents/${slug}/suspend`),
    resume: (tenant: string, slug: string) =>
      call<void>("POST", `/v1/tenants/${tenant}/agents/${slug}/resume`),
    runs: () => call<Run[]>("GET", "/v1/runs?limit=50"),
    run: (id: string) => call<Run>("GET", `/v1/runs/${id}`),
    startRun: (body: { agent_slug: string; project: string; objective: string; budget_usd: number }) =>
      call<{ run_id: string }>("POST", "/v1/runs", { ...body, durable: true }),
    cancelRun: (id: string) => call<void>("POST", `/v1/runs/${id}/finish`, { status: "cancelled" }),
    approvals: (status = "pending") => call<Approval[]>("GET", `/v1/approvals?status=${status}`),
    decide: (id: string, approve: boolean) =>
      call<Approval>("POST", `/v1/approvals/${id}/decide`, { approve }),
    audit: (runId?: string) =>
      call<AuditEvent[]>("GET", `/v1/audit?limit=200${runId ? `&run_id=${runId}` : ""}`),
    verify: () => call<Verify>("GET", "/v1/audit/verify"),
    policies: () => call<Policy[]>("GET", "/v1/policies"),
    putPolicy: (name: string, kind: string, cedar: string) =>
      call<Policy>("PUT", `/v1/policies/${name}`, { kind, cedar }),
    simulate: (body: SimRequest) => call<Simulation>("POST", "/v1/policies/simulate", body),
    notifications: () => call<Notification[]>("GET", "/v1/notifications"),
    memories: (state = "quarantined") => call<Memory[]>("GET", `/v1/memories?state=${state}`),
    reviewMemory: (id: string, confirm: boolean) =>
      call<Memory>("POST", `/v1/memories/${id}/review`, { confirm }),
    addMemory: (project: string, content: string, source_ref: string) =>
      call<Memory>("POST", "/v1/memories", { project, content, source_ref }),
  };
}

export type Api = ReturnType<typeof api>;
