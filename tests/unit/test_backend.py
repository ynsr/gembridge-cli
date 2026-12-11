from __future__ import annotations

import asyncio
import json

import pytest

from gemdelegate.backend import (
    WEBRTC_DISABLE_INIT_SCRIPT,
    FakeBackend,
    build_chromium_args,
    patch_webrtc_preferences,
)
from gemdelegate.config import SelectorsConfig
from gemdelegate.errors import GemdelegateError
from gemdelegate.selectors import build_selectors


def test_chromium_args_include_proxy_and_webrtc_disable():
    args = build_chromium_args("socks5://localhost:20170", ["--lang=en-US"], remote_debugging_port=0)
    assert "--proxy-server=socks5://localhost:20170" in args
    assert "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in args
    assert "--enforce-webrtc-ip-permission-check" in args
    assert "--remote-debugging-port=0" in args
    assert "--remote-debugging-address=127.0.0.1" in args
    assert "--lang=en-US" in args
    assert "RTCPeerConnection" in WEBRTC_DISABLE_INIT_SCRIPT


def test_patch_webrtc_preferences_preserves_existing_keys(tmp_path):
    prefs_path = tmp_path / "Default" / "Preferences"
    prefs_path.parent.mkdir(parents=True)
    prefs_path.write_text(json.dumps({"browser": {"show_home_button": True}}), encoding="utf-8")

    out = patch_webrtc_preferences(tmp_path)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["browser"]["show_home_button"] is True
    assert data["webrtc"]["ip_handling_policy"] == "disable_non_proxied_udp"
    assert data["webrtc"]["multiple_routes_enabled"] is False
    assert data["webrtc"]["nonproxied_udp_enabled"] is False


def test_selectors_prepend_user_overrides():
    sel = build_selectors(SelectorsConfig(composer=["div.custom-composer"]))
    assert sel.composer[0] == "div.custom-composer"
    assert len(sel.composer) > 1


def test_fake_backend_streaming_and_error():
    fb = FakeBackend(chunks=["Hello ", "world!"])
    seen: list[str] = []
    res = asyncio.run(
        fb.ask(
            prompt="hi",
            profile_dir=None,  # type: ignore[arg-type]
            proxy_url="socks5://localhost:20170",
            timezone="America/New_York",
            model=None,
            chat_url=None,
            timeout_s=10,
            poll_interval_ms=10,
            settle_ms=10,
            headed=False,
            max_concurrency=3,
            on_delta=lambda d: seen.append(d),
        )
    )
    assert seen == ["Hello ", "world!"]
    assert res.response == "Hello world!"
    assert res.model is None

    fb_err = FakeBackend(chunks=["part1"], fail_after_chunks=GemdelegateError("RESPONSE_TIMEOUT", "timed out", "retry"))
    with pytest.raises(GemdelegateError) as exc_info:
        asyncio.run(
            fb_err.ask(
                prompt="hi",
                profile_dir=None,  # type: ignore[arg-type]
                proxy_url="socks5://localhost:20170",
                timezone="America/New_York",
                model="Gemini 4 Neon",
                chat_url=None,
                timeout_s=10,
                poll_interval_ms=10,
                settle_ms=10,
                headed=False,
                max_concurrency=3,
                on_delta=lambda _: None,
            )
        )
    assert exc_info.value.code == "RESPONSE_TIMEOUT"


def test_verification_selectors_use_unquoted_substring_match():
    sel = build_selectors()
    assert "text=Verify it's you" in sel.verification_indicator
    assert "text=unusual traffic" in sel.verification_indicator


