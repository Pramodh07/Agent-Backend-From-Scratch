"""A small in-memory ticketing service used by the ``create_ticket`` tool.

It intentionally lives outside ``app`` so the production image, migrations and
agent tests do not depend on it. Authentication uses the same internal service
token the worker sends; state is in-memory and resets with the container (this is
a mock, not a durable system of record).
"""

from __future__ import annotations

import asyncio
import hmac
import os
import uuid
from datetime import UTC, datetime
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, HTTPException, Response, status
from pydantic import BaseModel, Field


def require_internal_token(
    x_internal_token: Annotated[str | None, Header(alias="X-Internal-Token")] = None,
) -> None:
    expected = os.getenv("INTERNAL_SERVICE_TOKEN")
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="INTERNAL_SERVICE_TOKEN is not configured",
        )
    if not x_internal_token or not hmac.compare_digest(x_internal_token, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="invalid internal token"
        )


AuthDep = Annotated[None, Depends(require_internal_token)]


class TicketCreate(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=5000)
    priority: Literal["low", "medium", "high"] = "medium"
    requester_email: str | None = Field(default=None, max_length=320)


class Ticket(TicketCreate):
    id: str
    status: Literal["open", "closed"] = "open"
    created_at: datetime


class TicketStore:
    def __init__(self) -> None:
        self._tickets: dict[str, Ticket] = {}
        self._idempotency: dict[str, str] = {}
        self._lock = asyncio.Lock()

    async def create(self, payload: TicketCreate, key: str | None) -> tuple[Ticket, bool]:
        async with self._lock:
            if key and key in self._idempotency:
                return self._tickets[self._idempotency[key]], False
            ticket = Ticket(
                id=f"TKT-{uuid.uuid4().hex[:10].upper()}",
                status="open",
                created_at=datetime.now(UTC),
                **payload.model_dump(),
            )
            self._tickets[ticket.id] = ticket
            if key:
                self._idempotency[key] = ticket.id
            return ticket, True

    async def get(self, ticket_id: str) -> Ticket | None:
        return self._tickets.get(ticket_id)

    async def list(self, limit: int) -> list[Ticket]:
        tickets = sorted(self._tickets.values(), key=lambda item: item.created_at)
        return tickets[:limit]


def create_app() -> FastAPI:
    app = FastAPI(title="Mock Ticketing API", version="1.0.0")
    store = TicketStore()
    app.state.store = store

    @app.get("/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/tickets", response_model=Ticket)
    async def create_ticket(
        payload: TicketCreate,
        response: Response,
        _auth: AuthDep,
        idempotency_key: Annotated[str | None, Header(alias="Idempotency-Key")] = None,
    ) -> Ticket:
        ticket, created = await store.create(payload, idempotency_key)
        response.status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return ticket

    @app.get("/tickets", response_model=list[Ticket])
    async def list_tickets(_auth: AuthDep, limit: int = 50) -> list[Ticket]:
        return await store.list(max(1, min(limit, 200)))

    @app.get("/tickets/{ticket_id}", response_model=Ticket)
    async def get_ticket(ticket_id: str, _auth: AuthDep) -> Ticket:
        ticket = await store.get(ticket_id)
        if ticket is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ticket not found")
        return ticket

    @app.post("/tickets/{ticket_id}/close", response_model=Ticket)
    async def close_ticket(ticket_id: str, _auth: AuthDep) -> Ticket:
        ticket = await store.get(ticket_id)
        if ticket is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="ticket not found")
        ticket.status = "closed"
        return ticket

    return app


app = create_app()


__all__ = ["TicketStore", "create_app", "require_internal_token"]
