from __future__ import annotations

from prometheus_client import REGISTRY

from app.core.metrics import (
    configure_metrics,
    model_label,
    observe_llm_failure,
    observe_llm_success,
    observe_tool,
    render_metrics,
    tool_label,
)


def _value(name: str, labels: dict[str, str]) -> float:
    return float(REGISTRY.get_sample_value(name, labels) or 0.0)


def test_unknown_labels_are_normalised_to_other() -> None:
    configure_metrics(models=["known-model"], tools=["known-tool"])
    assert model_label("known-model") == "known-model"
    assert model_label("anything-else") == "other"
    assert tool_label("known-tool") == "known-tool"
    assert tool_label("anything-else") == "other"

    before = _value("agent_llm_requests_total", {"model": "other", "status": "success"})
    observe_llm_success("anything-else", input_tokens=10, output_tokens=2, cost=0.01)
    assert _value("agent_llm_requests_total", {"model": "other", "status": "success"}) == before + 1

    before_tools = _value("agent_tool_calls_total", {"tool": "other", "status": "succeeded"})
    observe_tool("anything-else", "succeeded", 0.01)
    assert (
        _value("agent_tool_calls_total", {"tool": "other", "status": "succeeded"})
        == before_tools + 1
    )


def test_known_labels_and_error_counter() -> None:
    configure_metrics(models=["known-model"], tools=["known-tool"])
    before_failures = _value(
        "agent_llm_requests_total", {"model": "known-model", "status": "error"}
    )
    observe_llm_failure("known-model")
    assert (
        _value("agent_llm_requests_total", {"model": "known-model", "status": "error"})
        == before_failures + 1
    )


def test_render_metrics_returns_prometheus_text() -> None:
    payload, content_type = render_metrics()
    assert payload
    assert "text/plain" in content_type
    assert b"agent_runs_total" in payload
