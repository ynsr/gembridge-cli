"""Unit tests for gemdelegate.timezone: GeoIP verification and TTL cache."""

import json

import httpx
import pytest

from gemdelegate.config import Config, ProfileConfig
from gemdelegate.errors import GemdelegateError
from gemdelegate.timezone import resolve_expected_timezone, verify_timezone


def _mock_transport(mapping: dict[str, tuple[int, dict]]) -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        status, payload = mapping.get(url, (500, {}))
        return httpx.Response(status, json=payload)

    return httpx.MockTransport(_handler)


def test_resolve_expected_timezone_precedence():
    cfg = Config()
    cfg.proxy.timezone = "UTC"
    profile = ProfileConfig(type="free", timezone="Europe/London")
    assert (
        resolve_expected_timezone("Asia/Tokyo", profile, cfg, {"GEMDELEGATE_TIMEZONE": "Europe/Paris"})
        == "Asia/Tokyo"
    )
    assert resolve_expected_timezone(None, profile, cfg, {"GEMDELEGATE_TIMEZONE": "Europe/Paris"}) == "Europe/Paris"
    assert resolve_expected_timezone(None, profile, cfg, {}) == "Europe/London"
    assert resolve_expected_timezone(None, None, cfg, {}) == "UTC"


def test_strict_timezone_match_and_ttl_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"ip": "1.2.3.4", "timezone": {"id": "America/New_York"}})

    cfg = Config()
    t = httpx.MockTransport(_handler)
    res1 = verify_timezone("socks5://127.0.0.1:20170", "America/New_York", cfg, transport=t, now=1000.0)
    assert res1.active_tz == "America/New_York"
    assert res1.source == "live"
    assert res1.ip == "1.2.3.4"
    assert calls == 1

    res2 = verify_timezone("socks5://127.0.0.1:20170", "America/New_York", cfg, transport=t, now=1100.0)
    assert res2.source == "cache"
    assert calls == 1

    res3 = verify_timezone("socks5://127.0.0.1:20170", "America/New_York", cfg, transport=t, now=2000.0)
    assert res3.source == "live"
    assert calls == 2


def test_strict_mismatch_fails_and_auto_adapts(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    t = _mock_transport({"https://ipwho.is/": (200, {"ip": "5.6.7.8", "timezone": "Europe/Berlin"})})
    cfg = Config()
    with pytest.raises(GemdelegateError) as exc_info:
        verify_timezone("socks5://127.0.0.1:20170", "America/New_York", cfg, transport=t, now=1000.0)
    assert exc_info.value.code == "TIMEZONE_MISMATCH"
    assert exc_info.value.exit_code == 3

    cfg.proxy.timezone_mode = "auto"
    res = verify_timezone("socks5://127.0.0.1:20170", "America/New_York", cfg, refresh=True, transport=t, now=1000.0)
    assert res.active_tz == "Europe/Berlin"
    assert res.detected_tz == "Europe/Berlin"
    assert res.expected_tz == "America/New_York"


def test_fallback_to_second_geoip_provider(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    t = _mock_transport(
        {
            "https://ipwho.is/": (503, {}),
            "https://ipapi.co/json/": (200, {"ip": "9.9.9.9", "timezone": "America/Chicago"}),
        }
    )
    res = verify_timezone("socks5://127.0.0.1:20170", "America/Chicago", Config(), transport=t, now=1000.0)
    assert res.active_tz == "America/Chicago"
    assert res.ip == "9.9.9.9"


def test_corrupt_tz_cache_recovers_via_live_lookup(monkeypatch, tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True)
    (state_dir / "tz_cache.json").write_text("{corrupt json", encoding="utf-8")
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(state_dir))
    t = _mock_transport({"https://ipwho.is/": (200, {"ip": "1.2.3.4", "timezone": "America/New_York"})})
    res = verify_timezone("socks5://127.0.0.1:20170", "America/New_York", Config(), transport=t, now=1000.0)
    assert res.active_tz == "America/New_York"
    assert json.loads((state_dir / "tz_cache.json").read_text())["socks5://127.0.0.1:20170"]["tz"] == "America/New_York"


def test_all_geoip_providers_fail(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    t = _mock_transport({})
    with pytest.raises(GemdelegateError) as exc_info:
        verify_timezone("socks5://127.0.0.1:20170", "America/New_York", Config(), transport=t, now=1000.0)
    assert exc_info.value.code == "TIMEZONE_CHECK_FAILED"
    assert exc_info.value.exit_code == 3
