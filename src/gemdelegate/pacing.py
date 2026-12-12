"""pacing.py: Deterministic, zero-jitter per-profile pacing and daily cap enforcement."""

from __future__ import annotations

import contextlib
import datetime
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

import pydantic
from filelock import FileLock

from .config import PacingConfig, state_dir
from .errors import GemdelegateError


class PacingState(pydantic.BaseModel):
    last_prompt_ts: float = 0.0
    day_utc: str = ""
    day_count: int = 0
    model_last_ts: dict[str, float] = pydantic.Field(default_factory=dict)


class PacingDecision(NamedTuple):
    waited_s: float
    day_count: int
    daily_cap: int


def _utc_day(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts, tz=datetime.UTC).strftime("%Y-%m-%d")


def _model_key(model: str | None) -> str:
    return (model or "").strip().lower() or "__default__"


def _pacing_paths(profile_name: str) -> tuple[Path, Path]:
    base = state_dir() / "pacing"
    base.mkdir(parents=True, exist_ok=True)
    return base / f"{profile_name}.json", base / f"{profile_name}.lock"


def _read_state(path: Path) -> PacingState:
    if not path.exists():
        return PacingState()
    try:
        return PacingState.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return PacingState()


def _write_state(path: Path, state: PacingState) -> None:
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(state.model_dump_json(indent=2) + "\n", encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(tmp, 0o600)
    tmp.replace(path)


def enforce_pacing(
    profile_name: str,
    model: str | None,
    cfg: PacingConfig,
    *,
    now: float | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    reserve: bool = False,
) -> PacingDecision:
    """Enforce deterministic daily cap, min_delay_s, and per-model cooldown (zero jitter)."""
    ts = time.time() if now is None else float(now)
    today = _utc_day(ts)
    state_path, lock_path = _pacing_paths(profile_name)

    with FileLock(str(lock_path), timeout=30.0):
        state = _read_state(state_path)
        if state.day_utc != today:
            state.day_utc = today
            state.day_count = 0

        if cfg.daily_cap > 0 and state.day_count >= cfg.daily_cap:
            raise GemdelegateError(
                "RATE_LIMITED",
                f"profile {profile_name!r} reached daily cap ({state.day_count}/{cfg.daily_cap} for {today} UTC)",
                "wait until UTC midnight or increase [pacing].daily_cap; do not switch profiles to bypass limits",
            )

        min_delay_rem = 0.0
        if cfg.min_delay_s > 0 and state.last_prompt_ts > 0:
            min_delay_rem = max(0.0, cfg.min_delay_s - (ts - state.last_prompt_ts))

        model_cooldown_rem = 0.0
        mkey = _model_key(model)
        last_model_ts = state.model_last_ts.get(mkey, 0.0)
        if cfg.model_cooldown_s > 0 and last_model_ts > 0:
            model_cooldown_rem = max(0.0, cfg.model_cooldown_s - (ts - last_model_ts))

        wait_s = max(0.0, min_delay_rem, model_cooldown_rem)
        day_count = state.day_count

        if wait_s > 0 and not cfg.wait_for_delay:
            raise GemdelegateError(
                "RATE_LIMITED",
                f"profile {profile_name!r} pacing delay active ({wait_s:.2f}s remaining)",
                "wait for the pacing delay or set [pacing].wait_for_delay = true",
            )

        if reserve:
            reserved_ts = ts + wait_s
            reserved_day = _utc_day(reserved_ts)
            if reserved_day != state.day_utc:
                state.day_utc = reserved_day
                state.day_count = 0
            state.last_prompt_ts = reserved_ts
            state.day_count += 1
            state.model_last_ts[mkey] = reserved_ts
            _write_state(state_path, state)
            day_count = state.day_count

    if wait_s > 0:
        sleep_fn(wait_s)

    return PacingDecision(waited_s=wait_s, day_count=day_count, daily_cap=cfg.daily_cap)


def record_prompt_sent(
    profile_name: str,
    model: str | None,
    *,
    now: float | None = None,
) -> PacingState:
    """Atomically record a dispatched prompt timestamp and increment the UTC day counter."""
    ts = time.time() if now is None else float(now)
    today = _utc_day(ts)
    state_path, lock_path = _pacing_paths(profile_name)

    with FileLock(str(lock_path), timeout=30.0):
        state = _read_state(state_path)
        if state.day_utc != today:
            state.day_utc = today
            state.day_count = 0
        state.last_prompt_ts = ts
        state.day_count += 1
        state.model_last_ts[_model_key(model)] = ts
        _write_state(state_path, state)
        return state
