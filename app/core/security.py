"""API key generation and verification.

Plaintext keys exist only in the response of the admin CLI. The database stores
a SHA-256 digest plus a short display prefix. Comparison is constant time.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets


def generate_api_key(prefix: str = "sk_live_") -> str:
    return f"{prefix}{secrets.token_urlsafe(32)}"


def hash_api_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def display_prefix(key: str, length: int = 12) -> str:
    return key[:length]


def verify_api_key(plaintext: str, stored_hash: str) -> bool:
    return hmac.compare_digest(hash_api_key(plaintext), stored_hash)
