"""Unit tests for deterministic, zero-jitter pacing engine (pacing.py)."""

from __future__ import annotations

import datetime

import pytest

from gemdelegate.config import PacingConfig
from gemdelegate.errors import EXIT_RATE_LIMITED, GemdelegateError
from gemdelegate.pacing import enforce_pacing, record_prompt_sent


def _ts(year: int, month: int, day: int, hour: int = 12, minute: int = 0, second: int = 0) -> float:
    return datetime.datetime(year, month, day, hour, minute, second, tzinfo=datetime.UTC).timestamp()


def test_deterministic_min_delay_sleep_and_no_jitter(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    cfg = PacingConfig(min_delay_s=5.0, daily_cap=50, model_cooldown_s=0.0, wait_for_delay=True)

    slept: list[float] = []
    t0 = _ts(2026, 12, 11, 10, 0, 0)

    # First prompt has no prior state -> zero sleep
    dec1 = enforce_pacing("work", "gemini-2.5-pro", cfg, now=t0, sleep_fn=slept.append)
    assert dec1.waited_s == 0.0
    assert dec1.day_count == 0
    assert dec1.daily_cap == 50
    assert slept == []

    st = record_prompt_sent("work", "gemini-2.5-pro", now=t0)
    assert st.day_count == 1
    assert st.day_utc == "2026-12-11"

    # 1.75s later -> must sleep EXACTLY 3.25s (zero jitter)
    dec2 = enforce_pacing("work", "gemini-2.5-pro", cfg, now=t0 + 1.75, sleep_fn=slept.append)
    assert dec2.waited_s == pytest.approx(3.25)
    assert slept == [pytest.approx(3.25)]

    # 6.0s later -> no sleep needed
    slept.clear()
    dec3 = enforce_pacing("work", "gemini-2.5-pro", cfg, now=t0 + 6.0, sleep_fn=slept.append)
    assert dec3.waited_s == 0.0
    assert slept == []


def test_wait_for_delay_false_fails_fast_with_rate_limited(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    cfg = PacingConfig(min_delay_s=10.0, daily_cap=50, wait_for_delay=False)

    t0 = _ts(2026, 12, 11, 10, 0, 0)
    record_prompt_sent("work", None, now=t0)

    slept: list[float] = []
    with pytest.raises(GemdelegateError) as exc_info:
        enforce_pacing("work", None, cfg, now=t0 + 4.0, sleep_fn=slept.append)

    assert exc_info.value.code == "RATE_LIMITED"
    assert exc_info.value.exit_code == EXIT_RATE_LIMITED
    assert "6.00s" in exc_info.value.message
    assert slept == []


def test_daily_cap_hit_and_utc_day_rollover(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    cfg = PacingConfig(min_delay_s=0.0, daily_cap=2, wait_for_delay=True)

    t_day1 = _ts(2026, 12, 11, 23, 50, 0)
    record_prompt_sent("work", "pro", now=t_day1)
    record_prompt_sent("work", "pro", now=t_day1 + 10)

    # 3rd prompt on same UTC day -> RATE_LIMITED (exit 6)
    with pytest.raises(GemdelegateError) as exc_info:
        enforce_pacing("work", "pro", cfg, now=t_day1 + 20, sleep_fn=lambda _: None)
    assert exc_info.value.code == "RATE_LIMITED"
    assert exc_info.value.exit_code == EXIT_RATE_LIMITED
    assert "2/2" in exc_info.value.message

    # After UTC midnight rollover -> day_count resets to 0 and prompt is allowed
    t_day2 = _ts(2026, 12, 12, 0, 1, 0)
    dec = enforce_pacing("work", "pro", cfg, now=t_day2, sleep_fn=lambda _: None)
    assert dec.waited_s == 0.0
    assert dec.day_count == 0

    st = record_prompt_sent("work", "pro", now=t_day2)
    assert st.day_utc == "2026-12-12"
    assert st.day_count == 1


def test_per_model_cooldown_tracks_models_independently(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    cfg = PacingConfig(min_delay_s=2.0, daily_cap=50, model_cooldown_s=15.0, wait_for_delay=True)

    t0 = _ts(2026, 12, 11, 12, 0, 0)
    record_prompt_sent("work", "Gemini 2.5 Pro", now=t0)

    # Same model (case-insensitive) at t0 + 5s: min_delay_rem=0, model_cooldown_rem=10s -> waits 10s
    slept: list[float] = []
    dec_same = enforce_pacing("work", "gemini 2.5 pro", cfg, now=t0 + 5.0, sleep_fn=slept.append)
    assert dec_same.waited_s == pytest.approx(10.0)
    assert slept == [pytest.approx(10.0)]

    # Different model at t0 + 5s: min_delay_rem=0, no prior cooldown for flash -> waits 0s
    slept.clear()
    dec_other = enforce_pacing("work", "gemini-2.5-flash", cfg, now=t0 + 5.0, sleep_fn=slept.append)
    assert dec_other.waited_s == 0.0
    assert slept == []


def test_zero_daily_cap_and_zero_delay_disable_limits(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    cfg = PacingConfig(min_delay_s=0.0, daily_cap=0, model_cooldown_s=0.0, wait_for_delay=False)

    t0 = _ts(2026, 12, 11, 12, 0, 0)
    for _ in range(5):
        record_prompt_sent("work", None, now=t0)
    dec = enforce_pacing("work", None, cfg, now=t0, sleep_fn=lambda _: None)
    assert dec.waited_s == 0.0
    assert dec.day_count == 5
    assert dec.daily_cap == 0


def test_enforce_pacing_reserve_is_atomic_for_cap_and_delay(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    cfg = PacingConfig(min_delay_s=5.0, daily_cap=2, model_cooldown_s=0.0, wait_for_delay=True)

    t0 = _ts(2026, 12, 11, 10, 0, 0)
    slept: list[float] = []

    d1 = enforce_pacing("work", "pro", cfg, now=t0, sleep_fn=slept.append, reserve=True)
    assert d1.waited_s == 0.0
    assert d1.day_count == 1

    # Concurrent caller at t0 + 1s sees reserved slot and waits 4s, advancing day_count to 2
    d2 = enforce_pacing("work", "pro", cfg, now=t0 + 1.0, sleep_fn=slept.append, reserve=True)
    assert d2.waited_s == pytest.approx(4.0)
    assert d2.day_count == 2

    # 3rd caller hits daily_cap immediately
    with pytest.raises(GemdelegateError) as exc_info:
        enforce_pacing("work", "pro", cfg, now=t0 + 2.0, sleep_fn=slept.append, reserve=True)
    assert exc_info.value.code == "RATE_LIMITED"
