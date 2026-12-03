"""End-to-end demo client for the agent backend.

The demo talks to a running API over HTTP only: it authenticates, creates a
conversation, submits a run, consumes the server-sent event stream and approves
the write tool when the agent asks for it. It deliberately imports nothing from
``app`` so it doubles as a minimal, copyable example of the public contract.

Run it with ``python -m app.demo --api-key sk_live_...`` or ``make demo`` after
``make up``. The offline fake LLM script in ``demo/fake_llm_script.json`` makes
the run deterministic and needs no provider key.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, cast

import httpx

TERMINAL_EVENTS = frozenset({"run.succeeded", "run.failed", "run.cancelled"})
EventCallback = Callable[[dict[str, Any]], Awaitable[None]]


class DemoError(RuntimeError):
    """A fatal, user-facing demo failure."""


class _StopStream(Exception):
    """Raised to close the SSE stream early (for example before an approval)."""


@dataclass(frozen=True, slots=True)
class DemoOptions:
    base_url: str
    api_key: str
    auto_approve: bool
    timeout_s: float


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.demo",
        description="Create a conversation, run the agent and stream its events.",
    )
    parser.add_argument(
        "--base-url",
        default=os.getenv("DEMO_BASE_URL", "http://127.0.0.1:8000"),
        help="API base URL (default: %(default)s)",
    )
    parser.add_argument(
        "--api-key",
        default=os.getenv("DEMO_API_KEY"),
        help="API key (default: DEMO_API_KEY environment variable)",
    )
    parser.add_argument(
        "--no-auto-approve",
        action="store_false",
        dest="auto_approve",
        help="Stop at the first approval request instead of approving it",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=120.0,
        help="Read timeout in seconds for the event stream (default: %(default)s)",
    )
    return parser


def options_from_args(args: argparse.Namespace) -> DemoOptions:
    api_key = args.api_key or os.getenv("DEMO_API_KEY")
    if not api_key:
        raise DemoError(
            "No API key. Pass --api-key or set DEMO_API_KEY. Create one with:\n"
            "  docker compose exec api python -m app.cli create-api-key --name demo"
        )
    base_url = str(args.base_url).rstrip("/")
    if not base_url.startswith(("http://", "https://")):
        raise DemoError("--base-url must start with http:// or https://")
    timeout_s = float(args.timeout)
    if timeout_s <= 0:
        raise DemoError("--timeout must be positive")
    return DemoOptions(
        base_url=base_url,
        api_key=str(api_key),
        auto_approve=bool(args.auto_approve),
        timeout_s=timeout_s,
    )


def _headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"}


def _short(response: httpx.Response) -> str:
    return response.text[:400].replace("\n", " ")


def _decode(response: httpx.Response, method: str, url: str) -> dict[str, Any]:
    if response.status_code >= 400:
        raise DemoError(f"{method} {url} -> HTTP {response.status_code}: {_short(response)}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise DemoError(f"{method} {url} returned invalid JSON") from exc
    if not isinstance(payload, dict):
        raise DemoError(f"{method} {url} returned a non-object JSON body")
    return cast(dict[str, Any], payload)


async def get_json(client: httpx.AsyncClient, url: str) -> dict[str, Any]:
    return _decode(await client.get(url), "GET", url)


async def post_json(
    client: httpx.AsyncClient,
    url: str,
    body: dict[str, Any],
    *,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    return _decode(await client.post(url, json=body, headers=extra_headers), "POST", url)


async def iter_sse_events(response: httpx.Response) -> AsyncIterator[dict[str, Any]]:
    """Yield parsed ``data:`` JSON objects from an SSE response."""

    buffer: list[str] = []
    async for line in response.aiter_lines():
        if line == "":
            if not buffer:
                continue
            data_lines = [raw[5:].lstrip() for raw in buffer if raw.startswith("data:")]
            buffer.clear()
            if not data_lines:
                continue
            try:
                payload = json.loads("\n".join(data_lines))
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                yield cast(dict[str, Any], payload)
            continue
        if line.startswith(":"):
            continue
        buffer.append(line)


def format_event(event: dict[str, Any]) -> str:
    seq = str(event.get("seq", "?")).rjust(3)
    event_type = str(event.get("type", "unknown"))
    payload = event.get("payload")
    details = ""
    if isinstance(payload, dict):
        if event_type == "llm.response":
            tool_calls = payload.get("tool_calls")
            count = len(tool_calls) if isinstance(tool_calls, list) else 0
            details = f"tool_calls={count}"
        elif event_type in {"tool.started", "tool.succeeded", "tool.failed"}:
            details = str(payload.get("tool") or "")
        elif event_type == "approval.required":
            details = f"approval_id={payload.get('approval_id')}"
        elif event_type == "run.succeeded":
            details = "final answer ready"
    return f"[{seq}] {event_type}" + (f" ({details})" if details else "")


async def run_demo(options: DemoOptions) -> int:
    timeout = httpx.Timeout(options.timeout_s, connect=10.0)
    async with httpx.AsyncClient(
        base_url=options.base_url,
        headers=_headers(options.api_key),
        timeout=timeout,
    ) as client:
        identity = await get_json(client, "/v1/whoami")
        print(f"Authenticated as {identity.get('name')} (prefix {identity.get('prefix')})")

        conversation = await post_json(client, "/v1/conversations", {"title": "Agent backend demo"})
        conversation_id = str(conversation["id"])
        print(f"Conversation: {conversation_id}")

        run = await post_json(
            client,
            f"/v1/conversations/{conversation_id}/runs",
            {
                "input": (
                    "Find guidance for a password reset and create a follow-up support ticket."
                )
            },
            extra_headers={"Idempotency-Key": f"demo-{uuid.uuid4().hex}"},
        )
        run_id = str(run["run_id"])
        print(f"Run: {run_id} (status {run.get('status')})\n")

        approved = False

        async def on_event(event: dict[str, Any]) -> None:
            nonlocal approved
            print(format_event(event))
            if event.get("type") != "approval.required":
                return
            payload = event.get("payload")
            approval_id = str(payload.get("approval_id")) if isinstance(payload, dict) else ""
            if not options.auto_approve:
                print(
                    "\nRun is waiting for approval. Approve it with:\n"
                    f"  curl -X POST {options.base_url}/v1/approvals/{approval_id}/decision "
                    '-H "Authorization: Bearer $DEMO_API_KEY" '
                    '-H "Content-Type: application/json" '
                    '-d \'{"decision": "approve"}\'\n'
                )
                raise _StopStream
            decision = await post_json(
                client,
                f"/v1/approvals/{approval_id}/decision",
                {"decision": "approve", "reason": "demo auto-approval"},
            )
            approved = True
            status = decision.get("run_status")
            print(f"   -> approved {approval_id} (run {status})\n")

        try:
            async with client.stream(
                "GET",
                f"/v1/runs/{run_id}/stream",
                headers={"Accept": "text/event-stream"},
            ) as response:
                if response.status_code >= 400:
                    raise DemoError(
                        f"GET stream -> HTTP {response.status_code}: {_short(response)}"
                    )
                async for event in iter_sse_events(response):
                    await on_event(event)
                    if event.get("type") in TERMINAL_EVENTS:
                        break
        except _StopStream:
            return 0

        final = await get_json(client, f"/v1/runs/{run_id}")
        summary = {
            "status": final.get("status"),
            "tokens_in": final.get("tokens_in"),
            "tokens_out": final.get("tokens_out"),
            "cost_usd": final.get("cost_usd"),
            "result": final.get("result"),
            "error": final.get("error"),
            "approved_write_tool": approved,
        }
        print("\nRun summary:")
        print(json.dumps(summary, indent=2, sort_keys=True))
        return 0 if final.get("status") == "succeeded" else 1


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        options = options_from_args(args)
        return asyncio.run(run_demo(options))
    except DemoError as exc:
        print(f"demo failed: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
