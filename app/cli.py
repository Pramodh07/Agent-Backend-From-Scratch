"""Admin CLI. The only place a plaintext API key is ever printed."""

from __future__ import annotations

import argparse
import asyncio
import sys

from app.core.config import get_settings
from app.core.security import display_prefix, generate_api_key, hash_api_key
from app.db.session import create_engine, create_session_factory
from app.repositories.api_keys import ApiKeyRepository


async def create_api_key(name: str) -> tuple[str, str]:
    settings = get_settings()
    key = generate_api_key(settings.api_key_prefix)
    engine = create_engine(settings.database_url)
    factory = create_session_factory(engine)
    try:
        async with factory() as session:
            api_key = await ApiKeyRepository.create(
                session,
                name=name,
                key_hash=hash_api_key(key),
                prefix=display_prefix(key, len(settings.api_key_prefix) + 4),
            )
            await session.commit()
            return key, str(api_key.id)
    finally:
        await engine.dispose()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli", description="Agent Backend admin")
    sub = parser.add_subparsers(dest="command", required=True)
    create = sub.add_parser("create-api-key", help="Create an API key and print it once")
    create.add_argument("--name", required=True, help="Human-readable key name")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "create-api-key":
        key, key_id = asyncio.run(create_api_key(args.name))
        print(f"API key created (id={key_id}, name={args.name})")
        print(key)
        print("Store it now: only the SHA-256 hash is persisted.")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
