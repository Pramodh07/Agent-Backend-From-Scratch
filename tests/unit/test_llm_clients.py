from __future__ import annotations

import json

import httpx
import pytest
import respx

from app.agent.llm.anthropic_client import AnthropicClient
from app.agent.llm.base import (
    ChatMessage,
    LLMRequest,
    LLMTransientError,
    LLMValidationError,
    ToolCall,
    ToolSpec,
)
from app.agent.llm.openai_client import OpenAIClient


def _request(*, tools: bool = True) -> LLMRequest:
    return LLMRequest(
        model="test-model",
        system="system prompt",
        messages=[
            ChatMessage(role="user", content="find customers"),
            ChatMessage(
                role="assistant",
                content="",
                tool_calls=[ToolCall(id="call_1", name="sql_query", arguments={"sql": "select 1"})],
            ),
            ChatMessage(role="tool", content="[]", tool_call_id="call_1"),
        ],
        tools=[ToolSpec(name="sql_query", description="run sql", input_schema={"type": "object"})]
        if tools
        else [],
        max_output_tokens=64,
    )


# -- OpenAI ----------------------------------------------------------------


def _openai_success() -> dict[str, object]:
    return {
        "model": "gpt-4o-mini",
        "choices": [
            {
                "message": {
                    "role": "assistant",
                    "content": "done",
                    "tool_calls": [
                        {
                            "id": "call_2",
                            "type": "function",
                            "function": {
                                "name": "sql_query",
                                "arguments": '{"sql": "select 2"}',
                            },
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 11, "completion_tokens": 7},
    }


@respx.mock
async def test_openai_parses_response_and_request_format() -> None:
    route = respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=_openai_success())
    )
    client = OpenAIClient(api_key="sk-test", base_url="https://api.openai.com/v1")
    response = await client.complete(_request())

    assert response.content == "done"
    assert response.usage.input_tokens == 11
    assert response.usage.output_tokens == 7
    assert response.model == "gpt-4o-mini"
    assert response.stop_reason == "tool_calls"
    assert response.tool_calls[0].name == "sql_query"
    assert response.tool_calls[0].arguments == {"sql": "select 2"}
    assert response.tool_calls[0].parse_error is None

    payload = json.loads(route.calls[0].request.content)
    assert payload["model"] == "test-model"
    assert payload["max_tokens"] == 64
    assert payload["messages"][0] == {"role": "system", "content": "system prompt"}
    assert payload["messages"][1]["role"] == "user"
    assert payload["messages"][2]["tool_calls"][0]["function"]["name"] == "sql_query"
    assert payload["messages"][3] == {
        "role": "tool",
        "tool_call_id": "call_1",
        "content": "[]",
    }
    assert payload["tools"][0]["function"]["name"] == "sql_query"
    assert payload["tool_choice"] == "auto"


@respx.mock
async def test_openai_reports_invalid_tool_arguments() -> None:
    body = _openai_success()
    body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = "not-json"  # type: ignore[index]
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=body)
    )
    response = await OpenAIClient(api_key="k", base_url="https://api.openai.com/v1").complete(
        _request(tools=False)
    )
    assert response.tool_calls[0].arguments is None
    assert response.tool_calls[0].parse_error is not None


@respx.mock
async def test_openai_rejects_non_object_tool_arguments() -> None:
    body = _openai_success()
    body["choices"][0]["message"]["tool_calls"][0]["function"]["arguments"] = "[1, 2]"  # type: ignore[index]
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json=body)
    )
    response = await OpenAIClient(api_key="k", base_url="https://api.openai.com/v1").complete(
        _request(tools=False)
    )
    assert response.tool_calls[0].arguments is None
    assert "JSON object" in (response.tool_calls[0].parse_error or "")


