"""backend.py: GeminiBackend ABC, PlaywrightBackend (CDP multi-tab + WebRTC/TZ hardening), and FakeBackend."""

from __future__ import annotations

import asyncio
import contextlib
import os
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from .browser_cdp import (
    BASE_LAUNCH_ARGS as BASE_LAUNCH_ARGS,
)
from .browser_cdp import (
    build_chromium_args as build_chromium_args,
)
from .browser_cdp import (
    close_profile_browser as _close_profile_browser,
)
from .browser_cdp import (
    ensure_cdp_browser,
    resolve_browser_binary,
    shutdown_idle_browser,
)
from .browser_cdp import (
    patch_webrtc_preferences as patch_webrtc_preferences,
)
from .config import SelectorsConfig
from .errors import GembridgeError
from .selectors import SelectorSet, build_selectors

GEMINI_APP_URL = "https://gemini.google.com/app"

WEBRTC_DISABLE_INIT_SCRIPT = """
(() => {
  const blocked = function() {
    throw new DOMException("WebRTC is disabled by gembridge", "NotSupportedError");
  };
  try {
    Object.defineProperty(window, "RTCPeerConnection", { value: blocked, writable: false });
    Object.defineProperty(window, "webkitRTCPeerConnection", { value: blocked, writable: false });
  } catch (_) {}
})();
"""


class StreamChunk(NamedTuple):
    delta: str
    full_text: str


class AskResponse(NamedTuple):
    response: str
    model: str | None
    chat_url: str


