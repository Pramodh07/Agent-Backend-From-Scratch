"""Canonical request hashing for durable HTTP idempotency keys."""

from __future__ import annotations

import hashlib
import json
import uuid
from typing import Any


def canonical_request_hash(
    *,
    conversation_id: uuid.UUID,
    input_text: str,
    max_steps: int,
    token_budget: int,
    model: str,
) -> str:
    payload: dict[str, Any] = {
        "conversation_id": str(conversation_id),
        "input": input_text,
        "max_steps": max_steps,
        "token_budget": token_budget,
        "model": model,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