@respx.mock
async def test_openai_maps_http_errors() -> None:
    route = respx.post("https://api.openai.com/v1/chat/completions")
    route.mock(return_value=httpx.Response(429, json={"error": "rate limit"}))
    client = OpenAIClient(api_key="k", base_url="https://api.openai.com/v1")
    with pytest.raises(LLMTransientError):
        await client.complete(_request(tools=False))

    route.mock(return_value=httpx.Response(500, text="boom"))
    with pytest.raises(LLMTransientError):
        await client.complete(_request(tools=False))

    route.mock(return_value=httpx.Response(400, text="bad request"))
    with pytest.raises(LLMValidationError) as exc_info:
        await client.complete(_request(tools=False))
    assert "400" in str(exc_info.value)


@respx.mock
async def test_openai_transport_error_is_transient() -> None:
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        side_effect=httpx.ConnectError("no route")
    )
    with pytest.raises(LLMTransientError):
        await OpenAIClient(api_key="k", base_url="https://api.openai.com/v1").complete(
            _request(tools=False)
        )


@respx.mock
async def test_openai_empty_choices_is_validation_error() -> None:
    respx.post("https://api.openai.com/v1/chat/completions").mock(
        return_value=httpx.Response(200, json={"choices": []})
    )
    with pytest.raises(LLMValidationError):
        await OpenAIClient(api_key="k", base_url="https://api.openai.com/v1").complete(
            _request(tools=False)
        )


# -- Anthropic -------------------------------------------------------------


def _anthropic_success() -> dict[str, object]:
    return {
        "model": "claude-test",
        "content": [
            {"type": "text", "text": "thinking"},
            {"type": "tool_use", "id": "tu_1", "name": "sql_query", "input": {"sql": "select 3"}},
        ],
        "usage": {"input_tokens": 20, "output_tokens": 4},
        "stop_reason": "tool_use",
    }


@respx.mock
async def test_anthropic_parses_response_and_groups_tool_results() -> None:
    route = respx.post("https://api.anthropic.com/v1/messages").mock(
        return_value=httpx.Response(200, json=_anthropic_success())
    )
    request = _request()
    request.messages.append(ChatMessage(role="tool", content="second", tool_call_id="call_2"))
    response = await AnthropicClient(
        api_key="key",  # pragma: allowlist secret
        base_url="https://api.anthropic.com",
    ).complete(request)

    assert response.content == "thinking"
    assert response.usage.input_tokens == 20
    assert response.usage.output_tokens == 4
    assert response.model == "claude-test"
    assert response.stop_reason == "tool_use"
    assert response.tool_calls[0].arguments == {"sql": "select 3"}

    payload = json.loads(route.calls[0].request.content)
    assert payload["system"] == "system prompt"
    assert payload["tools"][0]["name"] == "sql_query"
    assert payload["messages"][1]["content"][0]["type"] == "tool_use"
    assert payload["messages"][2]["role"] == "user"
    result_blocks = payload["messages"][2]["content"]
    assert [block["type"] for block in result_blocks] == ["tool_result", "tool_result"]
    assert result_blocks[0]["tool_use_id"] == "call_1"
    assert result_blocks[1]["tool_use_id"] == "call_2"


@respx.mock
async def test_anthropic_handles_bad_tool_input_and_errors() -> None:
    body = _anthropic_success()
    body["content"][1]["input"] = "not an object"  # type: ignore[index]
    route = respx.post("https://api.anthropic.com/v1/messages")
    route.mock(return_value=httpx.Response(200, json=body))
    client = AnthropicClient(api_key="k", base_url="https://api.anthropic.com")
    response = await client.complete(_request(tools=False))
    assert response.tool_calls[0].arguments is None
    assert response.tool_calls[0].parse_error is not None

    route.mock(return_value=httpx.Response(500, text="boom"))
    with pytest.raises(LLMTransientError):
        await client.complete(_request(tools=False))

    route.mock(return_value=httpx.Response(401, text="nope"))
    with pytest.raises(LLMValidationError):
        await client.complete(_request(tools=False))

    route.mock(side_effect=httpx.ReadTimeout("slow"))
    with pytest.raises(LLMTransientError):
        await client.complete(_request(tools=False))
