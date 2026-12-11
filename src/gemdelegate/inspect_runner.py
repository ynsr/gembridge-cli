"""inspect_runner.py: read-only `inspect-dom` orchestration (headed CDP, zero prompts)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

import httpx

from .backend import GEMINI_APP_URL, PlaywrightBackend
from .browser_cdp import ensure_cdp_browser, resolve_browser_binary
from .config import Config, ProfileConfig
from .dom_inspect import (
    CONFIG_FIELDS,
    IDENTITY_FIELD,
    IDENTITY_SELECTORS,
    InspectReport,
    build_report,
    dump_sanitized_dom,
    proposals,
    write_selectors_config,
)
from .pool import resolve_profile_for_status
from .proxy import resolve_proxy_url, verify_proxy_running
from .timezone import resolve_expected_country, resolve_expected_timezone, verify_timezone

InspectFn = Callable[..., Coroutine[Any, Any, tuple[InspectReport, str]]]


def configured_selectors(be: PlaywrightBackend) -> dict[str, tuple[str, ...]]:
    conf = {name: tuple(getattr(be.selectors, name)) for name in CONFIG_FIELDS}
    conf[IDENTITY_FIELD] = IDENTITY_SELECTORS
    return conf


async def browse_and_inspect(
    be: PlaywrightBackend,
    *,
    profile_name: str,
    profile_dir: Path,
    prof: ProfileConfig,
    cfg: Config,
    proxy_url: str,
    timezone: str,
) -> tuple[InspectReport, str]:
    """Headed CDP only. Verify page state and account identity BEFORE reading any DOM."""
    from playwright.async_api import async_playwright

    page: Any = None
    reuse_tab = cfg.browser.keep_alive and prof.max_concurrency <= 1
    authenticated = False
    async with async_playwright() as p:
        exe = resolve_browser_binary(prof.browser_binary, p.chromium.executable_path)
        meta = ensure_cdp_browser(
            profile_dir, proxy_url=proxy_url, timezone=timezone, headed=True,
            browser_binary=exe, extra_args=prof.extra_args,
            max_concurrency=prof.max_concurrency, password_store=prof.password_store,
        )
        browser = await p.chromium.connect_over_cdp(meta.ws_url)
        try:
            page, _ = await be._acquire_page(
                browser, timezone, webrtc_js_patch=cfg.browser.webrtc_js_patch, reuse_tab=reuse_tab
            )
            await page.goto(GEMINI_APP_URL, wait_until="domcontentloaded", timeout=30000)
            await be._check_page_state(page)
            await be._verify_page_identity(page, profile_dir, cfg.forbidden_emails_sha256)
            authenticated = True
            await be._first_visible(page, be.selectors.composer, timeout_ms=10000)
            return await build_report(page, configured_selectors(be), profile=profile_name)
        finally:
            if page is not None and not reuse_tab:
                with contextlib.suppress(Exception):
                    await page.close()
            with contextlib.suppress(Exception):
                await browser.close()
            if not cfg.browser.keep_alive or not authenticated:
                be.shutdown_if_idle(profile_dir, prof.max_concurrency)


def execute_inspect(
    cfg: Config,
    *,
    profile_name: str | None = None,
    cli_proxy: str | None = None,
    cli_timezone: str | None = None,
    refresh_timezone: bool = False,
    dump_dom: Path | None = None,
    write_config: bool = False,
    backend: PlaywrightBackend | None = None,
    inspector: InspectFn | None = None,
    geoip_transport: httpx.BaseTransport | None = None,
) -> InspectReport:
    name, prof, pdir = resolve_profile_for_status(cfg, profile_name=profile_name)
    proxy_url = resolve_proxy_url(cli_proxy, prof, cfg)
    verify_proxy_running(proxy_url, timeout_s=cfg.proxy.connect_timeout_s)
    tz_res = verify_timezone(
        proxy_url,
        resolve_expected_timezone(cli_timezone, prof, cfg),
        cfg,
        expected_country=resolve_expected_country(prof, cfg),
        refresh=refresh_timezone,
        transport=geoip_transport,
    )
    be = backend or PlaywrightBackend(cfg.selectors)
    run = inspector or browse_and_inspect
    report, sanitized = asyncio.run(
        run(be, profile_name=name, profile_dir=pdir, prof=prof, cfg=cfg, proxy_url=proxy_url, timezone=tz_res.active_tz)
    )
    if dump_dom is not None:
        report.dump_path = str(dump_sanitized_dom(sanitized, dump_dom, "gemini-dom-inspect"))
    if write_config:
        props = proposals(report)
        if props:
            report.config_written = str(write_selectors_config(props))
    return report
