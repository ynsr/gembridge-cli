"""Unit tests for runner.py (execute_ask, execute_status, resolve_model)."""

from __future__ import annotations

import socket
import threading

import httpx
import pytest

from gemdelegate.backend import FakeBackend
from gemdelegate.config import Config, ProfileConfig
from gemdelegate.errors import EXIT_PARTIAL, EXIT_RATE_LIMITED, GemdelegateError
from gemdelegate.locking import active_slot_count
from gemdelegate.runner import execute_ask, execute_status, resolve_model
from gemdelegate.safety import read_halt_state


def _start_socks5_ok():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def _run():
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            with conn:
                conn.recv(16)
                conn.sendall(b"\x05\x00")
        srv.close()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return port, t, stop


def test_resolve_model_precedence_and_none():
    prof_with = ProfileConfig(type="paid", default_model="Gemini 4 Neon")
    prof_none = ProfileConfig(type="free", default_model=None)
    assert resolve_model("Custom", prof_with, {"GEMDELEGATE_MODEL": "EnvModel"}) == "Custom"
    assert resolve_model(None, prof_with, {"GEMDELEGATE_MODEL": "EnvModel"}) == "EnvModel"
    assert resolve_model(None, prof_with, {}) == "Gemini 4 Neon"
    assert resolve_model(None, prof_none, {}) is None


