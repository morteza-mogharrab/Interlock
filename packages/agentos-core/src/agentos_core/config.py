"""Service configuration, read from environment variables prefixed with ``AGENTOS_``."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="AGENTOS_", env_file=".env", extra="ignore")

    environment: str = "dev"
    database_url: str = "postgresql+psycopg://agentos:agentos@localhost:5432/agentos"

    # Phase 0 signs run tokens with a shared HMAC secret. Phase 1 moves issuance to
    # Keycloak (OIDC client per agent + RFC 8693 token exchange); see ADR 0005.
    token_secret: str = Field(default="dev-only-change-me-dev-only-change-me", min_length=32)
    token_issuer: str = "agentos-control-plane"
    token_audience: str = "agentos-gateway"
    token_ttl_seconds: int = 900

    # Where the gateway reads Cedar policies and schema from.
    policy_dir: str = "policies"

    # Upstream MCP tool servers, as "name=url,name=url". Phase 1 moves this into the registry.
    tool_servers: str = "documents=http://localhost:9101/mcp,email=http://localhost:9102/mcp"

    otel_service_name: str = "agentos"

    def tool_server_map(self) -> dict[str, str]:
        servers: dict[str, str] = {}
        for item in filter(None, (s.strip() for s in self.tool_servers.split(","))):
            name, _, url = item.partition("=")
            if not name or not url:
                raise ValueError(f"Bad AGENTOS_TOOL_SERVERS entry: {item!r}")
            servers[name.strip()] = url.strip()
        return servers


@lru_cache
def get_settings() -> Settings:
    return Settings()