def test_first_visible_uses_wait_for_and_falls_back():
    from gemdelegate.backend import PlaywrightBackend

    calls: list[tuple[str, str, int]] = []

    class _FakeLoc:
        def __init__(self, sel: str, ok: bool) -> None:
            self._sel = sel
            self._ok = ok

        @property
        def first(self) -> _FakeLoc:
            return self

        async def wait_for(self, *, state: str, timeout: int) -> None:
            calls.append((self._sel, state, timeout))
            if not self._ok:
                raise TimeoutError("not visible")

    class _FakePage:
        def locator(self, sel: str) -> _FakeLoc:
            return _FakeLoc(sel, ok=(sel == "sel-b"))

    be = PlaywrightBackend()
    found = asyncio.run(be._first_visible(_FakePage(), ("sel-a", "sel-b"), timeout_ms=400))
    assert found is not None
    assert [c[0] for c in calls] == ["sel-a", "sel-b"]
    assert all(c[1] == "visible" for c in calls)


def test_stop_browser_process_escalates_to_sigkill(monkeypatch):
    import signal

    import gemdelegate.browser_cdp as cdp_mod

    sent: list[tuple[int, int]] = []
    monkeypatch.setattr(cdp_mod.os, "kill", lambda pid, sig: sent.append((pid, sig)))
    monkeypatch.setattr(cdp_mod, "is_pid_alive", lambda pid: True)
    cdp_mod.stop_browser_process(99999, term_timeout_s=0.05, kill_timeout_s=0.05)
    assert sent == [(99999, signal.SIGTERM), (99999, signal.SIGKILL)]


def test_probe_cdp_ws_url_bypasses_ambient_http_proxy(monkeypatch):
    import http.server
    import threading

    import gemdelegate.browser_cdp as cdp_mod

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            body = json.dumps({"webSocketDebuggerUrl": "ws://127.0.0.1:9222/devtools/browser/abc"}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format: str, *args: object) -> None:
            return

    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")
        monkeypatch.setenv("all_proxy", "socks5://127.0.0.1:1")
        ws = cdp_mod.probe_cdp_ws_url(port, timeout_s=2.0)
        assert ws == "ws://127.0.0.1:9222/devtools/browser/abc"
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(timeout=1.0)


def test_resolve_browser_binary_precedence_and_apparmor(monkeypatch):
    import gemdelegate.browser_cdp as cdp_mod

    monkeypatch.delenv("GEMDELEGATE_BROWSER_BINARY", raising=False)
    monkeypatch.setattr(cdp_mod, "is_apparmor_userns_restricted", lambda: True)
    monkeypatch.setattr(cdp_mod, "find_system_chromium", lambda: "/usr/bin/google-chrome")

    assert cdp_mod.resolve_browser_binary("/custom/chrome", "/pw/chrome") == "/custom/chrome"
    monkeypatch.setenv("GEMDELEGATE_BROWSER_BINARY", "/env/chrome")
    assert cdp_mod.resolve_browser_binary("", "/pw/chrome") == "/env/chrome"
    monkeypatch.delenv("GEMDELEGATE_BROWSER_BINARY")
    # Under AppArmor userns restriction, system Chrome is preferred over Playwright's Chromium
    assert cdp_mod.resolve_browser_binary("", "/pw/chrome") == "/usr/bin/google-chrome"
    # Without AppArmor restriction, Playwright's Chromium is used
    monkeypatch.setattr(cdp_mod, "is_apparmor_userns_restricted", lambda: False)
    assert cdp_mod.resolve_browser_binary("", "/pw/chrome") == "/pw/chrome"
    assert cdp_mod.resolve_browser_binary("", "") == "/usr/bin/google-chrome"


def test_chromium_args_password_store_toggle():
    basic_args = build_chromium_args("socks5://localhost:20170", password_store="basic")
    assert "--password-store=basic" in basic_args
    auto_args = build_chromium_args("socks5://localhost:20170", password_store="auto")
    assert "--password-store=basic" not in auto_args


