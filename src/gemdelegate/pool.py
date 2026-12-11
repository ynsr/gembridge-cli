"""pool.py: profile selection and round-robin concurrency pool."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import NamedTuple

from filelock import FileLock

from .config import Config, ProfileConfig, ProfileType, resolve_profile_dir, state_dir
from .errors import GemdelegateError
from .locking import SlotLease, acquire_slot, try_acquire_slot


class AcquiredProfile(NamedTuple):
    name: str
    profile: ProfileConfig
    profile_dir: Path
    lease: SlotLease


def _load_rr_state(path: Path) -> dict[str, int]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): int(v) for k, v in raw.items() if isinstance(v, int) and not isinstance(v, bool)}
    except (OSError, ValueError, TypeError):
        pass
    return {}


def _save_rr_state(path: Path, state: dict[str, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def resolve_profile_for_status(
    cfg: Config,
    *,
    profile_name: str | None = None,
    profile_type: ProfileType | None = None,
) -> tuple[str, ProfileConfig, Path]:
    if profile_name and profile_type:
        raise GemdelegateError(
            "INVALID_INPUT",
            "--profile and --profile-type are mutually exclusive",
            "pass either --profile <name> or --profile-type free|paid",
        )
    if profile_name:
        if profile_name not in cfg.profiles:
            raise GemdelegateError(
                "PROFILE_NOT_FOUND",
                f"profile {profile_name!r} is not configured",
                "run `gemdelegate profile list` or `gemdelegate profile add`",
            )
        p = cfg.profiles[profile_name]
        return profile_name, p, resolve_profile_dir(profile_name, p)
    if profile_type:
        candidates = [(n, p) for n, p in cfg.profiles.items() if p.enabled and p.type == profile_type]
        if not candidates:
            raise GemdelegateError(
                "NO_PROFILE_AVAILABLE",
                f"no enabled profile of type {profile_type!r} is configured",
                f"add one with `gemdelegate profile add <name> --type {profile_type}`",
            )
        n, p = candidates[0]
        return n, p, resolve_profile_dir(n, p)
    if not cfg.default_profile or cfg.default_profile not in cfg.profiles:
        raise GemdelegateError(
            "CONFIG_ERROR",
            "no default profile configured",
            "run `gemdelegate profile add <name> --type free|paid --set-default`",
        )
    p = cfg.profiles[cfg.default_profile]
    return cfg.default_profile, p, resolve_profile_dir(cfg.default_profile, p)


def resolve_and_acquire_profile(
    cfg: Config,
    *,
    profile_name: str | None = None,
    profile_type: ProfileType | None = None,
    wait_s: float | None = None,
) -> AcquiredProfile:
    if profile_name and profile_type:
        raise GemdelegateError(
            "INVALID_INPUT",
            "--profile and --profile-type are mutually exclusive",
            "pass either --profile <name> or --profile-type free|paid",
        )
    effective_wait = wait_s if wait_s is not None else float(cfg.limits.lock_wait_s)

    if profile_name or not profile_type:
        name, prof, pdir = resolve_profile_for_status(cfg, profile_name=profile_name)
        if not prof.enabled:
            raise GemdelegateError(
                "CONFIG_ERROR",
                f"profile {name!r} is disabled",
                "enable it in config.toml or choose another profile",
            )
        lease = acquire_slot(pdir, prof.max_concurrency, effective_wait)
        return AcquiredProfile(name=name, profile=prof, profile_dir=pdir, lease=lease)

    candidates = [
        (n, p, resolve_profile_dir(n, p)) for n, p in cfg.profiles.items() if p.enabled and p.type == profile_type
    ]
    if not candidates:
        raise GemdelegateError(
            "NO_PROFILE_AVAILABLE",
            f"no enabled profile of type {profile_type!r} is configured",
            f"add one with `gemdelegate profile add <name> --type {profile_type}`",
        )

    sdir = state_dir()
    sdir.mkdir(parents=True, exist_ok=True)
    rr_path = sdir / "rr_state.json"
    rr_lock = FileLock(str(sdir / ".rr.lock"), timeout=10.0)
    deadline = time.monotonic() + max(effective_wait, 0.0)

    while True:
        with rr_lock:
            state = _load_rr_state(rr_path)
            cursor = state.get(profile_type, 0) % len(candidates)
            for offset in range(len(candidates)):
                idx = (cursor + offset) % len(candidates)
                name, prof, pdir = candidates[idx]
                maybe_lease = try_acquire_slot(pdir, prof.max_concurrency)
                if maybe_lease is not None:
                    state[profile_type] = (idx + 1) % len(candidates)
                    _save_rr_state(rr_path, state)
                    return AcquiredProfile(name=name, profile=prof, profile_dir=pdir, lease=maybe_lease)
        if time.monotonic() >= deadline:
            raise GemdelegateError(
                "PROFILE_BUSY",
                f"all enabled {profile_type!r} profiles are at max concurrency",
                "wait for active requests to finish or add another profile of this type",
            )
        time.sleep(0.03)
