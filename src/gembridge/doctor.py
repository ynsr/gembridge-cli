"""doctor.py: environment, proxy, timezone, and profile health checks."""

from __future__ import annotations

import asyncio
import importlib.util
from typing import Any

import httpx

from .backend import GeminiBackend, PlaywrightBackend
from .config import Config, ProfileConfig, resolve_profile_dir
from .errors import GembridgeError
from .proxy import resolve_proxy_url, verify_proxy_running
from .timezone import resolve_expected_timezone, verify_timezone

_REQUIRED_DEPS = (
    "typer",
    "httpx",
    "pydantic",
    "platformdirs",
    "rich",
    "filelock",
    "tomli_w",
    "playwright",
)


def _check_deps() -> dict[str, Any]:
    missing: list[str] = []
    for dep in _REQUIRED_DEPS:
        try:
            if importlib.util.find_spec(dep) is None:
                missing.append(dep)
        except (ImportError, ValueError):
            missing.append(dep)
    if missing:
        return {"name": "deps", "ok": False, "detail": f"missing: {', '.join(missing)}"}
    return {"name": "deps", "ok": True, "detail": f"{len(_REQUIRED_DEPS)} packages installed"}


def _pick_profile(cfg: Config) -> tuple[str, ProfileConfig] | None:
    if cfg.default_profile and cfg.default_profile in cfg.profiles:
        return cfg.default_profile, cfg.profiles[cfg.default_profile]
    for name, prof in cfg.profiles.items():
        if prof.enabled:
            return name, prof
    return None


def run_doctor(
    cfg: Config,
    *,
    refresh_timezone: bool = False,
    backend: GeminiBackend | None = None,
    geoip_transport: httpx.BaseTransport | None = None,
) -> tuple[bool, list[dict[str, Any]]]:
    """Run health checks and return (all_ok, checks)."""
    checks: list[dict[str, Any]] = [_check_deps()]
    checks.append(
        {
            "name": "config",
            "ok": True,
            "detail": f"{len(cfg.profiles)} profile(s) configured",
        }
    )

    picked = _pick_profile(cfg)
    prof_cfg = picked[1] if picked else None

    proxy_url = ""
    proxy_ok = False
    try:
        proxy_url = resolve_proxy_url(None, prof_cfg, cfg)
        verify_proxy_running(proxy_url, timeout_s=cfg.proxy.connect_timeout_s)
        proxy_ok = True
        checks.append({"name": "proxy", "ok": True, "detail": proxy_url})
    except GembridgeError as exc:
        checks.append({"name": "proxy", "ok": False, "detail": exc.message})

    active_tz = ""
    if proxy_ok:
        try:
            expected_tz = resolve_expected_timezone(None, prof_cfg, cfg)
            tz_res = verify_timezone(
                proxy_url,
                expected_tz,
                cfg,
                refresh=refresh_timezone,
                transport=geoip_transport,
            )
            active_tz = tz_res.active_tz
            checks.append(
                {
                    "name": "timezone",
                    "ok": True,
                    "detail": f"{tz_res.active_tz} (detected={tz_res.detected_tz}, source={tz_res.source})",
                }
            )
        except GembridgeError as exc:
            checks.append({"name": "timezone", "ok": False, "detail": exc.message})

    if picked and proxy_ok and active_tz:
        prof_name, prof = picked
        try:
            pdir = resolve_profile_dir(prof_name, prof)
            be = backend or PlaywrightBackend(cfg.selectors)
            authed = asyncio.run(
                be.probe_auth(
                    profile_dir=pdir,
                    proxy_url=proxy_url,
                    timezone=active_tz,
                    max_concurrency=prof.max_concurrency,
                    browser_binary=prof.browser_binary,
                    extra_args=prof.extra_args,
                )
            )
            checks.append(
                {
                    "name": "auth",
                    "ok": bool(authed),
                    "detail": f"profile {prof_name!r} {'authenticated' if authed else 'not authenticated'}",
                }
            )
        except GembridgeError as exc:
            checks.append({"name": "auth", "ok": False, "detail": exc.message})

    return all(bool(c["ok"]) for c in checks), checks
