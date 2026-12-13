"""Service configuration, read from environment variables prefixed with ``INTERLOCK_``."""

from __future__ import annotations

from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url

# USD per million tokens: (input, output, cache read). Source: Anthropic price list,
# cached 2026-11-03. Override with INTERLOCK_MODEL_PRICES as JSON if prices change.
DEFAULT_MODEL_PRICES: dict[str, tuple[float, float, float]] = {
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
    "interlock-mock": (0.0, 0.0, 0.0),
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INTERLOCK_", env_file=".env", extra="ignore")

    environment: str = "dev"
    database_url: str = "postgresql+psycopg://interlock:interlock@localhost:5432/interlock"
    # Injected from a secrets manager (e.g. the RDS-managed secret on AWS); replaces the
    # password in database_url so the URL itself never holds it.
    database_password: str = ""

    # --- Run tokens (ADR 0005) -------------------------------------------------------
    # The control plane signs run tokens with RS256 keys kept in the `signing_key` table and
    # publishes them at /.well-known/jwks.json. The gateway verifies against that JWKS.
    token_issuer: str = "interlock-control-plane"
    token_audience: str = "interlock-gateway"
    token_ttl_seconds: int = 900
    jwks_url: str = "http://localhost:8000/.well-known/jwks.json"
    jwks_cache_seconds: int = 300
    # "db": keys in the signing_key table (dev, single host). "kms": AWS KMS asymmetric
    # keys (RSA_2048, SIGN_VERIFY); the private key never leaves KMS (ADR 0022).
    # kms_key_ids: the active key first, then retired keys whose tokens may still be live.
    signing_backend: str = "db"
    kms_key_ids: str = ""
    aws_region: str = ""

    # --- Human sign-in on the control plane (ADR 0014) --------------------------------
    # OIDC (Keycloak or Entra ID). Leave oidc_jwks_url empty to disable.
    oidc_issuer: str = ""
    oidc_audience: str = "interlock-control-plane"
    oidc_jwks_url: str = ""
    # Development only: "key:email,key2:email2". Each key signs in as that registered user.
    dev_api_keys: str = ""
    # Email of the first admin, created by the seed so they can sign in with OIDC and add
    # everyone else through the API (production deployments, ADR 0022).
    bootstrap_admin: str = ""
    # Load the synthetic Aurora Energy demo (projects, people, agents). Off in production:
    # the seed then creates only the tenant, the bootstrap admin, tools and policies.
    seed_demo: bool = True

    # --- Policy and tools --------------------------------------------------------------
    policy_dir: str = "policies"  # schema always comes from here; policies seed the table
    policy_reload_seconds: float = 5.0
    # Trust-on-first-use for tool manifests. Dev convenience; set false in production.
    tool_manifest_tofu: bool = True
    # Gateway refreshes its view of tool servers/tools from the registry this often.
    registry_refresh_seconds: float = 5.0
    # Re-fetch each tool server's manifest (tools/list) at most this often.
    manifest_ttl_seconds: float = 60.0
    # Used only by the seed command to populate the tool registry: "name=url,...".
    seed_tool_servers: str = (
        "documents=http://localhost:9101/mcp,email=http://localhost:9102/mcp,"
        "sql=http://localhost:9103/mcp,changes=http://localhost:9104/mcp,"
        "code=http://localhost:9105/mcp"
    )

    # --- Model gateway (ADR 0012) ------------------------------------------------------
    # "anthropic" uses the official SDK (credentials from ANTHROPIC_API_KEY or an
    # `ant auth login` profile). "mock" serves the scripted offline model for demos/tests.
    model_provider: str = "anthropic"
    model_prices_json: str = ""
    model_timeout_seconds: float = 600.0

    # --- Durable execution (ADR 0006) ----------------------------------------------
    # Empty disables durable runs (the in-process agent still works).
    temporal_address: str = ""
    temporal_namespace: str = "default"
    temporal_task_queue: str = "interlock-agents"
    # The worker's service credential for the control plane's /v1/internal endpoints.
    worker_api_key: str = ""
    approval_ttl_seconds: int = 86_400
    # How long a tool step may run before Temporal retries it on another worker.
    durable_tool_timeout_seconds: int = 60
    # Approval follow-up (ADR 0016): remind the approvers, then escalate.
    approval_remind_seconds: int = 4 * 3600
    approval_escalate_seconds: int = 12 * 3600
    # Context broker (ADR 0011): how many memories a recall returns.
    memory_recall_limit: int = 5
    # Phase 4 hardening (ADR 0018). Request and result size limits at the gateway.
    mcp_max_request_bytes: int = 256 * 1024
    model_max_request_bytes: int = 2 * 1024 * 1024
    tool_max_result_bytes: int = 1024 * 1024
    # Anomaly signals (ADR 0019): a run with this many denials inside the window is
    # stopped; an agent with this many stopped runs inside its window is flagged to its
    # owner, and suspended too if anomaly_auto_suspend is on.
    anomaly_run_deny_limit: int = 6
    anomaly_window_seconds: int = 600
    anomaly_agent_stop_limit: int = 3
    anomaly_agent_window_seconds: int = 86_400
    anomaly_auto_suspend: bool = False
    # Notifications (ADR 0016): "none", "outbox" (JSON lines in notify_outbox_dir) or
    # "webhook" (Slack-compatible JSON POST to notify_webhook_url). Never carries tool
    # arguments, only what happened and a console link.
    notify_mode: str = "none"
    notify_outbox_dir: str = ".notifications"
    notify_webhook_url: str = ""
    console_url: str = "http://localhost:5173"
    company_domain: str = "aurora-energy.example"
    # 32-byte key (hex) to encrypt workflow payloads (prompts, tool results) in Temporal's
    # history with AES-GCM. Empty stores them in clear text: dev only.
    temporal_payload_key: str = ""

    # --- Gateway performance and abuse limits (Phase 2) ----------------------------
    # Caller facts (agent status, run, user) are cached this long; it bounds how long a
    # kill switch takes to bite. Must stay well under 5 seconds.
    caller_cache_seconds: float = 2.0
    rate_limit_run_per_minute: int = 120
    rate_limit_agent_per_minute: int = 600
    # "memory": per gateway process. "db": shared through Postgres, so several gateway
    # replicas enforce one limit together (ADR 0022).
    rate_limit_backend: str = "memory"
    # A tool call stuck "in progress" this long is re-sent with the same idempotency key.
    idempotency_stale_seconds: float = 30.0

    # Browser origins allowed to call the control plane (the console).
    cors_origins: str = "http://localhost:5173"

    # --- Audit anchoring (ADR 0007) ----------------------------------------------------
    anchor_dir: str = ".anchors"
    # "dir": files in anchor_dir. "s3": objects in an S3 bucket with Object Lock in
    # compliance mode, so nobody, root included, can delete or overwrite an anchor
    # before anchor_retention_days (ADR 0022).
    anchor_backend: str = "dir"
    anchor_s3_bucket: str = ""
    anchor_s3_prefix: str = "anchors/"
    anchor_retention_days: int = 2557

    # --- Temporal Cloud (ADR 0022) -----------------------------------------------------
    # With an API key the connection uses TLS; leave empty for a self-hosted dev server.
    temporal_api_key: str = ""
    temporal_tls: bool = False

    otel_service_name: str = "interlock"

    @model_validator(mode="after")
    def _inject_database_password(self) -> Settings:
        if self.database_password:
            url = make_url(self.database_url).set(password=self.database_password)
            self.database_url = url.render_as_string(hide_password=False)
        return self

    def dev_api_key_map(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for item in filter(None, (s.strip() for s in self.dev_api_keys.split(","))):
            key, _, email = item.partition(":")
            if key and email:
                out[key] = email
        return out

    def seed_tool_server_map(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for item in filter(None, (s.strip() for s in self.seed_tool_servers.split(","))):
            name, _, url = item.partition("=")
            if name and url:
                out[name.strip()] = url.strip()
        return out

    def model_prices(self) -> dict[str, tuple[float, float, float]]:
        prices = dict(DEFAULT_MODEL_PRICES)
        if self.model_prices_json:
            import json

            for model, triple in json.loads(self.model_prices_json).items():
                prices[model] = (float(triple[0]), float(triple[1]), float(triple[2]))
        return prices


@lru_cache
def get_settings() -> Settings:
    return Settings()
