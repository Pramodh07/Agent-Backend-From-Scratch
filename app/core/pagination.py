"""Opaque keyset pagination cursors for time-ordered resources."""

from __future__ import annotations

import base64
import binascii
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from app.core.errors import BadRequest


@dataclass(frozen=True, slots=True)
class Cursor:
    created_at: datetime
    id: uuid.UUID


def encode_cursor(created_at: datetime, resource_id: uuid.UUID) -> str:
    raw = f"{created_at.isoformat()}|{resource_id}".encode()
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def decode_cursor(value: str) -> Cursor:
    try:
        padded = value + "=" * (-len(value) % 4)
        raw = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
        timestamp, separator, identifier = raw.partition("|")
        if not separator:
            raise ValueError("missing separator")
        created_at = datetime.fromisoformat(timestamp)
        if created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=UTC)
        return Cursor(created_at=created_at, id=uuid.UUID(identifier))
    except (ValueError, UnicodeDecodeError, binascii.Error) as exc:
        raise BadRequest("Invalid pagination cursor", code="invalid_cursor") from exc
