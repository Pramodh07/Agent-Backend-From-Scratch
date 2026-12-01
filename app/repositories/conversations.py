"""Conversation and message data access."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import and_, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.pagination import Cursor
from app.db.models.conversation import Conversation
from app.db.models.message import Message


class ConversationRepository:
    @staticmethod
    async def create(session: AsyncSession, *, api_key_id: uuid.UUID, title: str) -> Conversation:
        conversation = Conversation(api_key_id=api_key_id, title=title)
        session.add(conversation)
        await session.flush()
        await session.refresh(conversation)
        return conversation

    @staticmethod
    async def get_owned(
        session: AsyncSession, *, api_key_id: uuid.UUID, conversation_id: uuid.UUID
    ) -> Conversation | None:
        result = await session.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.api_key_id == api_key_id,
            )
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def list_page(
        session: AsyncSession,
        *,
        api_key_id: uuid.UUID,
        cursor: Cursor | None,
        limit: int,
    ) -> list[Conversation]:
        stmt = (
            select(Conversation)
            .where(Conversation.api_key_id == api_key_id)
            .order_by(Conversation.created_at.desc(), Conversation.id.desc())
            .limit(limit + 1)
        )
        if cursor is not None:
            stmt = stmt.where(
                or_(
                    Conversation.created_at < cursor.created_at,
                    and_(
                        Conversation.created_at == cursor.created_at,
                        Conversation.id < cursor.id,
                    ),
                )
            )
        result = await session.execute(stmt)
        return list(result.scalars().all())

    @staticmethod
    async def add_message(
        session: AsyncSession, *, conversation_id: uuid.UUID, role: str, content: str
    ) -> Message:
        message = Message(conversation_id=conversation_id, role=role, content=content)
        session.add(message)
        await session.execute(
            update(Conversation)
            .where(Conversation.id == conversation_id)
            .values(updated_at=func.now())
        )
        await session.flush()
        await session.refresh(message)
        return message

    @staticmethod
    async def list_messages_page(
        session: AsyncSession,
        *,
        conversation_id: uuid.UUID,
        cursor: Cursor | None,
        limit: int,
    ) -> list[Message]:
        stmt = (
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.asc(), Message.id.asc())
            .limit(limit + 1)
        )
        if cursor is not None:
            stmt = stmt.where(
                or_(
                    Message.created_at > cursor.created_at,
                    and_(
                        Message.created_at == cursor.created_at,
                        Message.id > cursor.id,
                    ),
                )
            )
        result = await session.execute(stmt)
        return list(result.scalars().all())

    @staticmethod
    async def list_recent_messages(
        session: AsyncSession, *, conversation_id: uuid.UUID, limit: int
    ) -> list[Message]:
        result = await session.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(limit)
        )
        return list(reversed(list(result.scalars().all())))

    @staticmethod
    async def set_summary(
        session: AsyncSession,
        *,
        conversation_id: uuid.UUID,
        summary: str,
        updated_at: datetime | None = None,
    ) -> None:
        values: dict[str, object] = {"summary": summary, "updated_at": func.now()}
        if updated_at is not None:
            values["updated_at"] = updated_at
        await session.execute(
            update(Conversation).where(Conversation.id == conversation_id).values(**values)
        )
