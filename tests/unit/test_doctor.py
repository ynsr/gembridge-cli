"""Unit tests for doctor.py."""

from __future__ import annotations

import socket
import threading

import httpx

from gembridge.backend import FakeBackend
from gembridge.config import Config, ProfileConfig
from gembridge.doctor import run_doctor


def _start_socks5_stub() -> tuple[socket.socket, int]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(5)
    port = srv.getsockname()[1]

    def _serve() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                break
            with conn:
                data = conn.recv(16)
                if data.startswith(b"\x05"):
                    conn.sendall(b"\x05\x00")

    threading.Thread(target=_serve, daemon=True).start()
    return srv, port


def test_doctor_reports_missing_when_proxy_down(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMBRIDGE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("GEMBRIDGE_STATE_DIR", str(tmp_path / "state"))
    cfg = Config(default_profile="p1", profiles={"p1": ProfileConfig(type="free", user_data_dir=str(tmp_path / "p1"))})
    cfg.proxy.url = "socks5://127.0.0.1:1"
    ok, checks = run_doctor(cfg, backend=FakeBackend())
    assert ok is False
    assert any(c["name"] == "proxy" and c["ok"] is False for c in checks)


def test_doctor_reports_ok_when_proxy_tz_and_auth_pass(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMBRIDGE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("GEMBRIDGE_STATE_DIR", str(tmp_path / "state"))
    srv, port = _start_socks5_stub()
    try:
        cfg = Config(
            default_profile="p1",
            profiles={"p1": ProfileConfig(type="free", user_data_dir=str(tmp_path / "p1"))},
        )
        cfg.proxy.url = f"socks5://127.0.0.1:{port}"
        cfg.proxy.timezone = "America/New_York"
        transport = httpx.MockTransport(
            lambda _req: httpx.Response(200, json={"ip": "1.2.3.4", "timezone": "America/New_York"})
        )
        ok, checks = run_doctor(cfg, backend=FakeBackend(authenticated=True), geoip_transport=transport)
        assert ok is True
        assert any(c["name"] == "proxy" and c["ok"] is True for c in checks)
        assert any(c["name"] == "timezone" and c["ok"] is True for c in checks)
        assert any(c["name"] == "auth" and c["ok"] is True for c in checks)
    finally:
        srv.close()
