"""SSRF-safe HTTP fetch for untrusted URLs (SECURITY_ARCHITECTURE.md §7, THREAT_MODEL T6).

Rules: http/https only; ports 80/443; every resolved address must be globally
routable (no loopback/private/link-local/metadata/multicast/reserved, including
IPv4-mapped IPv6); the connection is pinned to the validated IP (no DNS rebinding)
with the original host in the Host header and TLS SNI; redirects are re-validated;
size, time and content-type limits; no cookies, credentials or ambient proxies.
In deployed environments an egress proxy enforces the same policy a second time.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

Resolver = Callable[[str, int], Awaitable[list[str]]]

DEFAULT_CONTENT_TYPES = ("text/html", "text/plain", "application/xhtml+xml", "application/pdf")


class BlockedURL(Exception):
    pass


class FetchFailed(Exception):
    pass


@dataclass(frozen=True, slots=True)
class FetchResult:
    url: str
    status: int
    content_type: str
    body: bytes


async def system_resolver(host: str, port: int) -> list[str]:
    infos = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({str(info[4][0]) for info in infos})


def is_public_ip(value: str) -> bool:
    ip = ipaddress.ip_address(value.split("%", 1)[0])
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv6Address) and ip.sixtofour is not None:
        ip = ip.sixtofour
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified)


def validate_url(url: str) -> tuple[str, str, int]:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise BlockedURL("scheme not allowed")
    if parts.username or parts.password:
        raise BlockedURL("credentials in URL not allowed")
    host = parts.hostname
    if not host:
        raise BlockedURL("missing host")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    if port not in (80, 443):
        raise BlockedURL("port not allowed")
    return parts.scheme, host, port


async def _resolve_public(host: str, port: int, resolver: Resolver) -> str:
    try:
        ipaddress.ip_address(host)
        addresses = [host]
    except ValueError:
        try:
            addresses = await resolver(host, port)
        except OSError as exc:
            raise FetchFailed("dns resolution failed") from exc
    if not addresses:
        raise FetchFailed("no addresses")
    if not all(is_public_ip(a) for a in addresses):
        raise BlockedURL("destination resolves to a non-public address")
    return addresses[0]


async def ssrf_safe_fetch(
    url: str,
    *,
    max_bytes: int = 5 * 1024 * 1024,
    timeout_s: float = 10.0,
    max_redirects: int = 3,
    allowed_content_types: tuple[str, ...] = DEFAULT_CONTENT_TYPES,
    resolver: Resolver = system_resolver,
    transport: httpx.AsyncBaseTransport | None = None,
    user_agent: str = "Kampely-Fetcher/1.0",
) -> FetchResult:
    current = url
    async with httpx.AsyncClient(
        transport=transport, timeout=timeout_s, follow_redirects=False, trust_env=False, cookies=None
    ) as client:
        for _ in range(max_redirects + 1):
            scheme, host, port = validate_url(current)
            ip = await _resolve_public(host, port, resolver)
            parts = urlsplit(current)
            netloc_ip = f"[{ip}]" if ":" in ip else ip
            pinned = urlunsplit((scheme, f"{netloc_ip}:{port}", parts.path or "/", parts.query, ""))
            request = client.build_request(
                "GET",
                pinned,
                headers={
                    "Host": parts.netloc.rsplit("@", 1)[-1],
                    "User-Agent": user_agent,
                    "Accept": ", ".join(allowed_content_types),
                },
                extensions={"sni_hostname": host} if scheme == "https" else {},
            )
            response = await client.send(request, stream=True)
            try:
                if response.is_redirect:
                    location = response.headers.get("location")
                    if not location:
                        raise FetchFailed("redirect without location")
                    current = urljoin(current, location)
                    continue
                content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if content_type not in allowed_content_types:
                    raise BlockedURL(f"content type not allowed: {content_type or 'missing'}")
                declared = response.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > max_bytes:
                    raise FetchFailed("response too large")
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > max_bytes:
                        raise FetchFailed("response too large")
                return FetchResult(
                    url=current, status=response.status_code, content_type=content_type, body=bytes(body)
                )
            finally:
                await response.aclose()
    raise FetchFailed("too many redirects")
