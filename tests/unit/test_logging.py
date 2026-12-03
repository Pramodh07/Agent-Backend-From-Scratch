from __future__ import annotations

import json
from typing import Any

import pytest
import structlog
from starlette.types import Message, Scope

from app.core.logging import (
    bind_log_context,
    clear_log_context,
    configure_logging,
    get_logger,
)
from app.core.middleware import RequestContextMiddleware


@pytest.fixture(autouse=True)
def restore_logging():
    configure_logging("WARNING")
    clear_log_context()
    yield
    configure_logging("WARNING")
    clear_log_context()


def test_bound_context_is_emitted_and_redacted(capsys: pytest.CaptureFixture[str]) -> None:
    configure_logging("INFO")
    bind_log_context(request_id="req-1", run_id="run-1")
    get_logger("test").info(
        "run.step",
        secret="sk_live_abc12345",  # pragma: allowlist secret
    )
    clear_log_context()

    out = capsys.readouterr().out
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["event"] == "run.step"
    assert payload["request_id"] == "req-1"
    assert payload["run_id"] == "run-1"
    assert payload["secret"] == "[REDACTED:api_key]"
    assert "sk_live_" not in out


async def test_request_middleware_binds_and_clears_context(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging("INFO")

    async def inner(scope: Scope, receive: Any, send: Any) -> None:
        get_logger("test").info("inside.request")
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    middleware = RequestContextMiddleware(inner)
    sent: list[Message] = []

    async def send(message: Message) -> None:
        sent.append(message)

    async def receive() -> Message:
        return {"type": "http.request", "body": b"", "more_body": False}

    scope: Scope = {
        "type": "http",
        "method": "GET",
        "path": "/v1/example",
        "headers": [(b"x-request-id", b"req-123")],
        "state": {},
    }
    await middleware(scope, receive, send)

    out = capsys.readouterr().out
    payloads = [json.loads(line) for line in out.strip().splitlines()]
    inside = next(item for item in payloads if item["event"] == "inside.request")
    completed = next(item for item in payloads if item["event"] == "request.completed")
    assert inside["request_id"] == "req-123"
    assert completed["status_code"] == 200
    assert completed["path"] == "/v1/example"
    assert structlog.contextvars.get_contextvars() == {}
    assert sent[0]["type"] == "http.response.start"
    headers = dict(sent[0]["headers"])
    assert headers[b"x-request-id"] == b"req-123"
