from __future__ import annotations

import httpx
import pytest

from app.demo import (
    DemoError,
    build_parser,
    format_event,
    iter_sse_events,
    options_from_args,
)


def test_format_event_includes_useful_detail() -> None:
    assert (
        format_event({"seq": 3, "type": "tool.succeeded", "payload": {"tool": "web_search"}})
        == "[  3] tool.succeeded (web_search)"
    )
    assert (
        format_event(
            {
                "seq": 9,
                "type": "approval.required",
                "payload": {"approval_id": "abc"},
            }
        )
        == "[  9] approval.required (approval_id=abc)"
    )
    assert format_event({"seq": 1, "type": "run.queued", "payload": {}}) == "[  1] run.queued"


async def test_iter_sse_events_parses_frames_and_ignores_comments() -> None:
    body = (
        b'id: 1\nevent: run.queued\ndata: {"seq":1,"type":"run.queued"}\n\n'
        b": keepalive\n\n"
        b'id: 2\nevent: run.started\ndata: {"seq":2,"type":"run.started"}\n\n'
        b"event: ignored-no-data\n\n"
    )
    response = httpx.Response(200, content=body)
    events = [event async for event in iter_sse_events(response)]
    assert [event["type"] for event in events] == ["run.queued", "run.started"]


def test_options_require_an_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEMO_API_KEY", raising=False)
    args = build_parser().parse_args([])
    with pytest.raises(DemoError):
        options_from_args(args)


def test_options_reject_a_non_http_base_url() -> None:
    args = build_parser().parse_args(["--api-key", "k", "--base-url", "ftp://example.com"])
    with pytest.raises(DemoError):
        options_from_args(args)


def test_options_accept_an_explicit_key() -> None:
    args = build_parser().parse_args(
        ["--api-key", "sk_test", "--no-auto-approve", "--timeout", "5"]  # pragma: allowlist secret
    )
    options = options_from_args(args)
    assert options.api_key == "sk_test"  # pragma: allowlist secret
    assert options.auto_approve is False
    assert options.timeout_s == 5
    assert options.base_url.startswith("http")
