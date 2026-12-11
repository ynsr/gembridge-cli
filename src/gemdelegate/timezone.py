"""timezone.py: periodic GeoIP timezone verification through the active proxy."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple

import httpx
from filelock import FileLock

from .config import Config, ProfileConfig, state_dir
from .errors import GemdelegateError
from .proxy import redact_proxy_url


class TimezoneResult(NamedTuple):
    active_tz: str
    detected_tz: str
    expected_tz: str
    source: str
    ip: str


def resolve_expected_timezone(
    cli_tz: str | None,
    profile: ProfileConfig | None,
    cfg: Config,
    env: Mapping[str, str] | None = None,
) -> str:
    environ = env if env is not None else os.environ
    candidates = (
        cli_tz,
        environ.get("GEMDELEGATE_TIMEZONE"),
        profile.timezone if profile else None,
        cfg.proxy.timezone,
    )
    for item in candidates:
        if item and item.strip():
            return item.strip()
    return "America/New_York"


def _extract_tz_and_ip(payload: Any) -> tuple[str, str]:
    if not isinstance(payload, dict):
        return "", ""
    ip = str(payload.get("ip") or payload.get("query") or "")
    tz_val = payload.get("timezone")
    if isinstance(tz_val, dict):
        tz = str(tz_val.get("id") or tz_val.get("name") or "")
    elif isinstance(tz_val, str):
        tz = tz_val
    else:
        tz = str(payload.get("time_zone") or "")
    return tz.strip(), ip.strip()


def _query_geoip(
    proxy_url: str,
    geoip_urls: list[str],
    timeout_s: float,
    transport: httpx.BaseTransport | None,
) -> tuple[str, str]:
    client_kwargs: dict[str, Any] = {"timeout": timeout_s}
    if transport is not None:
        client_kwargs["transport"] = transport
    else:
        client_kwargs["proxy"] = proxy_url
    errors: list[str] = []
    with httpx.Client(**client_kwargs) as client:
        for url in geoip_urls:
            try:
                resp = client.get(url)
                if resp.status_code != 200:
                    errors.append(f"{url}: HTTP {resp.status_code}")
                    continue
                tz, ip = _extract_tz_and_ip(resp.json())
                if tz:
                    return tz, ip
                errors.append(f"{url}: missing timezone field")
            except Exception as exc:
                errors.append(f"{url}: {exc}")
    raise GemdelegateError(
        "TIMEZONE_CHECK_FAILED",
        f"could not determine proxy IP timezone ({'; '.join(errors)})",
        "check proxy internet connectivity or configure [proxy].geoip_urls",
    )


def _read_cache(cache_path: Path) -> dict[str, dict[str, Any]]:
    if not cache_path.exists():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def verify_timezone(
    proxy_url: str,
    expected_tz: str,
    cfg: Config,
    *,
    refresh: bool = False,
    transport: httpx.BaseTransport | None = None,
    now: float | None = None,
) -> TimezoneResult:
    sdir = state_dir()
    sdir.mkdir(parents=True, exist_ok=True)
    cache_path = sdir / "tz_cache.json"
    lock_path = sdir / ".tz.lock"
    ts = now if now is not None else time.time()

    detected_tz = ""
    ip = ""
    source = "live"

    cache_key = redact_proxy_url(proxy_url)
    with FileLock(str(lock_path), timeout=10.0):
        cache = _read_cache(cache_path)
        entry = cache.get(cache_key)
        checked_at = entry.get("checked_at") if isinstance(entry, dict) else None
        if (
            not refresh
            and isinstance(entry, dict)
            and isinstance(checked_at, (int, float))
            and not isinstance(checked_at, bool)
            and (ts - float(checked_at)) < cfg.proxy.tz_check_interval_s
            and entry.get("tz")
        ):
            detected_tz = str(entry["tz"])
            ip = str(entry.get("ip", ""))
            source = "cache"
        else:
            detected_tz, ip = _query_geoip(
                proxy_url,
                cfg.proxy.geoip_urls,
                max(cfg.proxy.connect_timeout_s, 5.0),
                transport,
            )
            cache[cache_key] = {"tz": detected_tz, "ip": ip, "checked_at": ts}
            cache_path.write_text(json.dumps(cache, indent=2), encoding="utf-8")

    if cfg.proxy.timezone_mode == "strict" and detected_tz != expected_tz:
        raise GemdelegateError(
            "TIMEZONE_MISMATCH",
            f"proxy IP timezone {detected_tz!r} (IP {ip or 'unknown'}) != expected {expected_tz!r}",
            "update your proxy exit node, pass --timezone, or set timezone_mode = 'auto'",
        )
    active_tz = detected_tz if cfg.proxy.timezone_mode == "auto" else expected_tz
    return TimezoneResult(
        active_tz=active_tz,
        detected_tz=detected_tz,
        expected_tz=expected_tz,
        source=source,
        ip=ip,
    )
