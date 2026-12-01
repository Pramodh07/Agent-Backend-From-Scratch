"""OpenAI Chat Completions client (native tool calling, no SDK)."""

from __future__ import annotations

import json
from typing import Any

import httpx

from app.agent.llm.base import (
    LLMRequest,
    LLMResponse,
    LLMTransientError,
    LLMValidationError,
    ToolCall,
    Usage,
)


class OpenAIClient:
    def __init__(self, *, api_key: str, base_url: str, timeout_s: float = 60.0) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s

    def _messages(self, request: LLMRequest) -> list[dict[str, Any]]:
        messages: list[dict[str, Any]] = [{"role": "system", "content": request.system}]
        for message in request.messages:
            if message.role == "tool":
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": message.tool_call_id,
                        "content": message.content,
                    }
                )
            elif message.role == "assistant" and message.tool_calls:
                messages.append(
                    {
                        "role": "assistant",
                        "content": message.content or None,
                        "tool_calls": [
                            {
                                "id": call.id,
                                "type": "function",
                                "function": {
                                    "name": call.name,
                                    "arguments": json.dumps(call.arguments or {}),
                                },
                            }
                            for call in message.tool_calls
                        ],
                    }
                )
            else:
                messages.append({"role": message.role, "content": message.content})
        return messages

    async def complete(self, request: LLMRequest) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": request.model,
            "messages": self._messages(request),
            "max_tokens": request.max_output_tokens,
            "temperature": 0.2,
        }
        if request.tools:
            payload["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters": tool.input_schema,
                    },
                }
                for tool in request.tools
            ]
            payload["tool_choice"] = "auto"
        try:
            async with httpx.AsyncClient(timeout=self._timeout_s) as client:
                response = await client.post(
                    f"{self._base_url}/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self._api_key}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise LLMTransientError(f"OpenAI transport error: {type(exc).__name__}") from exc

        if response.status_code == 429 or response.status_code >= 500:
            raise LLMTransientError(f"OpenAI transient HTTP {response.status_code}")
        if response.status_code >= 400:
            raise LLMValidationError(
                f"OpenAI rejected the request (HTTP {response.status_code}): {response.text[:300]}"
            )
        data: dict[str, Any] = response.json()
        choices: list[dict[str, Any]] = data.get("choices") or []
        if not choices:
            raise LLMValidationError("OpenAI returned no choices")
        message: dict[str, Any] = choices[0].get("message") or {}
        calls: list[ToolCall] = []
        for raw in message.get("tool_calls") or []:
            function: dict[str, Any] = raw.get("function") or {}
            raw_arguments = function.get("arguments") or "{}"
            arguments: dict[str, Any] | None
            parse_error: str | None = None
            try:
                parsed = json.loads(raw_arguments)
                if isinstance(parsed, dict):
                    arguments = parsed
                else:
                    arguments = None
                    parse_error = "tool arguments must be a JSON object"
            except json.JSONDecodeError as exc:
                arguments = None
                parse_error = f"invalid JSON tool arguments: {exc.msg}"
            calls.append(
                ToolCall(
                    id=str(raw.get("id") or ""),
                    name=str(function.get("name") or ""),
                    arguments=arguments,
                    parse_error=parse_error,
                )
            )
        usage_raw: dict[str, Any] = data.get("usage") or {}
        return LLMResponse(
            content=str(message.get("content") or ""),
            tool_calls=calls,
            usage=Usage(
                input_tokens=int(usage_raw.get("prompt_tokens") or 0),
                output_tokens=int(usage_raw.get("completion_tokens") or 0),
            ),
            model=str(data.get("model") or request.model),
            stop_reason=str(choices[0].get("finish_reason") or ""),
        )
