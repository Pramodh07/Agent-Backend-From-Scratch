"""SSRF-aware URL fetch tool.

The tool streams at most ``fetch_url_max_bytes`` and validates every redirect
hop with the URL policy before following it. Content types outside the configured
allowlist are never read into the model context.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agent.guardrails.url_policy import URLPolicyError, validate_public_url
from app.agent.tools.base import Risk, ToolContext, ToolResult
from app.core.config import Settings

_DESCRIPTION = (
    "Fetch a public http(s) URL and return its text. Private, loopback and "
    "metadata addresses are blocked, redirects are re-validated, and the body "
    "is capped. Only text and JSON content types are accepted."
)

_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_USER_AGENT = "agent-backend/1.0 (+https://example.invalid/agent-backend)"


class FetchUrlArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str = Field(min_length=1, max_length=2048)


class FetchUrlTool:
    name = "fetch_url"
    description = _DESCRIPTION
    risk: Risk = "read"
    input_schema: dict[str, Any] = {  # noqa: RUF012
        "type": "object",
        "properties": {"url": {"type": "string", "description": "Public http(s) URL to fetch."}},
        "required": ["url"],
        "additionalProperties": False,
    }

    def __init__(self, *, client: httpx.AsyncClient, settings: Settings) -> None:
        self._client = client
        self._settings = settings

    async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        try:
            args = FetchUrlArgs.model_validate(arguments)
        except ValidationError as exc:
            return ToolResult.failure(f"Invalid fetch_url arguments: {exc.errors()}")
        try:
            return await self._fetch(args.url)
        except URLPolicyError as exc:
            return ToolResult.failure(f"URL rejected by policy: {exc}")
        except httpx.TimeoutException:
            return ToolResult.failure("The URL request timed out.")
        except httpx.HTTPError as exc:
            return ToolResult.failure(f"The URL request failed: {type(exc).__name__}")

    async def _fetch(self, url: str) -> ToolResult:
        current = url
        max_redirects = self._settings.fetch_url_max_redirects
        allowed_types = {
            value.split(";")[0].strip().lower()
            for value in self._settings.fetch_url_allowed_content_types
        }

        for redirects in range(max_redirects + 1):
            safe_url = await validate_public_url(current)
            async with self._client.stream(
                "GET",
                safe_url,
                headers={"User-Agent": _USER_AGENT, "Accept": "*/*"},
                timeout=self._settings.fetch_url_timeout_s,
                follow_redirects=False,
            ) as response:
                if response.status_code in _REDIRECT_STATUSES:
                    location = response.headers.get("location")
                    if not location:
                        return ToolResult.failure(
                            f"Redirect response {response.status_code} had no Location header."
                        )
                    if redirects >= max_redirects:
                        return ToolResult.failure(
                            f"Exceeded the maximum of {max_redirects} redirects."
                        )
                    current = urljoin(safe_url, location)
                    continue

                if response.status_code >= 400:
                    return ToolResult.failure(f"URL returned HTTP {response.status_code}.")

                content_type = response.headers.get("content-type", "text/plain")
                media_type = content_type.split(";")[0].strip().lower() or "text/plain"
                if media_type not in allowed_types:
                    return ToolResult.failure(f"Content type '{media_type}' is not allowed.")

                body, total = await self._read_capped(response)
                if body is None:
                    return ToolResult.failure(
                        f"Response exceeded the {self._settings.fetch_url_max_bytes} byte limit."
                    )
                charset = response.encoding or "utf-8"
                try:
                    decoded = body.decode(charset, errors="replace")
                except LookupError:
                    decoded = body.decode("utf-8", errors="replace")
                return ToolResult.success(
                    decoded,
                    data={
                        "url": safe_url,
                        "content_type": media_type,
                        "bytes": total,
                    },
                )

        return ToolResult.failure("The URL request did not complete.")

    async def _read_capped(self, response: httpx.Response) -> tuple[bytes | None, int]:
        limit = self._settings.fetch_url_max_bytes
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_bytes():
            total += len(chunk)
            if total > limit:
                return None, total
            chunks.append(chunk)
        return b"".join(chunks), total


__all__ = ["FetchUrlArgs", "FetchUrlTool"]
