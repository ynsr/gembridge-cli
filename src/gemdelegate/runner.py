"""runner.py: end-to-end ask and status orchestration."""

from __future__ import annotations

import asyncio
import datetime
import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import NamedTuple, TextIO

import httpx

from .backend import GeminiBackend, PlaywrightBackend
from .config import Config, ProfileConfig
from .errors import GemdelegateError
from .locking import active_slot_count
from .pacing import enforce_pacing, record_prompt_sent
from .pool import resolve_and_acquire_profile, resolve_profile_for_status
from .prompt import prepare_prompt
from .proxy import redact_proxy_url, resolve_proxy_url, verify_proxy_running
from .safety import HALT_ERROR_CODES, halt_profile
from .timezone import resolve_expected_country, resolve_expected_timezone, verify_timezone


class AskResult(NamedTuple):
    response: str
    model: str | None
    profile: str
    profile_type: str
    chat_url: str
    repo_path: str | None
    elapsed_ms: int
    completed_at: str


class StatusResult(NamedTuple):
    profile: str
    profile_type: str
    proxy_url: str
    timezone: str
    detected_timezone: str
    authenticated: bool
    active_slots: int
    max_concurrency: int


def resolve_model(
    cli_model: str | None,
    profile: ProfileConfig,
    env: Mapping[str, str] | None = None,
) -> str | None:
    environ = env if env is not None else os.environ
    for item in (cli_model, environ.get("GEMDELEGATE_MODEL"), profile.default_model):
        if item and item.strip():
            return item.strip()
    return None


