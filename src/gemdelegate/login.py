"""login.py: exclusive headed login flow + headless auth probe."""

from __future__ import annotations

import asyncio
from pathlib import Path

from .backend import GeminiBackend, PlaywrightBackend
from .errors import GemdelegateError
from .locking import acquire_all_slots
from .safety import clear_halt_state, write_identity_marker


def run_login(
    profile_name: str,
    profile_dir: Path,
    *,
    proxy_url: str,
    timezone: str,
    max_concurrency: int,
    timeout_s: float = 600.0,
    browser_binary: str = "",
    extra_args: list[str] | None = None,
    password_store: str = "auto",
    expected_email: str | None = None,
    backend: GeminiBackend | None = None,
) -> bool:
    be = backend or PlaywrightBackend()
    with acquire_all_slots(profile_dir, max_concurrency, wait_s=10.0):
        be.close_profile_browser(profile_dir)
        try:
            asyncio.run(
                be.headed_login(
                    profile_dir=profile_dir,
                    proxy_url=proxy_url,
                    timezone=timezone,
                    timeout_s=timeout_s,
                    browser_binary=browser_binary,
                    extra_args=extra_args,
                    password_store=password_store,
                )
            )
            ok = asyncio.run(
                be.probe_auth(
                    profile_dir=profile_dir,
                    proxy_url=proxy_url,
                    timezone=timezone,
                    max_concurrency=max_concurrency,
                    browser_binary=browser_binary,
                    extra_args=extra_args,
                    password_store=password_store,
                )
            )
            if not ok:
                raise GemdelegateError(
                    "LOGIN_REQUIRED",
                    f"profile {profile_name!r} is still not authenticated after login",
                    f"run `gmd login --profile {profile_name}` and sign in before closing the window",
                )
            if expected_email:
                write_identity_marker(profile_dir, expected_email, created_via="login")
            clear_halt_state(profile_dir)
            return True
        finally:
            be.close_profile_browser(profile_dir)
