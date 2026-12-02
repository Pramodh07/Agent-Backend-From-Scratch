"""Write-risk ticketing tool.

Calls the internal mock ticketing service with the service token. Because the
tool has ``risk="write"`` the executor pauses for human approval before it runs.
The request carries a stable ``Idempotency-Key`` so a retried step cannot create
a duplicate ticket.
"""

from __future__ import annotations

import re
from typing import Any, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.agent.tools.base import Risk, ToolContext, ToolResult
from app.core.config import Settings

_DESCRIPTION = (
    "Create a support ticket in the internal ticketing system. This is a write "
    "action and requires human approval. Provide a clear subject and optional body."
)
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class CreateTicketArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=5000)
    priority: Literal["low", "medium", "high"] = "medium"
    requester_email: str | None = None

    @field_validator("subject", "body")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()

    @field_validator("requester_email")
    @classmethod
    def _email(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not _EMAIL_RE.match(value):
            raise ValueError("requester_email must be a valid email address")
        return value


class CreateTicketTool:
    name = "create_ticket"
    description = _DESCRIPTION
    risk: Risk = "write"
    input_schema: dict[str, Any] = {  # noqa: RUF012
        "type": "object",
        "properties": {
            "subject": {"type": "string", "minLength": 1, "maxLength": 200},
            "body": {"type": "string", "maxLength": 5000},
            "priority": {"type": "string", "enum": ["low", "medium", "high"]},
            "requester_email": {"type": "string", "format": "email"},
        },
        "required": ["subject"],
        "additionalProperties": False,
    }

    def __init__(self, *, client: httpx.AsyncClient, settings: Settings) -> None:
        self._client = client
        self._settings = settings

    async def run(self, arguments: dict[str, Any], context: ToolContext) -> ToolResult:
        try:
            args = CreateTicketArgs.model_validate(arguments)
        except ValidationError as exc:
            return ToolResult.failure(f"Invalid create_ticket arguments: {exc.errors()}")
        url = f"{self._settings.mock_internal_api_url.rstrip('/')}/tickets"
        headers = {
            "X-Internal-Token": self._settings.internal_service_token.get_secret_value(),
            "Idempotency-Key": f"{context.run_id}:{context.tool_call_id}",
        }
        payload = {
            "subject": args.subject,
            "body": args.body,
            "priority": args.priority,
            "requester_email": args.requester_email,
        }
        try:
            response = await self._client.post(
                url,
                json=payload,
                headers=headers,
                timeout=self._settings.tool_timeout_s,
            )
        except httpx.TimeoutException:
            return ToolResult.failure("The ticketing service timed out.")
        except httpx.HTTPError as exc:
            return ToolResult.failure(f"The ticketing service call failed: {type(exc).__name__}")
        if response.status_code >= 400:
            return ToolResult.failure(
                f"The ticketing service returned HTTP {response.status_code}: {response.text[:300]}"
            )
        try:
            data = response.json()
        except ValueError:
            return ToolResult.failure("The ticketing service returned invalid JSON.")
        ticket_id = str(data.get("id") or data.get("ticket_id") or "")
        status = str(data.get("status") or "open")
        return ToolResult.success(
            f"Created ticket {ticket_id or '(no id)'} with status '{status}'.",
            data=data,
        )


__all__ = ["CreateTicketArgs", "CreateTicketTool"]
