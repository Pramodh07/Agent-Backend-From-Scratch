"""OpenTelemetry wiring: console exporter by default, OTLP when configured."""

from __future__ import annotations

from typing import Any, Literal

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SpanExporter
from opentelemetry.trace import Tracer

from app.core.config import Settings

_provider: TracerProvider | None = None
_initialised = False


def init_tracing(settings: Settings) -> None:
    global _provider, _initialised
    if _initialised:
        return
    _initialised = True
    if settings.otel_exporter == "none":
        return
    provider = TracerProvider(resource=Resource.create({"service.name": settings.service_name}))
    exporter: SpanExporter
    if settings.otel_exporter == "otlp" and settings.otlp_endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        exporter = OTLPSpanExporter(endpoint=settings.otlp_endpoint)
    else:
        exporter = ConsoleSpanExporter()
    provider.add_span_processor(BatchSpanProcessor(exporter))
    trace.set_tracer_provider(provider)
    _provider = provider


def shutdown_tracing() -> None:
    global _provider, _initialised
    if _provider is not None:
        _provider.shutdown()
        _provider = None
    _initialised = False


def get_tracer() -> Tracer:
    return trace.get_tracer("agent-backend")


def set_span_attributes(span: Any, **attributes: str | int | float | bool) -> None:
    for key, value in attributes.items():
        span.set_attribute(key, value)


def exporter_kind(settings: Settings) -> Literal["console", "otlp", "none"]:
    return settings.otel_exporter
