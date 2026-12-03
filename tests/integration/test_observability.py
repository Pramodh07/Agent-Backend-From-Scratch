from __future__ import annotations

import uuid
from typing import Any, ClassVar

import pytest
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from prometheus_client import REGISTRY

from app.agent.llm.fake import FakeLLMClient, final_response, tool_response
from app.agent.state import RunStatus
from app.agent.tools.base import ToolContext, ToolResult
from app.agent.tools.registry import ToolRegistry
from tests.integration.helpers import auth_header, create_tenant_key, make_executor

pytestmark = pytest.mark.integration


class EchoTool:
    name = "echo"
    description = "Echoes"
    input_schema: ClassVar[dict[str, Any]] = {"type": "object"}
    risk = "read"

    async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        return ToolResult.success("hi")


async def _create_run(client, session_factory) -> tuple[str, str]:
    key, _ = await create_tenant_key(session_factory)
    conversation = (
        await client.post(
            "/v1/conversations", json={"title": "observability"}, headers=auth_header(key)
        )
    ).json()
    run = (
        await client.post(
            f"/v1/conversations/{conversation['id']}/runs",
            json={"input": "run it"},
            headers=auth_header(key),
        )
    ).json()
    return key, run["run_id"]


def _sample(name: str, labels: dict[str, str]) -> float:
    return float(REGISTRY.get_sample_value(name, labels) or 0.0)


async def test_run_emits_nested_spans_and_metrics(
    client,
    engine,
    session_factory,
    redis_client,
    test_settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider = TracerProvider()
    exporter = InMemorySpanExporter()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test")
    monkeypatch.setattr("app.agent.loop.get_tracer", lambda: tracer)

    key, run_id = await _create_run(client, session_factory)
    before_runs = _sample("agent_runs_total", {"status": "succeeded"})
    before_llm = _sample("agent_llm_requests_total", {"model": "fake-model", "status": "success"})
    before_tools = _sample("agent_tool_calls_total", {"tool": "other", "status": "succeeded"})

    llm = FakeLLMClient(
        responses=[
            tool_response([("echo", {"text": "hi"})]),
            final_response(answer="done"),
        ]
    )
    executor = make_executor(
        settings=test_settings,
        engine=engine,
        session_factory=session_factory,
        redis=redis_client,
        llm=llm,
        tools=ToolRegistry([EchoTool()]),
    )
    await executor.execute(uuid.UUID(run_id))

    run = (await client.get(f"/v1/runs/{run_id}", headers=auth_header(key))).json()
    assert run["status"] == RunStatus.SUCCEEDED.value

    spans = exporter.get_finished_spans()
    by_name: dict[str, list[Any]] = {}
    for span in spans:
        by_name.setdefault(span.name, []).append(span)
    assert len(by_name["agent.run"]) == 1
    assert len(by_name["agent.llm"]) == 2
    assert len(by_name["agent.tool"]) == 1

    run_span = by_name["agent.run"][0]
    assert run_span.attributes["run_id"] == run_id
    assert run_span.attributes["run_status"] == "succeeded"
    assert run_span.attributes["run_duration_s"] >= 0

    tool_span = by_name["agent.tool"][0]
    assert tool_span.attributes["tool"] == "echo"
    assert tool_span.attributes["risk"] == "read"
    assert tool_span.attributes["ok"] is True
    assert tool_span.parent is not None
    assert tool_span.parent.span_id == run_span.context.span_id

    for llm_span in by_name["agent.llm"]:
        assert llm_span.attributes["model"] == "fake-model"
        assert llm_span.attributes["provider"] == "fake"
        assert llm_span.attributes["input_tokens"] == 10
        assert llm_span.attributes["output_tokens"] == 5
        assert llm_span.parent is not None
        assert llm_span.parent.span_id == run_span.context.span_id

    assert _sample("agent_runs_total", {"status": "succeeded"}) == before_runs + 1
    assert (
        _sample("agent_llm_requests_total", {"model": "fake-model", "status": "success"})
        == before_llm + 2
    )
    assert _sample("agent_tool_calls_total", {"tool": "other", "status": "succeeded"}) == (
        before_tools + 1
    )

    metrics = await client.get("/metrics")
    assert 'agent_runs_total{status="succeeded"}' in metrics.text
