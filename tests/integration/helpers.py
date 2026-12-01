from __future__ import annotations

from app.core.security import display_prefix, generate_api_key, hash_api_key
from app.repositories.api_keys import ApiKeyRepository


async def create_tenant_key(
    session_factory, name: str = "test", *, active: bool = True
) -> tuple[str, str]:
    """Return (plaintext key, key prefix)."""

    key = generate_api_key()
    async with session_factory() as session:
        row = await ApiKeyRepository.create(
            session,
            name=name,
            key_hash=hash_api_key(key),
            prefix=display_prefix(key),
        )
        row.is_active = active
        await session.commit()
    return key, display_prefix(key)


def auth_header(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}
