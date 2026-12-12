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
    country: str = ""
    expected_country: str | None = None


def resolve_expected_country(
    profile: ProfileConfig | None,
    cfg: Config,
    env: Mapping[str, str] | None = None,
) -> str | None:
    environ = env if env is not None else os.environ
    candidates = (
        environ.get("GEMDELEGATE_COUNTRY"),
        profile.expected_country if profile else None,
        cfg.proxy.expected_country,
    )
    for item in candidates:
        if item and item.strip():
            return item.strip().upper()
    return None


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


def _extract_geoip(payload: Any) -> tuple[str, str, str]:
    if not isinstance(payload, dict):
        return "", "", ""
    ip = str(payload.get("ip") or payload.get("query") or "")
    tz_val = payload.get("timezone")
    if isinstance(tz_val, dict):
        tz = str(tz_val.get("id") or tz_val.get("name") or "")
    elif isinstance(tz_val, str):
        tz = tz_val
    else:
        tz = str(payload.get("time_zone") or "")
    raw_country = payload.get("country_code") or payload.get("countryCode") or ""
    country = str(raw_country).strip().upper()
    return tz.strip(), ip.strip(), country


def _query_geoip(
    proxy_url: str,
    geoip_urls: list[str],
    timeout_s: float,
    transport: httpx.BaseTransport | None,
) -> tuple[str, str, str]:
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
                tz, ip, country = _extract_geoip(resp.json())
                if tz:
                    return tz, ip, country
                errors.append(f"{url}: missing timezone field")
            except Exception as exc:
                msg = str(exc)
                if proxy_url:
                    msg = msg.replace(proxy_url, redact_proxy_url(proxy_url))
                errors.append(f"{url}: {msg}")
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
    expected_country: str | None = None,
    refresh: bool = False,
    transport: httpx.BaseTransport | None = None,
    now: float | None = None,
) -> TimezoneResult:
    sdir = state_dir()
    sdir.mkdir(parents=True, exist_ok=True)
    cache_path = sdir / "tz_cache.json"
    lock_path = sdir / ".tz.lock"
    ts = now if now is not None else time.time()
    exp_country = expected_country.strip().upper() if expected_country and expected_country.strip() else None

    detected_tz = ""
    ip = ""
    country = ""
    source = "live"

    cache_key = redact_proxy_url(proxy_url)
    with FileLock(str(lock_path), timeout=10.0):
        cache = _read_cache(cache_path)
        entry = cache.get(cache_key)
        checked_at = entry.get("checked_at") if isinstance(entry, dict) else None
        cached_country = str(entry.get("country", "")).strip().upper() if isinstance(entry, dict) else ""
        if (
            not refresh
            and isinstance(entry, dict)
            and isinstance(checked_at, (int, float))
            and not isinstance(checked_at, bool)
            and (ts - float(checked_at)) < cfg.proxy.tz_check_interval_s
            and entry.get("tz")
            and (exp_country is None or bool(cached_country))
        ):
            detected_tz = str(entry["tz"])
            ip = str(entry.get("ip", ""))
            country = cached_country
            source = "cache"
        else:
            detected_tz, ip, country = _query_geoip(
                proxy_url,
                cfg.proxy.geoip_urls,
                max(cfg.proxy.connect_timeout_s, 5.0),
                transport,
            )
            cache[cache_key] = {"tz": detected_tz, "ip": ip, "country": country, "checked_at": ts}
            cache_path.write_text(json.dumps(cache, indent=2), encoding="utf-8")

    if exp_country is not None and (not country or country.upper() != exp_country):
        raise GemdelegateError(
            "COUNTRY_MISMATCH",
            f"proxy exit country {country or 'unknown'!r} (IP {ip or 'unknown'}) != expected {exp_country!r}",
            "update your proxy exit node or adjust expected_country / GEMDELEGATE_COUNTRY",
        )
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
        country=country,
        expected_country=exp_country,
    )
