// Runtime configuration. The container writes /config.json at start from its environment
// (INTERLOCK_CP_URL, INTERLOCK_OIDC_AUTHORITY, INTERLOCK_OIDC_CLIENT_ID), so one image
// serves every deployment. Build-time VITE_* values are the fallback for `npm run dev`.
export type ConsoleConfig = { cpUrl: string; oidcAuthority: string; oidcClientId: string };

export const config: ConsoleConfig = {
  cpUrl: import.meta.env.VITE_CP_URL ?? "http://localhost:8000",
  oidcAuthority: import.meta.env.VITE_OIDC_AUTHORITY ?? "http://localhost:8081/realms/interlock",
  oidcClientId: import.meta.env.VITE_OIDC_CLIENT_ID ?? "interlock-console",
};

export async function loadConfig(): Promise<void> {
  try {
    const r = await fetch("/config.json", { cache: "no-store" });
    if (!r.ok || !(r.headers.get("content-type") ?? "").includes("json")) return;
    const loaded = (await r.json()) as Partial<ConsoleConfig>;
    for (const key of ["cpUrl", "oidcAuthority", "oidcClientId"] as const) {
      const value = loaded[key];
      if (typeof value === "string" && value) config[key] = value;
    }
  } catch {
    // No runtime config (dev server): keep the build-time values.
  }
}
