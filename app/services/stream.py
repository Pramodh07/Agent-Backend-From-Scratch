"""Server-Sent Events stream for a run's durable event log.

The stream subscribes to Redis *before* replaying the database so no event can
fall between replay and live delivery. Duplicates (an event that is both in the
replay window and in the Redis buffer) are removed by ``seq``. If Redis is
unavailable or a publication is lost, the keepalive timeout also polls the
database so the stream remains correct.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any, cast

from redis.asyncio import Redis
from redis.asyncio.client import PubSub
from redis.exceptions import RedisError

from app.agent.events import TERMINAL_EVENT_TYPES
from app.core.errors import BadRequest
from app.core.logging import get_logger
from app.core.metrics import SSE_CONNECTIONS_ACTIVE
from app.db.models.run_event import RunEvent
from app.db.session import SessionFactory
from app.repositories.run_events import RunEventRepository
from app.services.events import EventService

_log = get_logger(__name__)

_BATCH_SIZE = 500
_KEEPALIVE_FRAME = ": keepalive\n\n"


def _format_data(data: dict[str, Any]) -> str:
    return (
        f"id: {data['seq']}\n"
        f"event: {data['type']}\n"
        f"data: {json.dumps(data, separators=(',', ':'), default=str)}\n\n"
    )


def _format_event(event: RunEvent) -> str:
    return _format_data(EventService.serialize(event))


class StreamService:
    @staticmethod
    async def stream(
        *,
        redis: Redis,
        session_factory: SessionFactory,
        run_id: uuid.UUID,
        after_seq: int,
        keepalive_s: float,
        terminal_at_start: bool,
    ) -> AsyncIterator[str]:
        channel = f"run:{run_id}"
        pubsub: PubSub = redis.pubsub()
        pubsub_ok = True
        last_seq = after_seq
        SSE_CONNECTIONS_ACTIVE.inc()
        try:
            try:
                await pubsub.subscribe(channel)
            except RedisError:
                # The database is still authoritative, so a dead Redis must
                # not kill an already-authenticated stream.
                pubsub_ok = False
                _log.warning("stream.redis_unavailable", run_id=str(run_id))

            # Replay from the durable log first. The subscription is already
            # active, so events committed during this loop are buffered and
            # deduplicated below.
            while True:
                events = await StreamService._fetch_events(
                    session_factory, run_id=run_id, after_seq=last_seq
                )
                if not events:
                    break
                for event in events:
                    yield _format_event(event)
                    last_seq = event.seq
                    if event.type in TERMINAL_EVENT_TYPES:
                        return
                if len(events) < _BATCH_SIZE:
                    break

            if terminal_at_start:
                return

            while True:
                message: dict[str, Any] | None = None
                if pubsub_ok:
                    try:
                        message = await pubsub.get_message(
                            ignore_subscribe_messages=True, timeout=keepalive_s
                        )
                    except RedisError:
                        pubsub_ok = False
                        _log.warning("stream.redis_unavailable", run_id=str(run_id))

                batches: list[dict[str, Any]] = []
                if message is not None:
                    parsed = StreamService._parse_message(message)
                    if parsed is not None:
                        batches.append(parsed)
                    while True:
                        extra = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0)
                        if extra is None:
                            break
                        parsed_extra = StreamService._parse_message(extra)
                        if parsed_extra is not None:
                            batches.append(parsed_extra)

                if batches:
                    for data in batches:
                        seq = int(data["seq"])
                        if seq <= last_seq:
                            continue
                        if seq > last_seq + 1:
                            # A live publication is ahead of what we have
                            # emitted, usually because a Redis message was
                            # lost. Backfill from the durable log first.
                            async for event in StreamService._backfill(
                                session_factory,
                                run_id=run_id,
                                after_seq=last_seq,
                                target_seq=seq,
                            ):
                                yield _format_event(event)
                                last_seq = event.seq
                        yield _format_data(data)
                        last_seq = seq
                        if str(data["type"]) in TERMINAL_EVENT_TYPES:
                            return
                    continue

                # Timeout or Redis failure: the database is the authority.
                events = await StreamService._fetch_events(
                    session_factory, run_id=run_id, after_seq=last_seq
                )
                if events:
                    for event in events:
                        yield _format_event(event)
                        last_seq = event.seq
                        if event.type in TERMINAL_EVENT_TYPES:
                            return
                    continue
                yield _KEEPALIVE_FRAME
        finally:
            SSE_CONNECTIONS_ACTIVE.dec()
            try:
                await cast(Any, pubsub).aclose()
            except RedisError:  # pragma: no cover - close is best effort
                _log.warning("stream.pubsub_close_failed", run_id=str(run_id))

    @staticmethod
    async def _fetch_events(
        session_factory: SessionFactory,
        *,
        run_id: uuid.UUID,
        after_seq: int,
    ) -> list[RunEvent]:
        async with session_factory() as session:
            rows = await RunEventRepository.list_after(
                session, run_id=run_id, after_seq=after_seq, limit=_BATCH_SIZE
            )
        return rows[:_BATCH_SIZE]

    @staticmethod
    async def _backfill(
        session_factory: SessionFactory,
        *,
        run_id: uuid.UUID,
        after_seq: int,
        target_seq: int,
    ) -> AsyncIterator[RunEvent]:
        last_seq = after_seq
        while last_seq + 1 < target_seq:
            events = await StreamService._fetch_events(
                session_factory, run_id=run_id, after_seq=last_seq
            )
            if not events:
                return
            for event in events:
                if event.seq >= target_seq:
                    return
                yield event
                last_seq = event.seq

    @staticmethod
    def _parse_message(message: dict[str, Any]) -> dict[str, Any] | None:
        raw = message.get("data")
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        if not isinstance(raw, str):
            return None
        try:
            data = cast(dict[str, Any], json.loads(raw))
        except (TypeError, ValueError):
            return None
        if not isinstance(data, dict) or "seq" not in data or "type" not in data:
            return None
        return data


def parse_last_event_id(value: str | None) -> int:
    if value is None or value == "":
        return 0
    try:
        seq = int(value)
    except ValueError as exc:
        raise BadRequest("Last-Event-ID must be a non-negative integer") from exc
    if seq < 0:
        raise BadRequest("Last-Event-ID must be a non-negative integer")
    return seq


__all__ = ["StreamService", "parse_last_event_id"]