def test_launch_standalone_login_has_no_cdp_or_automation_flags(monkeypatch, tmp_path):
    import gemdelegate.browser_cdp as cdp_mod

    captured: dict[str, object] = {}

    class _FakeProc:
        pid = 12345

        def wait(self, timeout: float | None = None) -> int:
            captured["timeout"] = timeout
            return 0

    def _fake_popen(cmd: list[str], *, env: dict[str, str], **kwargs: object) -> _FakeProc:
        captured["cmd"] = cmd
        captured["tz"] = env.get("TZ")
        return _FakeProc()

    monkeypatch.setattr(cdp_mod.subprocess, "Popen", _fake_popen)
    cdp_mod.launch_standalone_login(
        tmp_path,
        url="https://gemini.google.com/app",
        proxy_url="socks5://localhost:20170",
        timezone="America/New_York",
        timeout_s=30.0,
        browser_binary="/usr/bin/google-chrome",
        password_store="auto",
    )
    cmd = captured["cmd"]
    assert isinstance(cmd, list)
    assert cmd[0] == "/usr/bin/google-chrome"
    assert "--proxy-server=socks5://localhost:20170" in cmd
    assert f"--user-data-dir={tmp_path}" in cmd
    assert "https://gemini.google.com/app" in cmd
    assert "--password-store=basic" not in cmd
    assert not any(a.startswith("--remote-debugging-") for a in cmd)
    assert "--enable-automation" not in cmd
    assert captured["tz"] == "America/New_York"


def test_launch_standalone_login_timeout_and_nonzero_exit(monkeypatch, tmp_path):
    import subprocess

    import gemdelegate.browser_cdp as cdp_mod

    stopped: list[int] = []
    monkeypatch.setattr(cdp_mod, "stop_browser_process", lambda pid: stopped.append(pid))

    class _TimeoutProc:
        pid = 777

        def wait(self, timeout: float | None = None) -> int:
            raise subprocess.TimeoutExpired(cmd=["chrome"], timeout=1.0)

    monkeypatch.setattr(cdp_mod.subprocess, "Popen", lambda *a, **kw: _TimeoutProc())
    with pytest.raises(GemdelegateError) as exc_info:
        cdp_mod.launch_standalone_login(
            tmp_path,
            url="https://gemini.google.com/app",
            proxy_url="socks5://localhost:20170",
            timezone="America/New_York",
            timeout_s=1.0,
            browser_binary="/usr/bin/google-chrome",
        )
    assert exc_info.value.code == "BROWSER_LAUNCH_FAILED"
    assert stopped == [777]

    class _CrashProc:
        pid = 888

        def wait(self, timeout: float | None = None) -> int:
            return 1

    monkeypatch.setattr(cdp_mod.subprocess, "Popen", lambda *a, **kw: _CrashProc())
    with pytest.raises(GemdelegateError) as exc_info2:
        cdp_mod.launch_standalone_login(
            tmp_path,
            url="https://gemini.google.com/app",
            proxy_url="socks5://localhost:20170",
            timezone="America/New_York",
            timeout_s=5.0,
            browser_binary="/usr/bin/google-chrome",
        )
    assert exc_info2.value.code == "BROWSER_LAUNCH_FAILED"
    assert "code 1" in exc_info2.value.message


def test_headed_login_wraps_launch_failure_as_browser_launch_failed(monkeypatch, tmp_path):
    import gemdelegate.browser_cdp as cdp_mod
    from gemdelegate.backend import PlaywrightBackend

    def _boom(*args: object, **kwargs: object) -> object:
        raise OSError("No usable sandbox!")

    monkeypatch.setattr(cdp_mod.subprocess, "Popen", _boom)

    be = PlaywrightBackend()
    with pytest.raises(GemdelegateError) as exc_info:
        asyncio.run(
            be.headed_login(
                profile_dir=tmp_path,
                proxy_url="socks5://localhost:20170",
                timezone="America/New_York",
                timeout_s=5.0,
                browser_binary="/fake/chrome",
            )
        )
    assert exc_info.value.code == "BROWSER_LAUNCH_FAILED"
    assert "No usable sandbox!" in exc_info.value.message


