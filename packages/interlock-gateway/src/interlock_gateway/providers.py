"""Model providers behind the model gateway (ADR 0012).

The gateway speaks the Anthropic Messages wire format to agents and forwards to:

* ``anthropic``: the official ``anthropic`` Python SDK. Credentials stay in the gateway
  (``ANTHROPIC_API_KEY`` or an ``ant auth login`` profile); agents never see them.
* ``mock``: the deterministic offline model in :mod:`interlock_gateway.mock_model`.

Streaming is not relayed in Phase 1; agents make non-streaming calls with modest
``max_tokens``. Streaming relay arrives with the console in Phase 3.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from interlock_gateway import mock_model

# Request fields the gateway relays to the provider. Anything else is dropped, so an agent
# cannot smuggle provider features (or credentials) the platform has not reviewed.
RELAYED_FIELDS = frozenset(
    {
        "system",
        "tools",
        "tool_choice",
        "metadata",
        "stop_sequences",
        "thinking",
        "output_config",
        "fallbacks",
        "cache_control",
        "context_management",
    }
)
ALLOWED_BETAS = frozenset({"server-side-fallback-2026-07-01", "compact-2026-01-12"})


@dataclass
class ProviderError(Exception):
    status: int
    body: dict[str, Any]


class ModelProvider(Protocol):
    name: str

    async def create(self, body: dict[str, Any], betas: list[str]) -> dict[str, Any]: ...

    async def aclose(self) -> None: ...


class MockProvider:
    name = "mock"

    async def create(self, body: dict[str, Any], betas: list[str]) -> dict[str, Any]:
        return mock_model.respond(body)

    async def aclose(self) -> None:
        return None


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, timeout: float = 600.0) -> None:
        self._timeout = timeout
        self._client: Any = None

    def _get_client(self) -> Any:
        if self._client is None:
            import anthropic

            # Zero-argument credentials: ANTHROPIC_API_KEY, else an `ant auth login` profile.
            self._client = anthropic.AsyncAnthropic(timeout=self._timeout, max_retries=2)
        return self._client

    async def create(self, body: dict[str, Any], betas: list[str]) -> dict[str, Any]:
        import anthropic

        client = self._get_client()
        extra = {k: v for k, v in body.items() if k in RELAYED_FIELDS}
        kwargs: dict[str, Any] = {
            "model": body["model"],
            "max_tokens": int(body["max_tokens"]),
            "messages": body["messages"],
            "extra_body": extra,
        }
        if betas:
            kwargs["betas"] = betas
        try:
            message = await client.beta.messages.create(**kwargs)
        except anthropic.APIStatusError as exc:
            payload = exc.body if isinstance(exc.body, dict) else {"message": str(exc)}
            raise ProviderError(exc.status_code, payload) from exc
        except anthropic.APIConnectionError as exc:
            raise ProviderError(
                502, {"type": "error", "error": {"type": "api_error", "message": str(exc)}}
            ) from exc
        result: dict[str, Any] = message.model_dump(mode="json", exclude_none=True)
        return result

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.close()


def make_provider(name: str, timeout: float = 600.0) -> ModelProvider:
    if name == "mock":
        return MockProvider()
    if name == "anthropic":
        return AnthropicProvider(timeout)
    raise ValueError(f"unknown model provider {name!r} (expected 'anthropic' or 'mock')")
