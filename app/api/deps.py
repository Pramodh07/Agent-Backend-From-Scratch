"""FastAPI dependencies: authentication, DB session access, pagination."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import RateLimited, Unauthorized
from app.core.logging import bind_log_context
from app.core.security import hash_api_key
from app.db.models.api_key import ApiKey
from app.db.session import get_session
from app.repositories.api_keys import ApiKeyRepository
from app.services.rate_limit import RateLimiter

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def get_request_id(request: Request) -> str:
    value = getattr(request.state, "request_id", None)
    return str(value) if value else "unknown"


def _extract_key(request: Request) -> str:
    header = request.headers.get("authorization")
    if header:
        parts = header.split()
        if len(parts) == 2 and parts[0].lower() == "bearer" and parts[1]:
            return parts[1]
        raise Unauthorized()
    settings = request.app.state.settings
    if settings.sse_allow_query_auth and request.url.path.endswith("/stream"):
        query_key = request.query_params.get("api_key")
        if query_key:
            return query_key
    raise Unauthorized()


async def get_current_api_key(
    request: Request,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> ApiKey:
    plaintext = _extract_key(request)
    api_key = await ApiKeyRepository.get_by_hash(session, hash_api_key(plaintext))
    if api_key is None or not api_key.is_active:
        raise Unauthorized()

    settings = request.app.state.settings
    limit = await RateLimiter.check(
        request.app.state.redis,
        key=str(api_key.id),
        limit=settings.rate_limit_per_minute,
    )
    if not limit.allowed:
        raise RateLimited("Rate limit exceeded; retry later", retry_after=limit.retry_after_s)

    await ApiKeyRepository.touch(session, api_key)
    await session.commit()
    request.state.api_key = api_key
    bind_log_context(api_key_id=api_key.prefix)
    return api_key


ApiKeyDep = Annotated[ApiKey, Depends(get_current_api_key)]
