"""doctor.py: environment, proxy, timezone, and profile health checks."""

from __future__ import annotations

import asyncio
import importlib.util
import stat
from pathlib import Path
from typing import Any

import httpx

from .backend import GeminiBackend, PlaywrightBackend
from .browser_cdp import resolve_browser_binary
from .config import Config, ProfileConfig, resolve_profile_dir
from .errors import GemdelegateError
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


def _find_playwright_chromium() -> str:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as p:
            return str(p.chromium.executable_path or "")
    except Exception:
        return ""


def _check_chromium(picked: tuple[str, ProfileConfig] | None) -> dict[str, Any]:
    configured = picked[1].browser_binary if picked is not None else ""
    if configured:
        if Path(configured).is_file():
            return {"name": "chromium", "ok": True, "detail": configured}
        return {"name": "chromium", "ok": False, "detail": f"configured browser_binary not found: {configured}"}
    exe = resolve_browser_binary("", _find_playwright_chromium())
    if exe and Path(exe).is_file():
        return {"name": "chromium", "ok": True, "detail": exe}
    return {
        "name": "chromium",
        "ok": False,
        "detail": "Chromium binary not found (install google-chrome or run `playwright install chromium`)",
    }


def _check_profile_permissions(cfg: Config) -> dict[str, Any]:
    bad: list[str] = []
    checked = 0
    for name, prof in cfg.profiles.items():
        pdir = resolve_profile_dir(name, prof)
        if not pdir.exists():
            continue
        checked += 1
        mode = stat.S_IMODE(pdir.stat().st_mode)
        if mode != 0o700:
            bad.append(f"{name}: {oct(mode)} (expected 0o700)")
    if bad:
        return {"name": "profile_perms", "ok": False, "detail": "; ".join(bad)}
    return {"name": "profile_perms", "ok": True, "detail": f"{checked} existing profile dir(s) verified 0o700"}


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
    picked = _pick_profile(cfg)
    prof_cfg = picked[1] if picked else None

    checks: list[dict[str, Any]] = [
        _check_deps(),
        _check_chromium(picked),
        {
            "name": "config",
            "ok": True,
            "detail": f"{len(cfg.profiles)} profile(s) configured",
        },
        _check_profile_permissions(cfg),
    ]

    if picked is None:
        checks.append(
            {
                "name": "profile",
                "ok": False,
                "detail": "no enabled profile configured (run `gemdelegate profile add ...`)",
            }
        )

    proxy_url = ""
    proxy_ok = False
    try:
        proxy_url = resolve_proxy_url(None, prof_cfg, cfg)
        verify_proxy_running(proxy_url, timeout_s=cfg.proxy.connect_timeout_s)
        proxy_ok = True
        checks.append({"name": "proxy", "ok": True, "detail": proxy_url})
    except GemdelegateError as exc:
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
        except GemdelegateError as exc:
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
                    password_store=prof.password_store,
                )
            )
            checks.append(
                {
                    "name": "auth",
                    "ok": bool(authed),
                    "detail": f"profile {prof_name!r} {'authenticated' if authed else 'not authenticated'}",
                }
            )
        except GemdelegateError as exc:
            checks.append({"name": "auth", "ok": False, "detail": exc.message})

    return all(bool(c["ok"]) for c in checks), checks
