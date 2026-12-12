// Sign-in: Keycloak (OIDC authorization code + PKCE) or, in dev, a dev API key.
// The access token lives in memory and sessionStorage only (never localStorage), and is
// sent as a bearer token. The control plane allows this origin by CORS, without cookies.
import { User, UserManager, WebStorageStateStore } from "oidc-client-ts";

const authority = import.meta.env.VITE_OIDC_AUTHORITY ?? "http://localhost:8081/realms/interlock";
const clientId = import.meta.env.VITE_OIDC_CLIENT_ID ?? "interlock-console";

export const oidc = new UserManager({
  authority,
  client_id: clientId,
  redirect_uri: `${window.location.origin}/`,
  post_logout_redirect_uri: `${window.location.origin}/`,
  response_type: "code",
  scope: "openid profile email",
  userStore: new WebStorageStateStore({ store: window.sessionStorage }),
  automaticSilentRenew: true,
});

const DEV_KEY = "interlock.devKey";

export type Session = { token: string; kind: "oidc" | "dev"; label: string };

export async function currentSession(): Promise<Session | null> {
  if (window.location.search.includes("code=")) {
    const user = await oidc.signinRedirectCallback();
    window.history.replaceState({}, "", "/");
    return fromUser(user);
  }
  const user = await oidc.getUser();
  if (user && !user.expired) return fromUser(user);
  const devKey = sessionStorage.getItem(DEV_KEY);
  return devKey ? { token: devKey, kind: "dev", label: devKey } : null;
}

function fromUser(user: User): Session {
  return { token: user.access_token, kind: "oidc", label: user.profile.email ?? "signed in" };
}

export function devKeySession(key: string): Session {
  sessionStorage.setItem(DEV_KEY, key);
  return { token: key, kind: "dev", label: key };
}

export async function signOut(session: Session): Promise<void> {
  sessionStorage.removeItem(DEV_KEY);
  if (session.kind === "oidc") await oidc.signoutRedirect();
}
