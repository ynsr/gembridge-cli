import pytest

from gemdelegate.backend import FakeBackend
from gemdelegate.errors import EXIT_NEEDS_HUMAN, GemdelegateError
from gemdelegate.login import run_login
from gemdelegate.safety import read_halt_state, read_identity_marker, write_halt_state


def test_login_succeeds_writes_identity_marker_and_clears_halt(tmp_path):
    pdir = tmp_path / "data" / "profiles" / "work"
    write_halt_state(pdir, profile="work", code="LOGIN_REQUIRED", reason="expired")
    fb = FakeBackend(authenticated=True)
    ok = run_login(
        "work",
        pdir,
        proxy_url="socks5://127.0.0.1:20170",
        timezone="America/New_York",
        max_concurrency=1,
        expected_email="Side@Example.com",
        backend=fb,
    )
    assert ok is True
    assert fb.closed_browser_calls >= 2
    marker = read_identity_marker(pdir)
    assert marker is not None
    assert marker.expected_email == "side@example.com"
    assert marker.created_via == "login"
    assert read_halt_state(pdir) is None


def test_login_raises_if_probe_still_unauthenticated(tmp_path):
    pdir = tmp_path / "data" / "profiles" / "work"
    fb = FakeBackend(authenticated=False)
    with pytest.raises(GemdelegateError) as exc:
        run_login(
            "work",
            pdir,
            proxy_url="socks5://127.0.0.1:20170",
            timezone="America/New_York",
            max_concurrency=1,
            expected_email="side@example.com",
            backend=fb,
        )
    assert exc.value.code == "LOGIN_REQUIRED"
    assert exc.value.exit_code == EXIT_NEEDS_HUMAN
    assert read_identity_marker(pdir) is None
