import pytest

from gemdelegate.backend import FakeBackend
from gemdelegate.errors import GemdelegateError
from gemdelegate.login import run_login


def test_login_succeeds_when_authenticated(tmp_path):
    fb = FakeBackend(authenticated=True)
    ok = run_login(
        "personal",
        tmp_path / "prof",
        proxy_url="socks5://localhost:20170",
        timezone="America/New_York",
        max_concurrency=3,
        timeout_s=10.0,
        backend=fb,
    )
    assert ok is True
    assert fb.closed_browser_calls == 2


def test_login_raises_if_probe_still_unauthenticated(tmp_path):
    fb = FakeBackend(authenticated=False)
    with pytest.raises(GemdelegateError) as exc_info:
        run_login(
            "personal",
            tmp_path / "prof",
            proxy_url="socks5://localhost:20170",
            timezone="America/New_York",
            max_concurrency=3,
            timeout_s=10.0,
            backend=fb,
        )
    assert exc_info.value.code == "LOGIN_REQUIRED"
    assert exc_info.value.exit_code == 3
    assert fb.closed_browser_calls == 2
