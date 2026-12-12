from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from gemdelegate import cli as cli_mod
from gemdelegate import setup_mcp
from gemdelegate.config import Config
from gemdelegate.errors import GemdelegateError

runner = CliRunner()


def test_register_antigravity_mcp_creates_and_is_idempotent(tmp_path: Path):
    cfg_path = tmp_path / "nested" / "mcp_config.json"

    path1, changed1, entry1 = setup_mcp.register_antigravity_mcp(
        cfg_path, command="/home/bs/.local/bin/gmd", disabled=True
    )
    assert path1 == cfg_path
    assert changed1 is True
    assert entry1 == {"command": "/home/bs/.local/bin/gmd", "args": ["mcp-stdio"], "disabled": True}

    data = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert data == {"mcpServers": {"gmd": entry1}}

    # Second identical call is an idempotent no-op
    _, changed2, _ = setup_mcp.register_antigravity_mcp(cfg_path, command="/home/bs/.local/bin/gmd", disabled=True)
    assert changed2 is False


def test_register_antigravity_mcp_preserves_existing_servers_and_keys(tmp_path: Path):
    cfg_path = tmp_path / "mcp_config.json"
    original = {
        "extraKey": 42,
        "mcpServers": {
            "cua-driver": {"command": "/bin/cua", "args": ["mcp"], "disabled": True},
            "sequential-thinking": {"command": "/bin/seq", "disabled": False},
        },
    }
    cfg_path.write_text(json.dumps(original, indent=2), encoding="utf-8")

    _, changed, _ = setup_mcp.register_antigravity_mcp(cfg_path, command="/usr/local/bin/gmd", disabled=False)
    assert changed is True
    updated = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert updated["extraKey"] == 42
    assert updated["mcpServers"]["cua-driver"] == original["mcpServers"]["cua-driver"]
    assert updated["mcpServers"]["sequential-thinking"] == original["mcpServers"]["sequential-thinking"]
    assert updated["mcpServers"]["gmd"] == {
        "command": "/usr/local/bin/gmd",
        "args": ["mcp-stdio"],
        "disabled": False,
    }


def test_register_antigravity_mcp_rejects_invalid_json_and_non_object(tmp_path: Path):
    bad_json = tmp_path / "bad.json"
    bad_json.write_text("{not valid json", encoding="utf-8")
    with pytest.raises(GemdelegateError) as exc1:
        setup_mcp.register_antigravity_mcp(bad_json, command="/bin/gmd")
    assert exc1.value.code == "CONFIG_ERROR"

    list_json = tmp_path / "list.json"
    list_json.write_text("[]", encoding="utf-8")
    with pytest.raises(GemdelegateError) as exc2:
        setup_mcp.register_antigravity_mcp(list_json, command="/bin/gmd")
    assert exc2.value.code == "CONFIG_ERROR"

    bad_servers = tmp_path / "bad_servers.json"
    bad_servers.write_text(json.dumps({"mcpServers": ["not-a-dict"]}), encoding="utf-8")
    with pytest.raises(GemdelegateError) as exc3:
        setup_mcp.register_antigravity_mcp(bad_servers, command="/bin/gmd")
    assert exc3.value.code == "CONFIG_ERROR"

    with pytest.raises(GemdelegateError) as exc4:
        setup_mcp.register_antigravity_mcp(tmp_path, command="/bin/gmd")
    assert exc4.value.code == "CONFIG_ERROR"


