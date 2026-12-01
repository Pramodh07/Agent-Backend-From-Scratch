"""Anthropic Messages API client (native tool use, no SDK)."""

from __future__ import annotations

from typing import Any

import httpx

from app.agent.llm.base import (
    ChatMessage,
    LLMRequest,
    LLMResponse,
    LLMTransientError,
    LLMValidationError,
    ToolCall,
    Usage,
)


class AnthropicClient:
    def __init__(self, *, api_key: str, base_url: str, timeout_s: float = 60.0) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout_s = timeout_s

    def _messages(self, messages: list[ChatMessage]) -> list[dict[str, Any]]:
        converted: list[dict[str, Any]] = []
        index = 0
        while index < len(messages):
            message = messages[index]
            if message.role == "system":
                index += 1
                continue
            if message.role == "tool":
                blocks: list[dict[str, Any]] = []
                while index < len(messages) and messages[index].role == "tool":
                    tool_message = messages[index]
                    blocks.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": tool_message.tool_call_id,
                            "content": tool_message.content,
                        }
                    )
                    index += 1
                converted.append({"role": "user", "content": blocks})
                continue
            if message.role == "assistant":
                blocks = []
                if message.content:
                    blocks.append({"type": "text", "text": message.content})
                for call in message.tool_calls:
                    blocks.append(
                        {
                            "type": "tool_use",
                            "id": call.id,
                            "name": call.name,
                            "input": call.arguments or {},
                        }
                    )
                if blocks:
                    converted.append({"role": "assistant", "content": blocks})
            else:
                converted.append({"role": "user", "content": message.content})
            index += 1
        return converted

    async def complete(self, request: LLMRequest) -> LLMResponse:
        payload: dict[str, Any] = {
            "model": request.model,
            "system": request.system,
            "messages": self._messages(request.messages),
            "max_tokens": request.max_output_tokens,
            "temperature": 0.2,
        }
        if request.tools:
            payload["tools"] = [
                {
                    "name": tool.name,
                    "description": tool.description,
                    "input_schema": tool.input_schema,
                }
                for tool in request.tools
            ]
        try:
            async with httpx.AsyncClient(timeout=self._timeout_s) as client:
                response = await client.post(
                    f"{self._base_url}/v1/messages",
                    headers={
                        "x-api-key": self._api_key,
                        "anthropic-version": "2023-06-01",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise LLMTransientError(f"Anthropic transport error: {type(exc).__name__}") from exc

        if response.status_code == 429 or response.status_code >= 500:
            raise LLMTransientError(f"Anthropic transient HTTP {response.status_code}")
        if response.status_code >= 400:
            raise LLMValidationError(
                f"Anthropic rejected the request (HTTP {response.status_code}): "
                f"{response.text[:300]}"
            )
        data: dict[str, Any] = response.json()
        text_parts: list[str] = []
        calls: list[ToolCall] = []
        for block in data.get("content") or []:
            if block.get("type") == "text":
                text_parts.append(str(block.get("text") or ""))
            elif block.get("type") == "tool_use":
                arguments = block.get("input")
                calls.append(
                    ToolCall(
                        id=str(block.get("id") or ""),
                        name=str(block.get("name") or ""),
                        arguments=arguments if isinstance(arguments, dict) else None,
                        parse_error=None
                        if isinstance(arguments, dict)
                        else "tool input must be a JSON object",
                    )
                )
        usage_raw: dict[str, Any] = data.get("usage") or {}
        return LLMResponse(
            content="".join(text_parts),
            tool_calls=calls,
            usage=Usage(
                input_tokens=int(usage_raw.get("input_tokens") or 0),
                output_tokens=int(usage_raw.get("output_tokens") or 0),
            ),
            model=str(data.get("model") or request.model),
            stop_reason=str(data.get("stop_reason") or ""),
        )
