"""Offline unit tests for M1 safety core: identity guard, path denylist, halt state, rotation audit, and redaction."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from typer.testing import CliRunner

from gemdelegate.backend import PlaywrightBackend
from gemdelegate.cli import app
from gemdelegate.config import Config, ProfileConfig, add_profile, resolve_profile_dir
from gemdelegate.errors import EXIT_NEEDS_HUMAN, EXIT_RATE_LIMITED, GemdelegateError
from gemdelegate.locking import BrowserMetadata, read_browser_metadata, write_browser_metadata
from gemdelegate.proxy import parse_proxy_url, redact_proxy_url, verify_proxy_running
from gemdelegate.safety import (
    clear_halt_state,
    find_recent_halt_warning,
    halt_profile,
    hash_email,
    read_halt_state,
    read_identity_marker,
    rotation_audit_path,
    verify_account_identity,
    write_halt_state,
    write_identity_marker,
)
from gemdelegate.timezone import verify_timezone

runner = CliRunner()


def test_identity_guard_fail_closed(tmp_path: Path) -> None:
    pdir = tmp_path / "data" / "profiles" / "side1"
    # Missing marker -> fail closed
    with pytest.raises(GemdelegateError) as exc_no_marker:
        verify_account_identity(["side@example.com"], None)
    assert exc_no_marker.value.code == "ACCOUNT_MISMATCH"
    assert exc_no_marker.value.exit_code == EXIT_NEEDS_HUMAN

    marker = write_identity_marker(pdir, "Side@Example.com", created_via="login")
    assert read_identity_marker(pdir) == marker

    # Missing observed email -> fail closed
    with pytest.raises(GemdelegateError) as exc_missing:
        verify_account_identity([], marker)
    assert exc_missing.value.code == "ACCOUNT_MISMATCH"

    # Multiple accounts -> fail closed
    with pytest.raises(GemdelegateError) as exc_multi:
        verify_account_identity(["side@example.com", "other@example.com"], marker)
    assert exc_multi.value.code == "ACCOUNT_MISMATCH"

    # Forbidden hash -> fail closed
    with pytest.raises(GemdelegateError) as exc_forb:
        verify_account_identity(["side@example.com"], marker, forbidden_hashes=[hash_email("side@example.com")])
    assert exc_forb.value.code == "ACCOUNT_MISMATCH"

    # Different account -> fail closed
    with pytest.raises(GemdelegateError) as exc_diff:
        verify_account_identity(["wrong@example.com"], marker)
    assert exc_diff.value.code == "ACCOUNT_MISMATCH"

    # Exact match -> pass
    assert verify_account_identity(["SIDE@example.com"], marker, forbidden_hashes=[hash_email("main@example.com")]) == (
        "side@example.com"
    )


def test_profile_path_denylist_and_data_dir_containment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GEMDELEGATE_DATA_DIR", str(tmp_path / "data"))
    # System browser dirs denied
    for bad in (
        Path.home() / ".config" / "google-chrome" / "Default",
        Path.home() / ".config" / "BraveSoftware" / "Brave-Browser",
    ):
        with pytest.raises(GemdelegateError) as exc:
            resolve_profile_dir("work", ProfileConfig(type="paid", user_data_dir=str(bad)))
        assert exc.value.code == "CONFIG_ERROR"

    # Outside data_dir()/profiles denied
    with pytest.raises(GemdelegateError) as exc_out:
        resolve_profile_dir("work", ProfileConfig(type="paid", user_data_dir=str(tmp_path / "elsewhere")))
    assert exc_out.value.code == "CONFIG_ERROR"


def test_halt_state_closes_browser_and_resume_clears(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GEMDELEGATE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("GEMDELEGATE_DATA_DIR", str(tmp_path / "data"))
    _, pdir = add_profile("work", "paid")

    closed: list[Path] = []
    monkeypatch.setattr("gemdelegate.browser_cdp.close_profile_browser", lambda d: closed.append(d))

    state = halt_profile(pdir, profile="work", code="RATE_LIMITED", reason="HTTP 429")
    assert state.code == "RATE_LIMITED"
    assert closed == [pdir]
    assert read_halt_state(pdir) is not None

    # CLI profile resume clears .halted.json
    res = runner.invoke(app, ["profile", "resume", "work", "--json"])
    assert res.exit_code == 0
    assert json.loads(res.stdout)["resumed"] is True
    assert read_halt_state(pdir) is None
    assert clear_halt_state(pdir) is False


def test_manual_rotation_audit_and_recent_halt_warning(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GEMDELEGATE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("GEMDELEGATE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))

    _, dir_a = add_profile("side-a", "paid", set_default=True)
    _, dir_b = add_profile("side-b", "paid")

    # Halt side-a -> rotating TO side-a is refused
    write_halt_state(dir_a, profile="side-a", code="RATE_LIMITED", reason="HTTP 429")
    res_halted = runner.invoke(app, ["profile", "rotate", "side-a"])
    assert isinstance(res_halted.exception, GemdelegateError)
    assert res_halted.exception.code == "PROFILE_HALTED"
    assert res_halted.exception.exit_code == EXIT_NEEDS_HUMAN

    # Rotating to side-b succeeds, warns about recent halt on side-a, and appends audit log
    res_rot = runner.invoke(app, ["profile", "rotate", "side-b", "--json"])
    assert res_rot.exit_code == 0
    payload = json.loads(res_rot.stdout)
    assert payload["default_profile"] == "side-b"
    assert "RATE_LIMITED" in payload["warning"]

    audit_file = rotation_audit_path(tmp_path / "state")
    entries = [json.loads(line) for line in audit_file.read_text(encoding="utf-8").splitlines()]
    assert len(entries) == 1
    assert entries[0]["action"] == "rotate"
    assert entries[0]["from_profile"] == "side-a"
    assert entries[0]["to_profile"] == "side-b"

    # Old halt outside window produces no warning
    old_now = datetime.now(UTC) + timedelta(seconds=3600)
    warn = find_recent_halt_warning(
        {"side-a": dir_a, "side-b": dir_b}, target_profile="side-b", window_s=900, now=old_now
    )
    assert warn is None


def test_proxy_credential_redaction_everywhere(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    secret_url = "socks5://alice:supersecret@127.0.0.1:1"
    assert redact_proxy_url(secret_url) == "socks5://***@127.0.0.1:1"
    assert "supersecret" not in redact_proxy_url(secret_url)

    # Error message redacts credentials
    with pytest.raises(GemdelegateError) as exc:
        verify_proxy_running(secret_url, timeout_s=0.1)
    assert "supersecret" not in exc.value.message
    assert "supersecret" not in (exc.value.hint or "")

    with pytest.raises(GemdelegateError) as exc_bad:
        parse_proxy_url("ftp://alice:supersecret@127.0.0.1:21")
    assert "supersecret" not in exc_bad.value.message

    # tz_cache.json redacts credentials in cache key
    cfg = Config()
    cfg.proxy.timezone = "America/New_York"
    transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, json={"ip": "1.2.3.4", "timezone": "America/New_York"})
    )
    verify_timezone(secret_url, "America/New_York", cfg, transport=transport)
    cache_text = (tmp_path / "state" / "tz_cache.json").read_text(encoding="utf-8")
    assert "supersecret" not in cache_text
    assert "socks5://***@127.0.0.1:1" in cache_text

    # .browser.json redacts credentials
    pdir = tmp_path / "data" / "profiles" / "p1"
    pdir.mkdir(parents=True)
    write_browser_metadata(
        pdir,
        BrowserMetadata(pid=1, ws_url="ws://127.0.0.1:9222/devtools/browser/1", proxy_url=secret_url, timezone="UTC"),
    )
    raw = (pdir / ".browser.json").read_text(encoding="utf-8")
    assert "supersecret" not in raw
    assert read_browser_metadata(pdir) is None or "supersecret" not in (pdir / ".browser.json").read_text()


class _FakeLocator:
    def __init__(self, attrs: list[dict[str, str | None]] | None = None, visible: bool = False) -> None:
        self._attrs = attrs or []
        self._visible = visible

    @property
    def first(self) -> _FakeLocator:
        return self

    async def count(self) -> int:
        return len(self._attrs)

    def nth(self, idx: int) -> _FakeLocator:
        return _FakeLocator([self._attrs[idx]], visible=self._visible)

    async def get_attribute(self, name: str) -> str | None:
        if not self._attrs:
            return None
        return self._attrs[0].get(name)

    async def wait_for(self, **_kwargs: object) -> None:
        if not self._visible:
            raise RuntimeError("not visible")


class _FakePage:
    def __init__(self, url: str, locators: dict[str, _FakeLocator] | None = None) -> None:
        self.url = url
        self._locators = locators or {}

    def locator(self, selector: str) -> _FakeLocator:
        return self._locators.get(selector, _FakeLocator())


def test_backend_language_independent_stop_conditions_and_identity(tmp_path: Path) -> None:
    be = PlaywrightBackend()

    # HTTP 429 -> RATE_LIMITED (exit 6)
    page_ok = _FakePage("https://gemini.google.com/app", {"html": _FakeLocator([{"lang": "en"}])})
    with pytest.raises(GemdelegateError) as exc_429:
        asyncio.run(be._check_page_state(page_ok, [("https://gemini.google.com/app", 429)]))
    assert exc_429.value.code == "RATE_LIMITED"
    assert exc_429.value.exit_code == EXIT_RATE_LIMITED

    # HTTP 403 -> VERIFICATION_REQUIRED (exit 5)
    with pytest.raises(GemdelegateError) as exc_403:
        asyncio.run(be._check_page_state(page_ok, [("https://gemini.google.com/app", 403)]))
    assert exc_403.value.code == "VERIFICATION_REQUIRED"
    assert exc_403.value.exit_code == EXIT_NEEDS_HUMAN

    # Redirect to accounts.google.com -> LOGIN_REQUIRED
    page_login = _FakePage("https://accounts.google.com/v3/signin")
    with pytest.raises(GemdelegateError) as exc_login:
        asyncio.run(be._check_page_state(page_login))
    assert exc_login.value.code == "LOGIN_REQUIRED"

    # Redirect to /sorry/ -> VERIFICATION_REQUIRED
    page_sorry = _FakePage("https://www.google.com/sorry/index")
    with pytest.raises(GemdelegateError) as exc_sorry:
        asyncio.run(be._check_page_state(page_sorry))
    assert exc_sorry.value.code == "VERIFICATION_REQUIRED"

    # Identity extraction from language-independent account link aria-label
    pdir = tmp_path / "data" / "profiles" / "side1"
    write_identity_marker(pdir, "side@example.com", created_via="login")
    page_id = _FakePage(
        "https://gemini.google.com/app",
        {
            'a[href*="accounts.google.com"]': _FakeLocator(
                [{"aria-label": "Google Account: Side User (side@example.com)"}]
            )
        },
    )
    assert asyncio.run(be._verify_page_identity(page_id, pdir)) == "side@example.com"
    _ = SimpleNamespace  # keep import used if needed


def test_find_recent_halt_warning_handles_naive_iso_timestamp(tmp_path: Path) -> None:
    pdir = tmp_path / "profiles" / "side-a"
    state = write_halt_state(pdir, profile="side-a", code="RATE_LIMITED", reason="HTTP 429")
    # Rewrite halted_at as naive ISO timestamp
    halted_file = pdir / ".halted.json"
    data = json.loads(halted_file.read_text(encoding="utf-8"))
    naive_now = datetime.now(UTC).replace(tzinfo=None)
    data["halted_at"] = naive_now.isoformat()
    halted_file.write_text(json.dumps(data), encoding="utf-8")
    _ = state

    warn = find_recent_halt_warning(
        {"side-a": pdir, "side-b": tmp_path / "profiles" / "side-b"},
        target_profile="side-b",
        window_s=900,
        now=datetime.now(UTC),
    )
    assert warn is not None
    assert "RATE_LIMITED" in warn
