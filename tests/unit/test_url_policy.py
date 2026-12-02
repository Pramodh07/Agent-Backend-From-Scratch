from __future__ import annotations

import ipaddress

import pytest

from app.agent.guardrails.url_policy import (
    Resolver,
    URLPolicyError,
    _is_public,
    validate_public_url,
)


def _resolver_to(*addresses: str) -> Resolver:
    async def resolve(hostname: str, port: int) -> list[str]:
        return list(addresses)

    return resolve


async def _failing_resolver(hostname: str, port: int) -> list[str]:
    return []


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/",
        "https://example.com/path?q=1",
        "http://93.184.216.34/",
        "http://example.com:80/",
        "https://example.com:443/",
    ],
)
async def test_public_urls_are_accepted(url: str) -> None:
    resolver = _resolver_to("93.184.216.34", "2606:2800:220:1:248:1893:25c8:1946")
    assert await validate_public_url(url, resolver=resolver) == url


async def test_url_is_trimmed() -> None:
    resolver = _resolver_to("93.184.216.34")
    assert await validate_public_url("  https://example.com  ", resolver=resolver) == (
        "https://example.com"
    )


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com/file",
        "file:///etc/passwd",
        "data:text/html,hello",
        "javascript:alert(1)",
        "gopher://example.com",
        "//example.com/path",
    ],
)
async def test_non_http_schemes_are_rejected(url: str) -> None:
    resolver = _resolver_to("93.184.216.34")
    with pytest.raises(URLPolicyError, match="Only http and https"):
        await validate_public_url(url, resolver=resolver)


@pytest.mark.parametrize(
    "url",
    [
        "https://user:pass@example.com/",  # pragma: allowlist secret
        "https://user@example.com/",
    ],
)
async def test_embedded_credentials_are_rejected(url: str) -> None:
    resolver = _resolver_to("93.184.216.34")
    with pytest.raises(URLPolicyError, match="credentials"):
        await validate_public_url(url, resolver=resolver)


@pytest.mark.parametrize(
    "hostname",
    [
        "localhost",
        "LOCALHOST",
        "localhost.localdomain",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
        "app.localhost",
        "printer.local",
        "internal.internal",
        "something.home.arpa",
    ],
)
async def test_internal_hostnames_are_rejected(hostname: str) -> None:
    resolver = _resolver_to("93.184.216.34")
    with pytest.raises(URLPolicyError):
        await validate_public_url(f"http://{hostname}/", resolver=resolver)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.0.1",
        "192.168.1.1",
        "169.254.169.254",
        "0.0.0.0",
        "100.64.0.1",
        "::1",
        "fd00::1",
        "fe80::1",
        "::ffff:127.0.0.1",
    ],
)
async def test_non_public_literal_addresses_are_rejected(address: str) -> None:
    resolver = _resolver_to(address)
    host = f"[{address}]" if ":" in address else address
    with pytest.raises(URLPolicyError, match="not publicly routable"):
        await validate_public_url(f"http://{host}/", resolver=resolver)


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.1.2.3",
        "169.254.169.254",
        "::1",
        "fd00::1",
        "::ffff:10.0.0.1",
    ],
)
async def test_resolver_returning_private_address_is_rejected(address: str) -> None:
    resolver = _resolver_to(address)
    with pytest.raises(URLPolicyError, match="non-public address"):
        await validate_public_url("https://example.com/", resolver=resolver)


async def test_one_private_address_among_public_is_rejected() -> None:
    resolver = _resolver_to("93.184.216.34", "127.0.0.1")
    with pytest.raises(URLPolicyError, match="non-public address"):
        await validate_public_url("https://example.com/", resolver=resolver)


async def test_resolver_returning_no_addresses_is_rejected() -> None:
    with pytest.raises(URLPolicyError, match="did not resolve"):
        await validate_public_url("https://example.com/", resolver=_failing_resolver)


async def test_resolver_returning_invalid_address_is_rejected() -> None:
    resolver = _resolver_to("not-an-ip")
    with pytest.raises(URLPolicyError, match="invalid address"):
        await validate_public_url("https://example.com/", resolver=resolver)


@pytest.mark.parametrize("port", [22, 8080, 5432, 8000])
async def test_non_standard_ports_are_rejected(port: int) -> None:
    resolver = _resolver_to("93.184.216.34")
    with pytest.raises(URLPolicyError, match="Port"):
        await validate_public_url(f"http://example.com:{port}/", resolver=resolver)


async def test_missing_hostname_is_rejected() -> None:
    with pytest.raises(URLPolicyError, match="no hostname"):
        await validate_public_url("http:///path")


async def test_malformed_url_is_rejected() -> None:
    with pytest.raises(URLPolicyError, match="could not be parsed"):
        await validate_public_url("http://[::1/")


async def test_invalid_port_is_rejected() -> None:
    with pytest.raises(URLPolicyError, match="invalid port"):
        await validate_public_url("http://example.com:not-a-port/")


async def test_empty_url_is_rejected() -> None:
    with pytest.raises(URLPolicyError, match="non-empty"):
        await validate_public_url("   ")


async def test_overlong_url_is_rejected() -> None:
    url = "https://example.com/" + "a" * 2048
    with pytest.raises(URLPolicyError, match="character limit"):
        await validate_public_url(url)


async def test_hostname_with_trailing_dot_is_checked() -> None:
    resolver = _resolver_to("93.184.216.34")
    assert await validate_public_url("https://example.com./", resolver=resolver)


def test_is_public_handles_ipv4_mapped_addresses() -> None:
    assert _is_public(ipaddress.ip_address("93.184.216.34"))
    assert not _is_public(ipaddress.ip_address("127.0.0.1"))
    assert not _is_public(ipaddress.ip_address("::ffff:192.168.0.1"))