def test_run_setup_and_cli_setup_json(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    cfg_path = tmp_path / "mcp_config.json"
    monkeypatch.setenv("GEMDELEGATE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(setup_mcp, "check_gembridge_health", lambda url: (True, f"HTTP 200 ({url})"))

    res = setup_mcp.run_setup(Config(), mcp_config_path=cfg_path, command="/opt/bin/gmd", enable_in_antigravity=False)
    assert res["changed"] is True
    assert res["disabled_in_antigravity"] is True
    assert res["gembridge_reachable"] is True
    assert res["gembridge_ui_url"] == "http://127.0.0.1:8787/ui"

    # CLI invocation (--json) on already-configured file -> changed=False
    cli_res = runner.invoke(
        cli_mod.app,
        ["setup", "--mcp-config", str(cfg_path), "--command", "/opt/bin/gmd", "--json"],
    )
    assert cli_res.exit_code == 0, cli_res.output
    payload = json.loads(cli_res.stdout)
    assert payload["changed"] is False
    assert payload["server_name"] == "gmd"
    assert payload["args"] == ["mcp-stdio"]

    # CLI human output with --enable-in-antigravity
    cli_human = runner.invoke(
        cli_mod.app,
        ["setup", "--mcp-config", str(cfg_path), "--command", "/opt/bin/gmd", "--enable-in-antigravity"],
    )
    assert cli_human.exit_code == 0, cli_human.output
    assert "updated" in cli_human.stdout
    assert "disabled=False" in cli_human.stdout
    assert "http://127.0.0.1:8787/ui" in cli_human.stdout

    # Re-running default setup preserves disabled=False and user-added keys like env
    raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    raw["mcpServers"]["gmd"]["env"] = {"GEMDELEGATE_STATE_DIR": "/tmp/custom"}
    cfg_path.write_text(json.dumps(raw), encoding="utf-8")
    cfg_path.chmod(0o640)

    monkeypatch.setattr(setup_mcp, "check_gembridge_health", lambda url: (False, f"unreachable ({url})"))
    cli_again = runner.invoke(
        cli_mod.app,
        ["setup", "--mcp-config", str(cfg_path), "--command", "/opt/bin/gmd2"],
    )
    assert cli_again.exit_code == 0, cli_again.output
    assert "unreachable" in cli_again.stdout
    assert "disabled=False" in cli_again.stdout
    reloaded = json.loads(cfg_path.read_text(encoding="utf-8"))
    assert reloaded["mcpServers"]["gmd"]["env"] == {"GEMDELEGATE_STATE_DIR": "/tmp/custom"}
    assert reloaded["mcpServers"]["gmd"]["disabled"] is False
    assert (cfg_path.stat().st_mode & 0o777) == 0o640


def test_setup_helpers_and_atomic_error_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    assert setup_mcp.derive_gembridge_ui_url("http://127.0.0.1:9999/health") == "http://127.0.0.1:9999/ui"
    assert setup_mcp.derive_gembridge_ui_url("not-a-url") == "http://127.0.0.1:8787/ui"

    assert setup_mcp.resolve_gmd_command("  /custom/gmd  ") == "/custom/gmd"
    monkeypatch.setattr(setup_mcp.shutil, "which", lambda name: "/usr/bin/gmd")
    assert setup_mcp.resolve_gmd_command() == "/usr/bin/gmd"
    monkeypatch.setattr(setup_mcp.shutil, "which", lambda name: None)
    monkeypatch.setattr(setup_mcp.sys, "executable", str(tmp_path / "python"))
    assert setup_mcp.resolve_gmd_command() == "gmd"
    sibling = tmp_path / "gmd"
    sibling.write_text("#!/bin/sh\n", encoding="utf-8")
    assert setup_mcp.resolve_gmd_command() == str(sibling)

    # Parent path component is a regular file -> mkdir OSError wrapped as CONFIG_ERROR
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(GemdelegateError) as exc_mkdir:
        setup_mcp.register_antigravity_mcp(blocker / "mcp_config.json", command="/bin/gmd")
    assert exc_mkdir.value.code == "CONFIG_ERROR"

    # Failure during fsync cleans up temporary file
    out_dir = tmp_path / "atomic"
    out_dir.mkdir()
    monkeypatch.setattr(setup_mcp.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("ENOSPC")))
    with pytest.raises(GemdelegateError) as exc_write:
        setup_mcp.register_antigravity_mcp(out_dir / "mcp_config.json", command="/bin/gmd")
    assert exc_write.value.code == "CONFIG_ERROR"
    assert list(out_dir.glob(".mcp_config.*.tmp")) == []