def test_is_cdp_endpoint_alive_and_brave_advisory(monkeypatch):
    import gemdelegate.browser_cdp as cdp_mod

    assert cdp_mod.is_cdp_endpoint_alive("ws://example.com:9222/devtools/browser/1") is False
    assert cdp_mod.is_cdp_endpoint_alive("not-a-url") is False

    monkeypatch.setattr(cdp_mod, "probe_cdp_ws_url", lambda port, timeout_s=1.0: f"ws://127.0.0.1:{port}/ok")
    assert cdp_mod.is_cdp_endpoint_alive("ws://127.0.0.1:9222/devtools/browser/1") is True

    def _fail_probe(port: int, timeout_s: float = 1.0) -> str:
        raise OSError("connection refused")

    monkeypatch.setattr(cdp_mod, "probe_cdp_ws_url", _fail_probe)
    assert cdp_mod.is_cdp_endpoint_alive("ws://127.0.0.1:9222/devtools/browser/1") is False

    note = cdp_mod.check_brave_fingerprinting_note("/usr/bin/brave-browser")
    assert note is not None and "Brave" in note and "T9" in note
    assert cdp_mod.check_brave_fingerprinting_note("/usr/bin/google-chrome") is None
    assert cdp_mod.check_brave_fingerprinting_note("") is None


def test_ensure_cdp_browser_redacted_reuse_and_dead_endpoint_respawn(monkeypatch, tmp_path):
    import os

    import gemdelegate.browser_cdp as cdp_mod
    from gemdelegate.locking import BrowserMetadata, write_browser_metadata

    pdir = tmp_path / "prof"
    pdir.mkdir(mode=0o700)
    raw_proxy = "socks5://alice:secret@127.0.0.1:20170"
    write_browser_metadata(
        pdir,
        BrowserMetadata(
            pid=os.getpid(),
            ws_url="ws://127.0.0.1:9333/devtools/browser/1",
            proxy_url=raw_proxy,
            timezone="America/New_York",
            headed=True,
        ),
    )

    spawn_calls: list[dict[str, object]] = []
    stopped_pids: list[int] = []

    def _fake_spawn(profile_dir, **kwargs):
        spawn_calls.append(kwargs)
        return BrowserMetadata(
            pid=os.getpid(),
            ws_url="ws://127.0.0.1:9444/devtools/browser/2",
            proxy_url="socks5://127.0.0.1:20170",
            timezone=kwargs["timezone"],
            headed=kwargs["headed"],
        )

    monkeypatch.setattr(cdp_mod, "spawn_cdp_browser", _fake_spawn)
    monkeypatch.setattr(cdp_mod, "stop_browser_process", lambda pid: stopped_pids.append(pid))

    # 1. Credential-redacted reuse when CDP endpoint is alive and headed matches
    monkeypatch.setattr(cdp_mod, "is_cdp_endpoint_alive", lambda ws, timeout_s=1.0: True)
    reused = cdp_mod.ensure_cdp_browser(
        pdir,
        proxy_url=raw_proxy,
        timezone="America/New_York",
        headed=True,
        browser_binary="/usr/bin/google-chrome",
        extra_args=None,
    )
    assert reused.ws_url == "ws://127.0.0.1:9333/devtools/browser/1"
    assert spawn_calls == []
    assert stopped_pids == []

    # 2. Dead CDP endpoint triggers stop + respawn
    monkeypatch.setattr(cdp_mod, "is_cdp_endpoint_alive", lambda ws, timeout_s=1.0: False)
    respawned = cdp_mod.ensure_cdp_browser(
        pdir,
        proxy_url=raw_proxy,
        timezone="America/New_York",
        headed=True,
        browser_binary="/usr/bin/google-chrome",
        extra_args=None,
    )
    assert respawned.ws_url == "ws://127.0.0.1:9444/devtools/browser/2"
    assert len(spawn_calls) == 1
    assert stopped_pids == [os.getpid()]

    # 3. Headed mismatch also triggers stop + respawn
    write_browser_metadata(pdir, respawned)
    monkeypatch.setattr(cdp_mod, "is_cdp_endpoint_alive", lambda ws, timeout_s=1.0: True)
    respawned_headless = cdp_mod.ensure_cdp_browser(
        pdir,
        proxy_url=raw_proxy,
        timezone="America/New_York",
        headed=False,
        browser_binary="/usr/bin/google-chrome",
        extra_args=None,
    )
    assert respawned_headless.headed is False
    assert len(spawn_calls) == 2


