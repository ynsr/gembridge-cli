"""runner.py: end-to-end ask and status orchestration."""

from __future__ import annotations

import asyncio
import datetime
import os
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import NamedTuple, TextIO

import httpx

from .acceptance import build_acceptance_retry_prompt, run_acceptance_commands
from .approvals import ApprovalTracker
from .backend import AskResponse, GeminiBackend, PlaywrightBackend
from .config import ApprovalMode, Config, ProfileConfig
from .errors import GemdelegateError
from .locking import active_slot_count
from .model_match import excerpt_text
from .pacing import enforce_pacing, record_prompt_sent
from .pool import resolve_and_acquire_profile, resolve_profile_for_status
from .prompt import prepare_prompt
from .proxy import redact_proxy_url, resolve_proxy_url, verify_proxy_running
from .safety import HALT_ERROR_CODES, halt_profile
from .session import ChatSession, is_continuable_chat_url, load_session, save_session
from .task_queue import (
    TaskRecord,
    TaskReport,
    build_wakeup_prompt,
    check_gembridge_health,
    enqueue_task,
    read_task_report,
)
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
    status: str = "ok"
    outcome: str = "completed"
    task_id: str | None = None
    summary: str = ""
    changed_files: tuple[str, ...] = ()
    commands_run: tuple[str, ...] = ()
    untrusted: bool = True
    reply_excerpt: str = ""
    acceptance_passed: bool | None = None
    acceptance_attempts: int = 0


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
    continue_session: bool = False,
    cli_proxy: str | None = None,
    cli_timezone: str | None = None,
    refresh_timezone: bool = False,
    timeout_s: float | None = None,
    headed: bool | None = None,
    allow_dom_fallback: bool = False,
    approval_mode: ApprovalMode | None = None,
    no_nudge: bool = False,
    acceptance: list[str] | None = None,
    acceptance_retries: int | None = None,
    acceptance_timeout_s: float | None = None,
    dump_dom: Path | None = None,
    cwd: Path | None = None,
    stdin: TextIO | None = None,
    backend: GeminiBackend | None = None,
    geoip_transport: httpx.BaseTransport | None = None,
    hub_transport: httpx.BaseTransport | None = None,
    on_start: Callable[[str | None, str, str, str | None], None] | None = None,
    on_delta: Callable[[str], None] | None = None,
) -> AskResult:
    t0 = time.monotonic()
    if continue_session and chat_url:
        raise GemdelegateError(
            "INVALID_INPUT",
            "--continue and --chat-url are mutually exclusive",
            "pass either --continue or --chat-url, not both",
        )
    prepared = prepare_prompt(
        prompt_arg,
        prompt_file=prompt_file,
        repo_path=repo_path,
        no_prefix=no_prefix,
        no_input=no_input,
        stdin=stdin,
        cwd=cwd,
    )
    use_mcp = cfg.mcp.enabled and not no_prefix
    if use_mcp:
        hub_ok, hub_detail = check_gembridge_health(cfg.mcp.gembridge_health_url, transport=hub_transport)
        if not hub_ok:
            if allow_dom_fallback:
                print(
                    f"warning: GemBridge MCP hub unavailable ({hub_detail}); falling back to direct DOM mode",
                    file=sys.stderr,
                )
                use_mcp = False
            else:
                raise GemdelegateError(
                    "MCP_UNAVAILABLE",
                    f"GemBridge MCP hub unavailable: {hub_detail}",
                    "start GemBridge or pass --allow-dom-fallback",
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

        task: TaskRecord | None = None
        reported: TaskReport | None = None
        prompt_to_send = prepared.final_prompt
        on_poll_cb: Callable[[], AskResponse | None] | None = None
        nudge_prompt: str | None = None
        nudge_wait_s = 0.0
        effective_chat_url = chat_url
        is_continuation = False
        include_mention = True

        if continue_session:
            saved = load_session(acquired.name, prepared.repo_path)
            if saved is None:
                raise GemdelegateError(
                    "INVALID_INPUT",
                    f"no saved chat session found for profile '{acquired.name}'",
                    "run without --continue first to create a saved chat session",
                )
            effective_chat_url = saved.chat_url
            is_continuation = True
            expected_mention = cfg.mcp.app_mention.strip() or "@Gembridge"
            if saved.mentioned_app and saved.mentioned_app.strip().lower() == expected_mention.lower():
                include_mention = False

        if use_mcp:
            repo_p = Path(prepared.repo_path) if prepared.repo_path else None
            task = enqueue_task(
                prepared.raw_prompt,
                repo_path=repo_p,
                workspace_roots=cfg.mcp.workspace_roots,
                ttl_s=cfg.mcp.task_ttl_s,
                max_prompt_bytes=cfg.mcp.max_prompt_bytes,
            )
            if repo_p is not None and not task.workspace_matched:
                print(
                    f"warning: repo path {repo_p} is outside configured mcp.workspace_roots",
                    file=sys.stderr,
                )
            prompt_to_send = build_wakeup_prompt(
                task.task_id, cfg.mcp.app_mention, include_mention=include_mention
            )
            if cfg.mcp.nudge_enabled and not no_nudge:
                nudge_prompt = (
                    f"Please call {cfg.mcp.app_mention} gmd__report_task_done for task_id '{task.task_id}' "
                    "now with your outcome and summary."
                )
                nudge_wait_s = cfg.mcp.nudge_wait_s

            def _poll_task() -> AskResponse | None:
                nonlocal reported
                assert task is not None
                rep = read_task_report(task.task_id)
                if rep is not None:
                    reported = rep
                    return AskResponse(response=rep.summary, model=model, chat_url=effective_chat_url or "")
                return None

            on_poll_cb = _poll_task

        be = backend or PlaywrightBackend(cfg.selectors)
        tracker = ApprovalTracker(cfg.approvals, cli_override=approval_mode)
        enforce_pacing(acquired.name, model, cfg.pacing)
        record_prompt_sent(acquired.name, model)
        try:
            ans = asyncio.run(
                be.ask(
                    prompt=prompt_to_send,
                    profile_dir=acquired.profile_dir,
                    proxy_url=proxy_url,
                    timezone=tz_res.active_tz,
                    model=model,
                    chat_url=effective_chat_url,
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
                    approval_tracker=tracker,
                    profile_name=acquired.name,
                    task_id=task.task_id if task is not None else None,
                    on_delta=delta_cb,
                    on_poll=on_poll_cb,
                    nudge_prompt=nudge_prompt,
                    nudge_wait_s=nudge_wait_s,
                    is_continuation=is_continuation,
                    **({"dump_dom_dir": dump_dom} if dump_dom is not None else {}),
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
        if is_continuable_chat_url(ans.chat_url):
            save_session(
                acquired.name,
                prepared.repo_path,
                ChatSession(
                    chat_url=ans.chat_url,
                    mentioned_app=(cfg.mcp.app_mention.strip() or "@Gembridge") if use_mcp else "",
                    task_mode=use_mcp,
                    model=ans.model or model,
                    updated_at=_utc_iso(),
                ),
            )
        if task is not None:
            if reported is None:
                reported = read_task_report(task.task_id)
            if reported is not None:
                result = AskResult(
                    response=reported.summary,
                    model=ans.model,
                    profile=acquired.name,
                    profile_type=acquired.profile.type,
                    chat_url=ans.chat_url,
                    repo_path=prepared.repo_path,
                    elapsed_ms=elapsed_ms,
                    completed_at=_utc_iso(),
                    status="ok",
                    outcome=reported.outcome,
                    task_id=task.task_id,
                    summary=reported.summary,
                    changed_files=tuple(reported.changed_files),
                    commands_run=tuple(reported.commands_run),
                    untrusted=True,
                )
            else:
                return AskResult(
                    response=ans.response,
                    model=ans.model,
                    profile=acquired.name,
                    profile_type=acquired.profile.type,
                    chat_url=ans.chat_url,
                    repo_path=prepared.repo_path,
                    elapsed_ms=elapsed_ms,
                    completed_at=_utc_iso(),
                    status="completed_unreported",
                    outcome="completed",
                    task_id=task.task_id,
                    summary=ans.response,
                    changed_files=(),
                    commands_run=(),
                    untrusted=True,
                    reply_excerpt=excerpt_text(ans.response),
                )
        else:
            result = AskResult(
                response=ans.response,
                model=ans.model,
                profile=acquired.name,
                profile_type=acquired.profile.type,
                chat_url=ans.chat_url,
                repo_path=prepared.repo_path,
                elapsed_ms=elapsed_ms,
                completed_at=_utc_iso(),
                status="ok",
                outcome="completed",
                task_id=None,
                summary=ans.response,
                changed_files=(),
                commands_run=(),
                untrusted=True,
            )

        if not acceptance or result.status != "ok":
            return result

        accept_cwd = Path(prepared.repo_path) if prepared.repo_path else (cwd or Path.cwd())
        max_retries = cfg.mcp.acceptance_retries if acceptance_retries is None else max(0, acceptance_retries)
        acc_timeout = cfg.mcp.acceptance_timeout_s if acceptance_timeout_s is None else acceptance_timeout_s
        attempts = 0
        while True:
            attempts += 1
            acc_res = run_acceptance_commands(acceptance, cwd=accept_cwd, timeout_s=acc_timeout)
            if acc_res.passed:
                return result._replace(
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                    completed_at=_utc_iso(),
                    acceptance_passed=True,
                    acceptance_attempts=attempts,
                )
            if attempts > max_retries:
                return result._replace(
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                    completed_at=_utc_iso(),
                    status="acceptance_failed",
                    acceptance_passed=False,
                    acceptance_attempts=attempts,
                )
            retry_prompt = build_acceptance_retry_prompt(
                prepared.raw_prompt,
                acc_res,
                attempt=attempts,
                max_attempts=max_retries,
            )
            retry_task: TaskRecord | None = None
            retry_reported: TaskReport | None = None
            retry_on_poll: Callable[[], AskResponse | None] | None = None
            retry_nudge: str | None = None
            retry_nudge_wait = 0.0
            retry_chat_url = result.chat_url or effective_chat_url
            if use_mcp:
                repo_p = Path(prepared.repo_path) if prepared.repo_path else None
                retry_task = enqueue_task(
                    retry_prompt,
                    repo_path=repo_p,
                    workspace_roots=cfg.mcp.workspace_roots,
                    ttl_s=cfg.mcp.task_ttl_s,
                    max_prompt_bytes=cfg.mcp.max_prompt_bytes,
                )
                retry_prompt_to_send = build_wakeup_prompt(
                    retry_task.task_id, cfg.mcp.app_mention, include_mention=False
                )
                if cfg.mcp.nudge_enabled and not no_nudge:
                    retry_nudge = (
                        f"Please call {cfg.mcp.app_mention} gmd__report_task_done for task_id '{retry_task.task_id}' "
                        "now with your outcome and summary."
                    )
                    retry_nudge_wait = cfg.mcp.nudge_wait_s

                def _poll_retry(
                    _task: TaskRecord = retry_task,
                    _chat_url: str | None = retry_chat_url,
                ) -> AskResponse | None:
                    nonlocal retry_reported
                    rep = read_task_report(_task.task_id)
                    if rep is not None:
                        retry_reported = rep
                        return AskResponse(response=rep.summary, model=model, chat_url=_chat_url or "")
                    return None

                retry_on_poll = _poll_retry
            else:
                retry_prompt_to_send = retry_prompt

            enforce_pacing(acquired.name, model, cfg.pacing)
            record_prompt_sent(acquired.name, model)
            retry_ans = asyncio.run(
                be.ask(
                    prompt=retry_prompt_to_send,
                    profile_dir=acquired.profile_dir,
                    proxy_url=proxy_url,
                    timezone=tz_res.active_tz,
                    model=model,
                    chat_url=retry_chat_url,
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
                    approval_tracker=tracker,
                    profile_name=acquired.name,
                    task_id=retry_task.task_id if retry_task is not None else None,
                    on_delta=delta_cb,
                    on_poll=retry_on_poll,
                    nudge_prompt=retry_nudge,
                    nudge_wait_s=retry_nudge_wait,
                    is_continuation=True,
                    **({"dump_dom_dir": dump_dom} if dump_dom is not None else {}),
                )
            )
            if retry_task is not None:
                if retry_reported is None:
                    retry_reported = read_task_report(retry_task.task_id)
                if retry_reported is None:
                    return AskResult(
                        response=retry_ans.response,
                        model=retry_ans.model,
                        profile=acquired.name,
                        profile_type=acquired.profile.type,
                        chat_url=retry_ans.chat_url or result.chat_url,
                        repo_path=prepared.repo_path,
                        elapsed_ms=int((time.monotonic() - t0) * 1000),
                        completed_at=_utc_iso(),
                        status="completed_unreported",
                        outcome="completed",
                        task_id=retry_task.task_id,
                        summary=retry_ans.response,
                        changed_files=(),
                        commands_run=(),
                        untrusted=True,
                        reply_excerpt=excerpt_text(retry_ans.response),
                        acceptance_passed=False,
                        acceptance_attempts=attempts,
                    )
                result = AskResult(
                    response=retry_reported.summary,
                    model=retry_ans.model,
                    profile=acquired.name,
                    profile_type=acquired.profile.type,
                    chat_url=retry_ans.chat_url or result.chat_url,
                    repo_path=prepared.repo_path,
                    elapsed_ms=int((time.monotonic() - t0) * 1000),
                    completed_at=_utc_iso(),
                    status="ok",
                    outcome=retry_reported.outcome,
                    task_id=retry_task.task_id,
                    summary=retry_reported.summary,
                    changed_files=tuple(retry_reported.changed_files),
                    commands_run=tuple(retry_reported.commands_run),
                    untrusted=True,
                )
            else:
                result = result._replace(
                    response=retry_ans.response,
                    model=retry_ans.model,
                    chat_url=retry_ans.chat_url or result.chat_url,
                    summary=retry_ans.response,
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
