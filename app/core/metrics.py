"""Prometheus metrics with bounded label cardinality.

Model names and tool names are normalised against the configured allowlists so a
caller cannot create unbounded label series through request bodies.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

RUNS_TOTAL: Final = Counter("agent_runs_total", "Runs by terminal status", ["status"])
RUN_DURATION: Final = Histogram(
    "agent_run_duration_seconds",
    "Wall-clock duration of runs",
    buckets=(0.1, 0.5, 1, 2, 5, 10, 30, 60, 120, 300, 600),
)
LLM_REQUESTS_TOTAL: Final = Counter(
    "agent_llm_requests_total", "LLM requests by model and outcome", ["model", "status"]
)
LLM_TOKENS_TOTAL: Final = Counter(
    "agent_llm_tokens_total", "Tokens by direction and model", ["direction", "model"]
)
LLM_COST_USD_TOTAL: Final = Counter("agent_llm_cost_usd_total", "LLM cost USD", ["model"])
TOOL_CALLS_TOTAL: Final = Counter(
    "agent_tool_calls_total", "Tool executions by tool and status", ["tool", "status"]
)
TOOL_DURATION: Final = Histogram(
    "agent_tool_duration_seconds",
    "Tool execution duration",
    ["tool"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10, 30),
)
APPROVALS_TOTAL: Final = Counter("agent_approvals_total", "Approval decisions", ["status"])
GUARDRAIL_TRIGGERS_TOTAL: Final = Counter(
    "agent_guardrail_triggers_total", "Guardrail triggers", ["type"]
)
SSE_CONNECTIONS_ACTIVE: Final = Gauge(
    "agent_sse_connections_active", "Currently open SSE connections"
)

_known_models: set[str] = set()
_known_tools: set[str] = set()


def configure_metrics(*, models: Iterable[str], tools: Iterable[str]) -> None:
    _known_models.clear()
    _known_models.update(models)
    _known_tools.clear()
    _known_tools.update(tools)


def model_label(model: str) -> str:
    if not _known_models or model in _known_models:
        return model
    return "other"


def tool_label(tool: str) -> str:
    if not _known_tools or tool in _known_tools:
        return tool
    return "other"


def observe_llm_success(model: str, input_tokens: int, output_tokens: int, cost: float) -> None:
    label = model_label(model)
    LLM_REQUESTS_TOTAL.labels(model=label, status="success").inc()
    LLM_TOKENS_TOTAL.labels(direction="input", model=label).inc(input_tokens)
    LLM_TOKENS_TOTAL.labels(direction="output", model=label).inc(output_tokens)
    LLM_COST_USD_TOTAL.labels(model=label).inc(cost)


def observe_llm_failure(model: str) -> None:
    LLM_REQUESTS_TOTAL.labels(model=model_label(model), status="error").inc()


def observe_tool(tool: str, status: str, duration_s: float) -> None:
    label = tool_label(tool)
    TOOL_CALLS_TOTAL.labels(tool=label, status=status).inc()
    TOOL_DURATION.labels(tool=label).observe(duration_s)


def observe_run(status: str, duration_s: float) -> None:
    RUNS_TOTAL.labels(status=status).inc()
    RUN_DURATION.observe(duration_s)


def render_metrics() -> tuple[bytes, str]:
    return generate_latest(), CONTENT_TYPE_LATEST
