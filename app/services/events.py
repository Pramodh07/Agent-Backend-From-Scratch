"""Event append + post-commit Redis publication."""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence
from typing import Any, cast

from redis.asyncio import Redis
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.events import EventType
from app.core.redaction import redact_value
from app.db.models.run_event import RunEvent
from app.repositories.run_events import RunEventRepository


class EventService:
    @staticmethod
    async def append(
        session: AsyncSession,
        *,
        run_id: uuid.UUID,
        event_type: EventType | str,
        payload: dict[str, Any] | None = None,
    ) -> RunEvent:
        safe_payload = cast(dict[str, Any], redact_value(payload or {}))
        return await RunEventRepository.append(
            session, run_id=run_id, event_type=str(event_type), payload=safe_payload
        )

    @staticmethod
    def serialize(event: RunEvent) -> dict[str, Any]:
        return {
            "id": str(event.id),
            "seq": event.seq,
            "type": event.type,
            "payload": event.payload,
            "created_at": event.created_at.isoformat(),
        }

    @staticmethod
    async def publish(redis: Redis, run_id: uuid.UUID, events: Sequence[RunEvent]) -> None:
        """Publish only after the database transaction has committed."""

        channel = f"run:{run_id}"
        for event in events:
            await redis.publish(channel, json.dumps(EventService.serialize(event)))
