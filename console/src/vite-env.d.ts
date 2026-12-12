/// <reference types="vite/client" />

interface ImportMetaEnv {
  readonly VITE_CP_URL?: string;
  readonly VITE_OIDC_AUTHORITY?: string;
  readonly VITE_OIDC_CLIENT_ID?: string;
}