def test_prepare_page_webrtc_js_patch_toggle():
    from gemdelegate.backend import PlaywrightBackend

    init_scripts: list[str] = []
    cdp_calls: list[tuple[str, dict[str, str]]] = []

    class _FakeCDP:
        async def send(self, method: str, params: dict[str, str]) -> None:
            cdp_calls.append((method, params))

    class _FakePage:
        async def add_init_script(self, script: str) -> None:
            init_scripts.append(script)

    class _FakeCtx:
        async def new_page(self) -> _FakePage:
            return _FakePage()

        async def new_cdp_session(self, page: object) -> _FakeCDP:
            return _FakeCDP()

    class _FakeBrowser:
        contexts = [_FakeCtx()]

    be = PlaywrightBackend()
    asyncio.run(be._prepare_page(_FakeBrowser(), "America/New_York"))
    assert init_scripts == []
    assert cdp_calls == [("Emulation.setTimezoneOverride", {"timezoneId": "America/New_York"})]

    asyncio.run(be._prepare_page(_FakeBrowser(), "America/New_York", webrtc_js_patch=True))
    assert init_scripts == [WEBRTC_DISABLE_INIT_SCRIPT]


def test_probe_auth_respects_keep_alive(monkeypatch, tmp_path):
    import sys
    import types

    import gemdelegate.backend as be_mod
    from gemdelegate.locking import BrowserMetadata

    shutdown_calls: list[tuple[object, int]] = []
    ensure_headed: list[bool] = []

    class _FakePage:
        async def goto(self, *a: object, **kw: object) -> None:
            return None

        async def close(self) -> None:
            return None

    class _FakeBrowser:
        async def close(self) -> None:
            return None

    class _FakeChromium:
        executable_path = "/fake/chrome"

        async def connect_over_cdp(self, ws_url: str) -> _FakeBrowser:
            return _FakeBrowser()

    class _FakePW:
        chromium = _FakeChromium()

        async def __aenter__(self) -> _FakePW:
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

    fake_mod = types.ModuleType("playwright.async_api")
    fake_mod.async_playwright = lambda: _FakePW()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright.async_api", fake_mod)

    def _fake_ensure(pdir, **kwargs):
        ensure_headed.append(bool(kwargs["headed"]))
        return BrowserMetadata(pid=1, ws_url="ws://127.0.0.1:9222/1", proxy_url="socks5://127.0.0.1:1", timezone="UTC")

    monkeypatch.setattr(be_mod, "ensure_cdp_browser", _fake_ensure)

    be = be_mod.PlaywrightBackend()

    async def _fake_prepare(browser, tz, *, webrtc_js_patch=False):
        return _FakePage()

    async def _fake_first_visible(page, selectors, timeout_ms=3000):
        return None if selectors == be.selectors.sign_in_indicator else object()

    monkeypatch.setattr(be, "_prepare_page", _fake_prepare)
    monkeypatch.setattr(be, "_first_visible", _fake_first_visible)
    monkeypatch.setattr(be, "shutdown_if_idle", lambda pdir, mc: shutdown_calls.append((pdir, mc)))

    ok_keep = asyncio.run(
        be.probe_auth(
            profile_dir=tmp_path,
            proxy_url="socks5://127.0.0.1:1",
            timezone="UTC",
            max_concurrency=1,
            keep_alive=True,
            headed=True,
        )
    )
    assert ok_keep is True
    assert shutdown_calls == []
    assert ensure_headed == [True]

    ok_stop = asyncio.run(
        be.probe_auth(
            profile_dir=tmp_path,
            proxy_url="socks5://127.0.0.1:1",
            timezone="UTC",
            max_concurrency=1,
            keep_alive=False,
            headed=False,
        )
    )
    assert ok_stop is True
    assert len(shutdown_calls) == 1
    assert ensure_headed == [True, False]
