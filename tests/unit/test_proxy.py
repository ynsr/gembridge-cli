"""Unit tests for gemdelegate.proxy: resolution, validation, and TCP/SOCKS5 probe."""

import socket
import threading

import pytest

from gemdelegate.config import Config, ProfileConfig
from gemdelegate.errors import GemdelegateError
from gemdelegate.proxy import parse_proxy_url, resolve_proxy_url, verify_proxy_running


def _start_mock_tcp(reply: bytes | None) -> tuple[int, threading.Thread, threading.Event]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def _serve() -> None:
        srv.settimeout(0.2)
        try:
            while not stop.is_set():
                try:
                    conn, _ = srv.accept()
                except TimeoutError:
                    continue
                with conn:
                    if reply is not None:
                        conn.recv(16)
                        conn.sendall(reply)
        finally:
            srv.close()

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    return port, t, stop


def test_resolve_proxy_precedence():
    cfg = Config()
    profile = ProfileConfig(type="free", proxy="socks5://127.0.0.1:7777")
    assert (
        resolve_proxy_url("socks5://127.0.0.1:9999", profile, cfg, {"GEMDELEGATE_PROXY": "socks5://127.0.0.1:8888"})
        == "socks5://127.0.0.1:9999"
    )
    assert resolve_proxy_url(None, profile, cfg, {"GEMDELEGATE_PROXY": "socks5://127.0.0.1:8888"}) == "socks5://127.0.0.1:8888"
    assert resolve_proxy_url(None, profile, cfg, {}) == "socks5://127.0.0.1:7777"
    assert resolve_proxy_url(None, None, cfg, {}) == "socks5://localhost:20170"


def test_resolve_proxy_empty_raises_config_error():
    cfg = Config()
    cfg.proxy.url = "   "
    with pytest.raises(GemdelegateError) as exc_info:
        resolve_proxy_url(None, None, cfg, {})
    assert exc_info.value.code == "CONFIG_ERROR"
    assert exc_info.value.exit_code == 2


@pytest.mark.parametrize("bad_url", ["", "   ", "ftp://localhost:20170", "socks5://localhost", "socks5://localhost:abc"])
def test_invalid_proxy_url_raises_config_error(bad_url):
    with pytest.raises(GemdelegateError) as exc_info:
        parse_proxy_url(bad_url)
    assert exc_info.value.code == "CONFIG_ERROR"
    assert exc_info.value.exit_code == 2


def test_socks5_probe_success_and_auth_rejection():
    port_ok, t_ok, stop_ok = _start_mock_tcp(b"\x05\x00")
    try:
        parsed = verify_proxy_running(f"socks5://127.0.0.1:{port_ok}", timeout_s=1.0)
        assert parsed.port == port_ok
        assert parsed.scheme == "socks5"
        assert parsed.host == "127.0.0.1"
    finally:
        stop_ok.set()
        t_ok.join(timeout=1.0)

    port_rej, t_rej, stop_rej = _start_mock_tcp(b"\x05\xff")
    try:
        with pytest.raises(GemdelegateError) as exc_info:
            verify_proxy_running(f"socks5://127.0.0.1:{port_rej}", timeout_s=1.0)
        assert exc_info.value.code == "PROXY_UNREACHABLE"
        assert exc_info.value.exit_code == 3
    finally:
        stop_rej.set()
        t_rej.join(timeout=1.0)


def test_http_proxy_probe_tcp_only_succeeds():
    port_ok, t_ok, stop_ok = _start_mock_tcp(None)
    try:
        parsed = verify_proxy_running(f"http://127.0.0.1:{port_ok}", timeout_s=1.0)
        assert parsed.scheme == "http"
        assert parsed.port == port_ok
    finally:
        stop_ok.set()
        t_ok.join(timeout=1.0)


def test_closed_port_raises_proxy_unreachable():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    closed_port = s.getsockname()[1]
    s.close()
    with pytest.raises(GemdelegateError) as exc_info:
        verify_proxy_running(f"socks5://127.0.0.1:{closed_port}", timeout_s=0.5)
    assert exc_info.value.code == "PROXY_UNREACHABLE"
    assert exc_info.value.exit_code == 3


def test_redact_proxy_url_handles_invalid_port_with_credentials():
    from gemdelegate.proxy import redact_proxy_url

    redacted = redact_proxy_url("socks5://alice:secret@127.0.0.1:99999")
    assert "secret" not in redacted
    assert redacted == "socks5://***@127.0.0.1:99999"

    with pytest.raises(GemdelegateError) as exc_info:
        parse_proxy_url("socks5://alice:secret@127.0.0.1:99999")
    assert exc_info.value.code == "CONFIG_ERROR"
    assert "secret" not in exc_info.value.message
