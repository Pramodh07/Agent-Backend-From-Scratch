from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from prometheus_client import REGISTRY
from redis.exceptions import ConnectionError as RedisConnectionError

from app.core.errors import BadRequest
from app.db.models.run_event import RunEvent
from app.repositories.run_events import RunEventRepository
from app.services.stream import StreamService, parse_last_event_id

RUN_ID = uuid.uuid4()


def _event(seq: int, event_type: str) -> RunEvent:
    return RunEvent(
        id=uuid.uuid4(),
        run_id=RUN_ID,
        seq=seq,
        type=event_type,
        payload={"seq": seq},
        created_at=datetime.now(UTC),
    )


class FakeSession:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc: object) -> bool:
        return False


class FakeSessionFactory:
    def __call__(self) -> FakeSession:
        return FakeSession()


class FakePubSub:
    def __init__(
        self,
        messages: list[dict[str, Any] | None] | None = None,
        *,
        on_get: Any = None,
        fail_gets: bool = False,
        fail_subscribe: bool = False,
    ) -> None:
        self.messages = list(messages or [])
        self.on_get = on_get
        self.fail_gets = fail_gets
        self.fail_subscribe = fail_subscribe
        self.calls: list[str] = []
        self.closed = False

    async def subscribe(self, channel: str) -> None:
        self.calls.append(f"subscribe:{channel}")
        if self.fail_subscribe:
            raise RedisConnectionError("redis gone")

    async def get_message(
        self,
        *,
        ignore_subscribe_messages: bool = True,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> dict[str, Any] | None:
        self.calls.append("get_message")
        if self.on_get is not None:
            self.on_get()
        if self.fail_gets:
            raise RedisConnectionError("redis gone")
        if not self.messages:
            return None
        return self.messages.pop(0)

    async def aclose(self) -> None:
        self.closed = True


class FakeRedis:
    def __init__(self, pubsub: FakePubSub) -> None:
        self._pubsub = pubsub

    def pubsub(self) -> FakePubSub:
        return self._pubsub


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[RunEvent]:
    stored: list[RunEvent] = []

    async def list_after(
        session: object,
        *,
        run_id: uuid.UUID,
        after_seq: int,
        limit: int,
    ) -> list[RunEvent]:
        return [event for event in stored if event.run_id == run_id and event.seq > after_seq][
            : limit + 1
        ]

    monkeypatch.setattr(RunEventRepository, "list_after", staticmethod(list_after))
    return stored


def _message(seq: int, event_type: str) -> dict[str, Any]:
    return {
        "type": "message",
        "data": json.dumps(
            {
                "id": str(uuid.uuid4()),
                "seq": seq,
                "type": event_type,
                "payload": {"seq": seq},
                "created_at": datetime.now(UTC).isoformat(),
            }
        ),
    }


def _ids(frames: list[str]) -> list[int]:
    return [
        int(frame.split("\n", 1)[0].removeprefix("id: "))
        for frame in frames
        if frame.startswith("id: ")
    ]


async def _consume(pubsub: FakePubSub, *, after_seq: int = 0, terminal: bool = False) -> list[str]:
    return [
        frame
        async for frame in StreamService.stream(
            redis=FakeRedis(pubsub),  # type: ignore[arg-type]
            session_factory=FakeSessionFactory(),  # type: ignore[arg-type]
            run_id=RUN_ID,
            after_seq=after_seq,
            keepalive_s=0.01,
            terminal_at_start=terminal,
        )
    ]


async def test_subscribes_before_replay_and_dedupes(events: list[RunEvent]) -> None:
    events.append(_event(1, "run.queued"))
    pubsub = FakePubSub([_message(1, "run.queued"), _message(2, "run.succeeded")])
    frames = await _consume(pubsub)

    assert _ids(frames) == [1, 2]
    assert frames[0].splitlines()[1] == "event: run.queued"
    assert pubsub.calls[0] == f"subscribe:run:{RUN_ID}"
    assert pubsub.closed


async def test_keepalive_then_terminal_closes(events: list[RunEvent]) -> None:
    events.append(_event(1, "run.queued"))
    pubsub = FakePubSub(
        [
            None,
            _message(2, "run.succeeded"),
        ]
    )
    frames = await _consume(pubsub)

    assert ": keepalive\n\n" in frames
    assert _ids(frames) == [1, 2]
    assert pubsub.closed


async def test_terminal_replay_does_not_wait_for_redis(events: list[RunEvent]) -> None:
    events.append(_event(1, "run.succeeded"))
    pubsub = FakePubSub()
    frames = await _consume(pubsub)

    assert _ids(frames) == [1]
    assert "get_message" not in pubsub.calls
    assert pubsub.closed


async def test_terminal_run_with_last_event_id_past_end_closes_immediately(
    events: list[RunEvent],
) -> None:
    events.append(_event(1, "run.succeeded"))
    pubsub = FakePubSub()
    frames = await _consume(pubsub, after_seq=5, terminal=True)

    assert frames == []
    assert pubsub.closed


async def test_gap_is_backfilled_from_database(events: list[RunEvent]) -> None:
    events.append(_event(1, "run.queued"))

    def add_gap() -> None:
        if len(events) == 1:
            events.append(_event(2, "llm.request"))

    pubsub = FakePubSub([_message(3, "run.succeeded")], on_get=add_gap)
    frames = await _consume(pubsub)

    assert _ids(frames) == [1, 2, 3]
    assert [frame.splitlines()[1] for frame in frames] == [
        "event: run.queued",
        "event: llm.request",
        "event: run.succeeded",
    ]


async def test_redis_failure_falls_back_to_database(events: list[RunEvent]) -> None:
    events.append(_event(1, "run.queued"))

    def add_terminal() -> None:
        if len(events) == 1:
            events.append(_event(2, "run.succeeded"))

    pubsub = FakePubSub(on_get=add_terminal, fail_gets=True)
    frames = await _consume(pubsub)

    assert _ids(frames) == [1, 2]
    assert pubsub.closed


async def test_subscribe_failure_falls_back_to_database(events: list[RunEvent]) -> None:
    events.append(_event(1, "run.succeeded"))
    pubsub = FakePubSub(fail_subscribe=True)
    frames = await _consume(pubsub)

    assert _ids(frames) == [1]
    assert pubsub.closed
    assert REGISTRY.get_sample_value("agent_sse_connections_active") == 0


async def test_connection_gauge_tracks_active_streams(events: list[RunEvent]) -> None:
    events.append(_event(1, "run.queued"))
    events.append(_event(2, "run.succeeded"))
    pubsub = FakePubSub()
    before = REGISTRY.get_sample_value("agent_sse_connections_active") or 0.0

    stream = StreamService.stream(
        redis=FakeRedis(pubsub),  # type: ignore[arg-type]
        session_factory=FakeSessionFactory(),  # type: ignore[arg-type]
        run_id=RUN_ID,
        after_seq=0,
        keepalive_s=0.01,
        terminal_at_start=False,
    )
    first = await anext(stream)
    assert first.startswith("id: 1")
    assert REGISTRY.get_sample_value("agent_sse_connections_active") == before + 1

    remainder = [frame async for frame in stream]
    assert _ids(remainder) == [2]
    assert REGISTRY.get_sample_value("agent_sse_connections_active") == before


async def test_malformed_redis_messages_are_ignored(events: list[RunEvent]) -> None:
    events.append(_event(1, "run.queued"))
    pubsub = FakePubSub(
        [
            {"type": "message", "data": "not-json"},
            {"type": "message", "data": 123},
            {"type": "message", "data": "[]"},
            {"type": "message", "data": '{"seq": 2}'},
            {"type": "message", "data": b'{"seq": 2, "type": "run.succeeded"}'},
        ]
    )
    frames = await _consume(pubsub)

    assert _ids(frames) == [1, 2]


async def test_gap_with_missing_rows_still_delivers_live_event(events: list[RunEvent]) -> None:
    events.append(_event(1, "run.queued"))
    pubsub = FakePubSub([_message(3, "run.succeeded")])
    frames = await _consume(pubsub)

    assert _ids(frames) == [1, 3]


def test_parse_last_event_id() -> None:
    assert parse_last_event_id(None) == 0
    assert parse_last_event_id("") == 0
    assert parse_last_event_id("12") == 12
    with pytest.raises(BadRequest):
        parse_last_event_id("abc")
    with pytest.raises(BadRequest):
        parse_last_event_id("-1")
