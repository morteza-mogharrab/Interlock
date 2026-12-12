"""OpenTelemetry setup.

Spans follow the OpenTelemetry GenAI semantic conventions (still "Development" status in
2026, so names are pinned in ADR 0008 and isolated here). Exporting is enabled only when
``OTEL_EXPORTER_OTLP_ENDPOINT`` is set, so tests and laptops run without a collector.
"""

from __future__ import annotations

import os

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor

# Pinned attribute names (OTel GenAI semconv, Development status).
GEN_AI_OPERATION_NAME = "gen_ai.operation.name"
GEN_AI_TOOL_NAME = "gen_ai.tool.name"
GEN_AI_AGENT_ID = "gen_ai.agent.id"
GEN_AI_AGENT_NAME = "gen_ai.agent.name"
GEN_AI_CONVERSATION_ID = "gen_ai.conversation.id"
# AgentOS-specific attributes.
AGENTOS_DECISION = "agentos.policy.decision"
AGENTOS_POLICY_IDS = "agentos.policy.ids"
AGENTOS_ON_BEHALF_OF = "agentos.on_behalf_of"
AGENTOS_PROJECT = "agentos.project"
AGENTOS_AUDIT_ID = "agentos.audit.id"

_configured = False


def setup_tracing(service_name: str) -> None:
    global _configured
    if _configured:
        return
    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    if os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(provider)
    _configured = True


def get_tracer(name: str) -> trace.Tracer:
    return trace.get_tracer(name)


def current_trace_id() -> str | None:
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None