def test_execute_ask_streams_and_promotes_partial_error_to_exit_4(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    port, t, stop = _start_socks5_ok()
    try:
        pdir = tmp_path / "data" / "profiles" / "p1"
        cfg = Config(
            default_profile="free-1",
            profiles={"free-1": ProfileConfig(type="free", user_data_dir=str(pdir))},
        )
        cfg.proxy.url = f"socks5://127.0.0.1:{port}"
        cfg.pacing.min_delay_s = 0.0
        tz_t = httpx.MockTransport(
            lambda req: httpx.Response(200, json={"ip": "1.2.3.4", "timezone": "America/New_York"})
        )

        fb_ok = FakeBackend(chunks=["A", "B"])
        deltas: list[str] = []
        starts: list[tuple[str | None, str, str, str | None]] = []
        res = execute_ask(
            cfg,
            prompt_arg="hello",
            cwd=tmp_path,
            backend=fb_ok,
            geoip_transport=tz_t,
            on_start=lambda m, p, pt, rp: starts.append((m, p, pt, rp)),
            on_delta=deltas.append,
        )
        assert deltas == ["A", "B"]
        assert res.response == "AB"
        assert res.profile == "free-1"
        assert res.profile_type == "free"
        assert res.repo_path == str(tmp_path.resolve())
        assert starts == [(None, "free-1", "free", str(tmp_path.resolve()))]
        assert fb_ok.calls[0]["model"] is None
        assert active_slot_count(pdir, 3) == 0

        # Review Focus #5: error AFTER >=1 delta -> exit 4
        fb_partial = FakeBackend(
            chunks=["partial-chunk"],
            fail_after_chunks=GemdelegateError("RESPONSE_TIMEOUT", "stalled", "retry"),
        )
        with pytest.raises(GemdelegateError) as exc_partial:
            execute_ask(
                cfg,
                prompt_arg="hello",
                cwd=tmp_path,
                backend=fb_partial,
                geoip_transport=tz_t,
                on_delta=lambda _: None,
            )
        assert exc_partial.value.exit_code == EXIT_PARTIAL
        assert exc_partial.value.code == "PARTIAL_RESPONSE"
        assert active_slot_count(pdir, 3) == 0

        # Error BEFORE any delta -> preserve original exit code (1)
        fb_early = FakeBackend(
            chunks=["unused"],
            fail_before_stream=GemdelegateError("RESPONSE_TIMEOUT", "stalled", "retry"),
        )
        with pytest.raises(GemdelegateError) as exc_early:
            execute_ask(
                cfg,
                prompt_arg="hello",
                cwd=tmp_path,
                backend=fb_early,
                geoip_transport=tz_t,
                on_delta=lambda _: None,
            )
        assert exc_early.value.exit_code == 1
        assert active_slot_count(pdir, 3) == 0

        # Non-streaming error AFTER chunks (on_delta=None) -> preserve original exit code (1), NOT PARTIAL_RESPONSE (4)
        fb_non_stream = FakeBackend(
            chunks=["partial-chunk"],
            fail_after_chunks=GemdelegateError("RESPONSE_TIMEOUT", "stalled", "retry"),
        )
        with pytest.raises(GemdelegateError) as exc_non_stream:
            execute_ask(
                cfg,
                prompt_arg="hello",
                cwd=tmp_path,
                backend=fb_non_stream,
                geoip_transport=tz_t,
                on_delta=None,
            )
        assert exc_non_stream.value.exit_code == 1
        assert exc_non_stream.value.code == "RESPONSE_TIMEOUT"
        assert fb_non_stream.shutdown_idle_calls == 0
        assert fb_ok.calls[0]["headed"] is True
        assert fb_ok.calls[0]["webrtc_js_patch"] is False
        assert fb_ok.calls[0]["keep_alive"] is True
        assert active_slot_count(pdir, 3) == 0

        # When keep_alive=False, shutdown_if_idle IS called and headed=False overrides headed_default
        cfg.browser.keep_alive = False
        cfg.browser.webrtc_js_patch = True
        fb_nokeep = FakeBackend(chunks=["ok"])
        execute_ask(
            cfg,
            prompt_arg="hello",
            cwd=tmp_path,
            headed=False,
            backend=fb_nokeep,
            geoip_transport=tz_t,
        )
        assert fb_nokeep.shutdown_idle_calls == 1
        assert fb_nokeep.calls[0]["headed"] is False
        assert fb_nokeep.calls[0]["webrtc_js_patch"] is True
        assert fb_nokeep.calls[0]["keep_alive"] is False
    finally:
        stop.set()
        t.join(timeout=1.0)


def test_execute_status_returns_profile_state(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    port, t, stop = _start_socks5_ok()
    try:
        paid_dir = tmp_path / "data" / "profiles" / "paid"
        cfg = Config(
            default_profile="paid-1",
            profiles={"paid-1": ProfileConfig(type="paid", max_concurrency=2, user_data_dir=str(paid_dir))},
        )
        cfg.proxy.url = f"socks5://127.0.0.1:{port}"
        cfg.pacing.min_delay_s = 0.0
        tz_t = httpx.MockTransport(
            lambda req: httpx.Response(200, json={"ip": "5.6.7.8", "timezone": "America/New_York"})
        )
        fb = FakeBackend(authenticated=True)
        st = execute_status(cfg, backend=fb, geoip_transport=tz_t)
        assert st.profile == "paid-1"
        assert st.profile_type == "paid"
        assert st.proxy_url == cfg.proxy.url
        assert st.timezone == "America/New_York"
        assert st.detected_timezone == "America/New_York"
        assert st.authenticated is True
        assert st.active_slots == 0
        assert st.max_concurrency == 2
    finally:
        stop.set()
        t.join(timeout=1.0)


def test_execute_ask_enforces_pacing_daily_cap_without_halting(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    port, t, stop = _start_socks5_ok()
    try:
        pdir = tmp_path / "data" / "profiles" / "paced"
        cfg = Config(
            default_profile="paced",
            profiles={"paced": ProfileConfig(type="paid", user_data_dir=str(pdir))},
        )
        cfg.proxy.url = f"socks5://127.0.0.1:{port}"
        cfg.pacing.min_delay_s = 0.0
        cfg.pacing.daily_cap = 1
        tz_t = httpx.MockTransport(
            lambda req: httpx.Response(200, json={"ip": "1.2.3.4", "timezone": "America/New_York"})
        )

        fb = FakeBackend(chunks=["ok"])
        res = execute_ask(cfg, prompt_arg="first", cwd=tmp_path, backend=fb, geoip_transport=tz_t)
        assert res.response == "ok"
        assert len(fb.calls) == 1

        # Second call hits daily cap -> RATE_LIMITED (exit 6), backend not invoked, profile NOT halted
        with pytest.raises(GemdelegateError) as exc_info:
            execute_ask(cfg, prompt_arg="second", cwd=tmp_path, backend=fb, geoip_transport=tz_t)
        assert exc_info.value.code == "RATE_LIMITED"
        assert exc_info.value.exit_code == EXIT_RATE_LIMITED
        assert len(fb.calls) == 1
        assert read_halt_state(pdir) is None
    finally:
        stop.set()
        t.join(timeout=1.0)
