import asyncio
import json

import pytest

from gembridge.backend import (
    WEBRTC_DISABLE_INIT_SCRIPT,
    FakeBackend,
    build_chromium_args,
    patch_webrtc_preferences,
)
from gembridge.config import SelectorsConfig
from gembridge.errors import GembridgeError
from gembridge.selectors import build_selectors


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

    fb_err = FakeBackend(chunks=["part1"], fail_after_chunks=GembridgeError("RESPONSE_TIMEOUT", "timed out", "retry"))
    with pytest.raises(GembridgeError) as exc_info:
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