def _utc_iso() -> str:
    return datetime.datetime.now(datetime.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def execute_ask(
    cfg: Config,
    *,
    prompt_arg: str | None = None,
    prompt_file: Path | None = None,
    repo_path: Path | None = None,
    no_prefix: bool = False,
    no_input: bool = False,
    profile_name: str | None = None,
    cli_model: str | None = None,
    chat_url: str | None = None,
    cli_proxy: str | None = None,
    cli_timezone: str | None = None,
    refresh_timezone: bool = False,
    timeout_s: float | None = None,
    headed: bool | None = None,
    cwd: Path | None = None,
    stdin: TextIO | None = None,
    backend: GeminiBackend | None = None,
    geoip_transport: httpx.BaseTransport | None = None,
    on_start: Callable[[str | None, str, str, str | None], None] | None = None,
    on_delta: Callable[[str], None] | None = None,
) -> AskResult:
    t0 = time.monotonic()
    prepared = prepare_prompt(
        prompt_arg,
        prompt_file=prompt_file,
        repo_path=repo_path,
        no_prefix=no_prefix,
        no_input=no_input,
        stdin=stdin,
        cwd=cwd,
    )
    acquired = resolve_and_acquire_profile(cfg, profile_name=profile_name)
    be: GeminiBackend | None = None
    try:
        proxy_url = resolve_proxy_url(cli_proxy, acquired.profile, cfg)
        verify_proxy_running(proxy_url, timeout_s=cfg.proxy.connect_timeout_s)
        expected_tz = resolve_expected_timezone(cli_timezone, acquired.profile, cfg)
        expected_country = resolve_expected_country(acquired.profile, cfg)
        tz_res = verify_timezone(
            proxy_url,
            expected_tz,
            cfg,
            expected_country=expected_country,
            refresh=refresh_timezone,
            transport=geoip_transport,
        )
        use_headed = cfg.browser.headed_default if headed is None else headed
        model = resolve_model(cli_model, acquired.profile)
        if on_start is not None:
            on_start(model, acquired.name, acquired.profile.type, prepared.repo_path)

        emitted_any = False

        def _delta_wrapper(chunk: str) -> None:
            nonlocal emitted_any
            if chunk:
                emitted_any = True
                assert on_delta is not None
                on_delta(chunk)

        delta_cb: Callable[[str], None] | None = _delta_wrapper if on_delta is not None else None

        be = backend or PlaywrightBackend(cfg.selectors)
        enforce_pacing(acquired.name, model, cfg.pacing)
        record_prompt_sent(acquired.name, model)
        try:
            ans = asyncio.run(
                be.ask(
                    prompt=prepared.final_prompt,
                    profile_dir=acquired.profile_dir,
                    proxy_url=proxy_url,
                    timezone=tz_res.active_tz,
                    model=model,
                    chat_url=chat_url,
                    timeout_s=timeout_s if timeout_s is not None else float(cfg.limits.timeout_s),
                    poll_interval_ms=cfg.limits.poll_interval_ms,
                    settle_ms=cfg.limits.settle_ms,
                    headed=use_headed,
                    max_concurrency=acquired.profile.max_concurrency,
                    browser_binary=acquired.profile.browser_binary,
                    extra_args=acquired.profile.extra_args,
                    password_store=acquired.profile.password_store,
                    forbidden_emails_sha256=cfg.forbidden_emails_sha256,
                    webrtc_js_patch=cfg.browser.webrtc_js_patch,
                    keep_alive=cfg.browser.keep_alive,
                    on_delta=delta_cb,
                )
            )
        except GemdelegateError as exc:
            if exc.code in HALT_ERROR_CODES:
                halt_profile(
                    acquired.profile_dir,
                    profile=acquired.name,
                    code=exc.code,
                    reason=exc.message,
                    close_browser=True,
                )
            if emitted_any:
                raise GemdelegateError(
                    "PARTIAL_RESPONSE",
                    f"{exc.message} (partial stream emitted)",
                    exc.hint,
                ) from exc
            raise

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return AskResult(
            response=ans.response,
            model=ans.model,
            profile=acquired.name,
            profile_type=acquired.profile.type,
            chat_url=ans.chat_url,
            repo_path=prepared.repo_path,
            elapsed_ms=elapsed_ms,
            completed_at=_utc_iso(),
        )
    finally:
        acquired.lease.release()
        if be is not None and not cfg.browser.keep_alive:
            be.shutdown_if_idle(acquired.profile_dir, acquired.profile.max_concurrency)


def execute_status(
    cfg: Config,
    *,
    profile_name: str | None = None,
    cli_proxy: str | None = None,
    cli_timezone: str | None = None,
    refresh_timezone: bool = False,
    backend: GeminiBackend | None = None,
    geoip_transport: httpx.BaseTransport | None = None,
) -> StatusResult:
    name, prof, pdir = resolve_profile_for_status(cfg, profile_name=profile_name)
    proxy_url = resolve_proxy_url(cli_proxy, prof, cfg)
    verify_proxy_running(proxy_url, timeout_s=cfg.proxy.connect_timeout_s)
    expected_tz = resolve_expected_timezone(cli_timezone, prof, cfg)
    expected_country = resolve_expected_country(prof, cfg)
    tz_res = verify_timezone(
        proxy_url,
        expected_tz,
        cfg,
        expected_country=expected_country,
        refresh=refresh_timezone,
        transport=geoip_transport,
    )
    be = backend or PlaywrightBackend(cfg.selectors)
    auth = asyncio.run(
        be.probe_auth(
            profile_dir=pdir,
            proxy_url=proxy_url,
            timezone=tz_res.active_tz,
            max_concurrency=prof.max_concurrency,
            browser_binary=prof.browser_binary,
            extra_args=prof.extra_args,
            password_store=prof.password_store,
            headed=cfg.browser.headed_default,
            keep_alive=cfg.browser.keep_alive,
            webrtc_js_patch=cfg.browser.webrtc_js_patch,
        )
    )
    slots = active_slot_count(pdir, prof.max_concurrency)
    return StatusResult(
        profile=name,
        profile_type=prof.type,
        proxy_url=redact_proxy_url(proxy_url),
        timezone=tz_res.active_tz,
        detected_timezone=tz_res.detected_tz,
        authenticated=auth,
        active_slots=slots,
        max_concurrency=prof.max_concurrency,
    )
