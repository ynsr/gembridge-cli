"""proxy.py: proxy URL resolution, validation, and TCP/SOCKS5 liveness probe."""

from __future__ import annotations

import os
import socket
from collections.abc import Mapping
from typing import NamedTuple
from urllib.parse import urlparse

from .config import Config, ProfileConfig
from .errors import GemdelegateError

ALLOWED_SCHEMES = frozenset({"socks5", "socks5h", "http", "https"})


class ParsedProxy(NamedTuple):
    url: str
    scheme: str
    host: str
    port: int


def resolve_proxy_url(
    cli_proxy: str | None,
    profile: ProfileConfig | None,
    cfg: Config,
    env: Mapping[str, str] | None = None,
) -> str:
    environ = env if env is not None else os.environ
    candidates = [
        cli_proxy,
        environ.get("GEMDELEGATE_PROXY"),
        profile.proxy if profile else None,
        cfg.proxy.url,
    ]
    for item in candidates:
        if item and item.strip():
            return item.strip()
    raise GemdelegateError(
        "CONFIG_ERROR",
        "proxy URL is empty",
        "configure [proxy].url or pass --proxy socks5://localhost:20170",
    )


def redact_proxy_url(url: str) -> str:
    """Strip userinfo credentials from a proxy URL before logging or persisting."""
    if not url:
        return url
    parsed = urlparse(url)
    if parsed.username is None and parsed.password is None:
        return url
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = f":{parsed.port}" if parsed.port is not None else ""
    path = parsed.path or ""
    return f"{parsed.scheme}://***@{host}{port}{path}"


def parse_proxy_url(url: str) -> ParsedProxy:
    if not url or not url.strip():
        raise GemdelegateError("CONFIG_ERROR", "proxy URL cannot be empty", "pass --proxy socks5://localhost:20170")
    cleaned = url.strip()
    parsed = urlparse(cleaned)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise GemdelegateError(
            "CONFIG_ERROR",
            f"unsupported proxy scheme {scheme!r} in {redact_proxy_url(url)!r}",
            f"use one of: {', '.join(sorted(ALLOWED_SCHEMES))}",
        )
    try:
        port = parsed.port
    except ValueError as exc:
        raise GemdelegateError(
            "CONFIG_ERROR",
            f"invalid port in proxy URL {redact_proxy_url(url)!r}: {exc}",
            "example: socks5://localhost:20170",
        ) from exc
    if not parsed.hostname or port is None:
        raise GemdelegateError(
            "CONFIG_ERROR",
            f"proxy URL {redact_proxy_url(url)!r} must include host and port",
            "example: socks5://localhost:20170",
        )
    return ParsedProxy(url=cleaned, scheme=scheme, host=parsed.hostname, port=port)


def verify_proxy_running(url: str, timeout_s: float = 3.0) -> ParsedProxy:
    parsed = parse_proxy_url(url)
    try:
        with socket.create_connection((parsed.host, parsed.port), timeout=timeout_s) as sock:
            sock.settimeout(timeout_s)
            if parsed.scheme in {"socks5", "socks5h"}:
                sock.sendall(b"\x05\x01\x00")
                reply = sock.recv(2)
                if len(reply) < 2 or reply[0] != 0x05 or reply[1] == 0xFF:
                    raise GemdelegateError(
                        "PROXY_UNREACHABLE",
                        f"SOCKS5 proxy {parsed.host}:{parsed.port} rejected handshake ({reply!r})",
                        f"verify your SOCKS5 proxy at {redact_proxy_url(parsed.url)}",
                    )
    except GemdelegateError:
        raise
    except OSError as exc:
        raise GemdelegateError(
            "PROXY_UNREACHABLE",
            f"proxy {redact_proxy_url(parsed.url)} is not reachable: {exc}",
            f"start the proxy on {parsed.host}:{parsed.port} or pass --proxy",
        ) from exc
    return parsed
