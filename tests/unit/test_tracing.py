from __future__ import annotations

import pytest

from app.core import tracing
from app.core.config import Settings


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "database_url": "postgresql+asyncpg://u:p@localhost/db",  # pragma: allowlist secret
        "sample_database_url": "postgresql+asyncpg://u:p@localhost/db",  # pragma: allowlist secret
        "redis_url": "redis://localhost:6379/0",
        "internal_service_token": "internal-token",
    }
    values.update(overrides)
    return Settings(**values)  # type: ignore[arg-type]


@pytest.fixture(autouse=True)
def reset_tracing():
    tracing.shutdown_tracing()
    yield
    tracing.shutdown_tracing()


def test_tracing_can_be_disabled() -> None:
    tracing.init_tracing(make_settings(otel_exporter="none"))
    assert tracing.exporter_kind(make_settings(otel_exporter="none")) == "none"
    tracing.init_tracing(make_settings(otel_exporter="none"))


def test_console_and_otlp_exporters() -> None:
    tracing.init_tracing(make_settings(otel_exporter="console"))
    assert tracing.get_tracer() is not None
    tracing.shutdown_tracing()

    tracing.init_tracing(make_settings(otel_exporter="otlp", otlp_endpoint="http://collector:4318"))
    assert (
        tracing.exporter_kind(
            make_settings(otel_exporter="otlp", otlp_endpoint="http://collector:4318")
        )
        == "otlp"
    )


def test_set_span_attributes() -> None:
    class FakeSpan:
        def __init__(self) -> None:
            self.attributes: dict[str, object] = {}

        def set_attribute(self, key: str, value: object) -> None:
            self.attributes[key] = value

    span = FakeSpan()
    tracing.set_span_attributes(span, run_id="r1", step=2, cost=0.5, ok=True)
    assert span.attributes == {"run_id": "r1", "step": 2, "cost": 0.5, "ok": True}