class GeminiBackend(ABC):
    @abstractmethod
    async def ask(
        self, *, prompt: str, profile_dir: Path, proxy_url: str, timezone: str, model: str | None,
        chat_url: str | None, timeout_s: float, poll_interval_ms: int, settle_ms: int, headed: bool,
        max_concurrency: int, browser_binary: str = "", extra_args: list[str] | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> AskResponse: ...

    @abstractmethod
    async def probe_auth(
        self, *, profile_dir: Path, proxy_url: str, timezone: str, max_concurrency: int,
        browser_binary: str = "", extra_args: list[str] | None = None,
    ) -> bool: ...

    @abstractmethod
    async def headed_login(
        self, *, profile_dir: Path, proxy_url: str, timezone: str, timeout_s: float,
        browser_binary: str = "", extra_args: list[str] | None = None,
    ) -> None: ...

    @abstractmethod
    def close_profile_browser(self, profile_dir: Path) -> None: ...

    @abstractmethod
    def shutdown_if_idle(self, profile_dir: Path, max_concurrency: int) -> None: ...


class FakeBackend(GeminiBackend):
    """Offline deterministic backend for unit and integration tests."""

    def __init__(
        self,
        *,
        chunks: list[str] | None = None,
        chat_url: str = "https://gemini.google.com/app/fake123",
        authenticated: bool = True,
        fail_after_chunks: GembridgeError | None = None,
        fail_before_stream: GembridgeError | None = None,
    ) -> None:
        self.chunks = chunks if chunks is not None else ["Test response."]
        self.chat_url = chat_url
        self.authenticated = authenticated
        self.fail_after_chunks = fail_after_chunks
        self.fail_before_stream = fail_before_stream
        self.closed_browser_calls = 0
        self.shutdown_idle_calls = 0
        self.calls: list[dict[str, Any]] = []

    async def ask(
        self, *, prompt: str, profile_dir: Path, proxy_url: str, timezone: str, model: str | None,
        chat_url: str | None, timeout_s: float, poll_interval_ms: int, settle_ms: int, headed: bool,
        max_concurrency: int, browser_binary: str = "", extra_args: list[str] | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> AskResponse:
        self.calls.append({"prompt": prompt, "model": model, "proxy_url": proxy_url, "timezone": timezone})
        if self.fail_before_stream is not None:
            raise self.fail_before_stream
        if not self.authenticated:
            raise GembridgeError("LOGIN_REQUIRED", "session is not authenticated", "run `gembridge login`")
        full: list[str] = []
        for chunk in self.chunks:
            full.append(chunk)
            if on_delta is not None:
                on_delta(chunk)
        if self.fail_after_chunks is not None:
            raise self.fail_after_chunks
        return AskResponse(response="".join(full), model=model, chat_url=chat_url or self.chat_url)

    async def probe_auth(
        self, *, profile_dir: Path, proxy_url: str, timezone: str, max_concurrency: int,
        browser_binary: str = "", extra_args: list[str] | None = None,
    ) -> bool:
        return self.authenticated

    async def headed_login(
        self, *, profile_dir: Path, proxy_url: str, timezone: str, timeout_s: float,
        browser_binary: str = "", extra_args: list[str] | None = None,
    ) -> None:
        return None

    def close_profile_browser(self, profile_dir: Path) -> None:
        self.closed_browser_calls += 1

    def shutdown_if_idle(self, profile_dir: Path, max_concurrency: int) -> None:
        self.shutdown_idle_calls += 1


class PlaywrightBackend(GeminiBackend):
    """Real Playwright Chromium backend with CDP multi-tab sharing and hardening."""

    def __init__(self, selector_overrides: SelectorsConfig | None = None) -> None:
        self.selectors: SelectorSet = build_selectors(selector_overrides)

    def close_profile_browser(self, profile_dir: Path) -> None:
        _close_profile_browser(profile_dir)

    def shutdown_if_idle(self, profile_dir: Path, max_concurrency: int) -> None:
        shutdown_idle_browser(profile_dir, max_concurrency)

    async def _first_visible(self, page: Any, selectors: tuple[str, ...], timeout_ms: int = 3000) -> Any | None:
        if not selectors:
            return None
        deadline = time.monotonic() + max(timeout_ms, 0) / 1000.0
        total = len(selectors)
        for idx, sel in enumerate(selectors):
            remaining_count = total - idx
            remaining_ms = max(50, int((deadline - time.monotonic()) * 1000 / remaining_count))
            loc = page.locator(sel).first
            with contextlib.suppress(Exception):
                await loc.wait_for(state="visible", timeout=remaining_ms)
                return loc
            if time.monotonic() >= deadline:
                break
        return None

    async def _any_visible_now(self, page: Any, selectors: tuple[str, ...]) -> bool:
        for sel in selectors:
            with contextlib.suppress(Exception):
                if await page.locator(sel).first.is_visible():
                    return True
        return False

    async def _prepare_page(self, browser: Any, timezone: str) -> Any:
        ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = await ctx.new_page()
        await page.add_init_script(WEBRTC_DISABLE_INIT_SCRIPT)
        cdp = await ctx.new_cdp_session(page)
        await cdp.send("Emulation.setTimezoneOverride", {"timezoneId": timezone})
        return page

    async def _check_page_state(self, page: Any) -> None:
        if await self._first_visible(page, self.selectors.verification_indicator, timeout_ms=1000) is not None:
            raise GembridgeError(
                "VERIFICATION_REQUIRED",
                "Gemini requested human verification",
                "run `gembridge login --profile <name>` to complete verification in a visible browser",
            )
        if await self._first_visible(page, self.selectors.sign_in_indicator, timeout_ms=1000) is not None:
            raise GembridgeError(
                "LOGIN_REQUIRED",
                "Gemini session is not logged in",
                "run `gembridge login --profile <name>`",
            )

    async def _select_model(self, page: Any, model: str) -> None:
        btn = await self._first_visible(page, self.selectors.model_picker_button, timeout_ms=5000)
        if btn is None:
            raise GembridgeError("UI_SELECTOR_FAILED", "could not locate Gemini model picker", "check selectors config")
        await btn.click()
        await self._first_visible(page, self.selectors.model_option, timeout_ms=3000)
        target = model.strip().lower()
        visible_labels: list[str] = []
        for sel in self.selectors.model_option:
            items = page.locator(sel)
            for i in range(await items.count()):
                item = items.nth(i)
                text = (await item.inner_text()).strip()
                if text:
                    visible_labels.append(text.splitlines()[0].strip())
                if target in text.lower():
                    await item.click()
                    return
        raise GembridgeError(
            "MODEL_NOT_FOUND",
            f"model {model!r} not found (available: {visible_labels})",
            "pass a valid --model or omit to use Gemini's default",
        )

    async def ask(
        self, *, prompt: str, profile_dir: Path, proxy_url: str, timezone: str, model: str | None,
        chat_url: str | None, timeout_s: float, poll_interval_ms: int, settle_ms: int, headed: bool,
        max_concurrency: int, browser_binary: str = "", extra_args: list[str] | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> AskResponse:
        from playwright.async_api import async_playwright

        page = None
        async with async_playwright() as p:
            exe = resolve_browser_binary(browser_binary, p.chromium.executable_path)
            meta = ensure_cdp_browser(
                profile_dir,
                proxy_url=proxy_url,
                timezone=timezone,
                headed=headed,
                browser_binary=exe,
                extra_args=extra_args,
                max_concurrency=max_concurrency,
            )
            browser = await p.chromium.connect_over_cdp(meta.ws_url)
            try:
                page = await self._prepare_page(browser, timezone)
                await page.goto(chat_url or GEMINI_APP_URL, wait_until="domcontentloaded", timeout=30000)
                await self._check_page_state(page)

                composer = await self._first_visible(page, self.selectors.composer, timeout_ms=10000)
                if composer is None:
                    await self._check_page_state(page)
                    raise GembridgeError(
                        "UI_SELECTOR_FAILED", "prompt composer not found", "verify session with `gembridge status`"
                    )

                if model is not None:
                    await self._select_model(page, model)

                before_count = 0
                for sel in self.selectors.response_container:
                    before_count = max(before_count, await page.locator(sel).count())

                await composer.click()
                await composer.fill(prompt)
                send_btn = await self._first_visible(page, self.selectors.send_button, timeout_ms=3000)
                if send_btn is not None:
                    await send_btn.click()
                else:
                    await composer.press("Enter")

                deadline = time.monotonic() + timeout_s
                emitted = ""
                last_change = time.monotonic()
                saw_response = False

                while time.monotonic() < deadline:
                    current_text = ""
                    for sel in self.selectors.response_container:
                        loc = page.locator(sel)
                        cnt = await loc.count()
                        if cnt > before_count:
                            current_text = await loc.nth(cnt - 1).inner_text()
                            saw_response = True
                            break
                    if len(current_text) > len(emitted):
                        delta = current_text[len(emitted) :]
                        emitted = current_text
                        last_change = time.monotonic()
                        if on_delta is not None:
                            on_delta(delta)

                    generating = await self._any_visible_now(page, self.selectors.stop_button)
                    if saw_response and not generating and (time.monotonic() - last_change) * 1000 >= settle_ms:
                        return AskResponse(response=emitted.strip(), model=model, chat_url=page.url)
                    await asyncio.sleep(poll_interval_ms / 1000.0)

                raise GembridgeError(
                    "RESPONSE_TIMEOUT", f"Gemini response timed out after {timeout_s}s", "increase --timeout"
                )
            finally:
                if page is not None:
                    with contextlib.suppress(Exception):
                        await page.close()
                with contextlib.suppress(Exception):
                    await browser.close()

    async def probe_auth(
        self, *, profile_dir: Path, proxy_url: str, timezone: str, max_concurrency: int,
        browser_binary: str = "", extra_args: list[str] | None = None,
    ) -> bool:
        from playwright.async_api import async_playwright

        page = None
        async with async_playwright() as p:
            exe = resolve_browser_binary(browser_binary, p.chromium.executable_path)
            meta = ensure_cdp_browser(
                profile_dir,
                proxy_url=proxy_url,
                timezone=timezone,
                headed=False,
                browser_binary=exe,
                extra_args=extra_args,
                max_concurrency=max_concurrency,
            )
            browser = await p.chromium.connect_over_cdp(meta.ws_url)
            try:
                page = await self._prepare_page(browser, timezone)
                await page.goto(GEMINI_APP_URL, wait_until="domcontentloaded", timeout=30000)
                if await self._first_visible(page, self.selectors.sign_in_indicator, timeout_ms=1500) is not None:
                    return False
                return await self._first_visible(page, self.selectors.composer, timeout_ms=5000) is not None
            finally:
                if page is not None:
                    with contextlib.suppress(Exception):
                        await page.close()
                with contextlib.suppress(Exception):
                    await browser.close()
                self.shutdown_if_idle(profile_dir, max_concurrency)

    async def headed_login(
        self, *, profile_dir: Path, proxy_url: str, timezone: str, timeout_s: float,
        browser_binary: str = "", extra_args: list[str] | None = None,
    ) -> None:
        from playwright.async_api import async_playwright

        patch_webrtc_preferences(profile_dir)
        launch_kwargs: dict[str, Any] = {
            "headless": False,
            "chromium_sandbox": True,
            "ignore_default_args": ["--enable-automation"],
            "args": build_chromium_args(proxy_url, extra_args),
            "env": {**os.environ, "TZ": timezone},
        }
        async with async_playwright() as p:
            exe = resolve_browser_binary(browser_binary, p.chromium.executable_path)
            if exe:
                launch_kwargs["executable_path"] = exe
            try:
                ctx = await p.chromium.launch_persistent_context(str(profile_dir), **launch_kwargs)
            except Exception as exc:
                raise GembridgeError(
                    "BROWSER_LAUNCH_FAILED",
                    f"failed to launch login browser ({exe or 'playwright-chromium'}): {exc}",
                    "install google-chrome or set browser_binary / GEMBRIDGE_BROWSER_BINARY",
                ) from exc
            await ctx.add_init_script(WEBRTC_DISABLE_INIT_SCRIPT)
            tz_tasks: list[asyncio.Task[None]] = []

            async def _apply_tz(pg: Any) -> None:
                with contextlib.suppress(Exception):
                    cdp = await ctx.new_cdp_session(pg)
                    await cdp.send("Emulation.setTimezoneOverride", {"timezoneId": timezone})

            def _on_page(pg: Any) -> None:
                tz_tasks.append(asyncio.create_task(_apply_tz(pg)))

            ctx.on("page", _on_page)
            pages = list(ctx.pages) or [await ctx.new_page()]
            for pg in pages:
                await _apply_tz(pg)
            await pages[0].goto(GEMINI_APP_URL, wait_until="domcontentloaded", timeout=30000)
            try:
                await asyncio.wait_for(
                    ctx.wait_for_event("close", timeout=timeout_s * 1000),
                    timeout=timeout_s,
                )
            except TimeoutError as exc:
                raise GembridgeError(
                    "BROWSER_LAUNCH_FAILED",
                    "login browser stayed open past the timeout",
                    "close the browser window after signing in",
                ) from exc
            finally:
                for task in tz_tasks:
                    task.cancel()
                with contextlib.suppress(Exception):
                    await ctx.close()
