"""Conversation application service."""

from __future__ import annotations

import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.guardrails.input import sanitize_title
from app.core.errors import NotFound
from app.core.pagination import decode_cursor, encode_cursor
from app.db.models.api_key import ApiKey
from app.db.models.conversation import Conversation
from app.db.models.message import Message
from app.repositories.conversations import ConversationRepository


class ConversationService:
    @staticmethod
    async def create(session: AsyncSession, *, api_key: ApiKey, title: str | None) -> Conversation:
        cleaned = sanitize_title(title)
        conversation = await ConversationRepository.create(
            session, api_key_id=api_key.id, title=cleaned
        )
        await session.commit()
        await session.refresh(conversation)
        return conversation

    @staticmethod
    async def list_page(
        session: AsyncSession,
        *,
        api_key: ApiKey,
        cursor: str | None,
        limit: int,
    ) -> tuple[list[Conversation], str | None]:
        parsed = decode_cursor(cursor) if cursor else None
        rows = await ConversationRepository.list_page(
            session,
            api_key_id=api_key.id,
            cursor=parsed,
            limit=limit,
        )
        page = rows[:limit]
        next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None
        return page, next_cursor

    @staticmethod
    async def get_detail(
        session: AsyncSession,
        *,
        api_key: ApiKey,
        conversation_id: uuid.UUID,
        cursor: str | None,
        limit: int,
    ) -> tuple[Conversation, list[Message], str | None]:
        conversation = await ConversationRepository.get_owned(
            session, api_key_id=api_key.id, conversation_id=conversation_id
        )
        if conversation is None:
            raise NotFound("Conversation not found")
        parsed = decode_cursor(cursor) if cursor else None
        rows = await ConversationRepository.list_messages_page(
            session,
            conversation_id=conversation_id,
            cursor=parsed,
            limit=limit,
        )
        page = rows[:limit]
        next_cursor = encode_cursor(page[-1].created_at, page[-1].id) if len(rows) > limit else None
        return conversation, page, next_cursor

    @staticmethod
    async def ensure_owned(
        session: AsyncSession, *, api_key: ApiKey, conversation_id: uuid.UUID
    ) -> Conversation:
        conversation = await ConversationRepository.get_owned(
            session, api_key_id=api_key.id, conversation_id=conversation_id
        )
        if conversation is None:
            raise NotFound("Conversation not found")
        return conversation
