"""SSRF-aware URL validation.

A URL is only fetched when it uses http(s), carries no embedded credentials,
targets a standard port, and every address its hostname resolves to is globally
routable. Link-local, loopback, private, multicast and reserved ranges are all
blocked, including IPv6-mapped IPv4 forms and cloud metadata addresses.

DNS is resolved and validated per hop by the fetcher so a redirect cannot smuggle
in a private destination. The residual DNS-rebinding window between validation
and connection is documented in ``docs/DECISIONS.md`` (D13).
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

Resolver = Callable[[str, int], Awaitable[list[str]]]

_BLOCKED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
}
_BLOCKED_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")
_DEFAULT_PORTS = {"http": 80, "https": 443}
_MAX_URL_LENGTH = 2048
_ALLOWED_PORTS = frozenset({80, 443})


class URLPolicyError(ValueError):
    """A URL failed the SSRF or scheme policy."""


def _is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        return _is_public(ip.ipv4_mapped)
    return ip.is_global


def _check_hostname(hostname: str) -> None:
    lowered = hostname.strip().lower().rstrip(".")
    if not lowered:
        raise URLPolicyError("URL has no hostname.")
    if lowered in _BLOCKED_HOSTNAMES or lowered.endswith(_BLOCKED_SUFFIXES):
        raise URLPolicyError(f"Host '{hostname}' is not allowed.")
    try:
        literal = ipaddress.ip_address(lowered)
    except ValueError:
        return
    if not _is_public(literal):
        raise URLPolicyError(f"IP address '{hostname}' is not publicly routable.")


async def _default_resolver(hostname: str, port: int) -> list[str]:
    try:
        infos = await asyncio.to_thread(socket.getaddrinfo, hostname, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise URLPolicyError(f"Host '{hostname}' could not be resolved.") from exc
    return sorted({str(info[4][0]) for info in infos})


async def validate_public_url(url: str, *, resolver: Resolver | None = None) -> str:
    """Return ``url`` if it is safe to fetch, otherwise raise ``URLPolicyError``."""

    if not isinstance(url, str) or not url.strip():
        raise URLPolicyError("URL must be a non-empty string.")
    if len(url) > _MAX_URL_LENGTH:
        raise URLPolicyError(f"URL exceeds the {_MAX_URL_LENGTH} character limit.")

    try:
        parts = urlsplit(url.strip())
    except ValueError as exc:
        raise URLPolicyError(f"URL could not be parsed: {exc}") from exc
    scheme = parts.scheme.lower()
    if scheme not in _DEFAULT_PORTS:
        raise URLPolicyError("Only http and https URLs are allowed.")
    if parts.username or parts.password:
        raise URLPolicyError("URLs with embedded credentials are not allowed.")

    hostname = parts.hostname
    if hostname is None:
        raise URLPolicyError("URL has no hostname.")
    _check_hostname(hostname)

    try:
        port = parts.port or _DEFAULT_PORTS[scheme]
    except ValueError as exc:
        raise URLPolicyError("URL has an invalid port.") from exc
    if port not in _ALLOWED_PORTS:
        raise URLPolicyError(f"Port {port} is not allowed; use 80 or 443.")

    resolve = resolver or _default_resolver
    addresses = await resolve(hostname, port)
    if not addresses:
        raise URLPolicyError(f"Host '{hostname}' did not resolve to any address.")
    for address in addresses:
        try:
            parsed = ipaddress.ip_address(address)
        except ValueError as exc:
            raise URLPolicyError(f"Host '{hostname}' resolved to an invalid address.") from exc
        if not _is_public(parsed):
            raise URLPolicyError(f"Host '{hostname}' resolves to a non-public address ({address}).")
    return url.strip()


__all__ = ["Resolver", "URLPolicyError", "validate_public_url"]
