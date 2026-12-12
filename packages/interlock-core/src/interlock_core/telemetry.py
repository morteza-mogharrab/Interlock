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
GEN_AI_PROVIDER_NAME = "gen_ai.provider.name"
GEN_AI_REQUEST_MODEL = "gen_ai.request.model"
GEN_AI_RESPONSE_MODEL = "gen_ai.response.model"
GEN_AI_USAGE_INPUT_TOKENS = "gen_ai.usage.input_tokens"
GEN_AI_USAGE_OUTPUT_TOKENS = "gen_ai.usage.output_tokens"
GEN_AI_RESPONSE_FINISH_REASONS = "gen_ai.response.finish_reasons"
# Interlock-specific attributes.
INTERLOCK_DECISION = "interlock.policy.decision"
INTERLOCK_POLICY_IDS = "interlock.policy.ids"
INTERLOCK_ON_BEHALF_OF = "interlock.on_behalf_of"
INTERLOCK_PROJECT = "interlock.project"
INTERLOCK_AUDIT_ID = "interlock.audit.id"
INTERLOCK_COST_USD = "interlock.cost_usd"
INTERLOCK_RUN_SPENT_USD = "interlock.run.spent_usd"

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
