"""Unit tests for cli.py."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from gemdelegate.cli import app

runner = CliRunner()


def test_help_and_help_json():
    res_full = runner.invoke(app, ["--help"])
    assert res_full.exit_code == 0
    assert "NAME:" in res_full.stdout
    assert "COMMANDS" in res_full.stdout
    assert "Exit codes:" in res_full.stdout

    res_json = runner.invoke(app, ["--help-json"])
    assert res_json.exit_code == 0
    data = json.loads(res_json.stdout)
    assert data["name"] == "gemdelegate"
    assert len(data["commands"]) >= 5


def test_schema_command():
    res = runner.invoke(app, ["schema"])
    assert res.exit_code == 0
    data = json.loads(res.stdout)
    assert "field_discovery" in data
    assert "profiles" in data["field_discovery"]
    assert "config_schema" in data


def test_profile_crud_and_csv_header(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMDELEGATE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("GEMDELEGATE_DATA_DIR", str(tmp_path / "data"))

    # Empty profile list in CSV still emits header row
    res_csv = runner.invoke(app, ["profile", "list", "-o", "csv"])
    assert res_csv.exit_code == 0
    assert (
        res_csv.stdout.splitlines()[0]
        == "name,type,default_model,max_concurrency,enabled,browser_binary,identity,halted,imported,user_data_dir"
    )

    # Add, show, use, dry-run remove, remove
    res_add = runner.invoke(app, ["profile", "add", "work", "--type", "paid", "--default", "--json"])
    assert res_add.exit_code == 0
    assert json.loads(res_add.stdout)["name"] == "work"

    res_show = runner.invoke(app, ["profile", "show", "work", "--json"])
    assert res_show.exit_code == 0
    assert json.loads(res_show.stdout)["type"] == "paid"

    res_use = runner.invoke(app, ["profile", "use", "work", "--json"])
    assert res_use.exit_code == 0
    assert json.loads(res_use.stdout)["default_profile"] == "work"

    res_dry = runner.invoke(app, ["profile", "remove", "ghost", "--dry-run"])
    assert res_dry.exit_code == 0
    assert "exists: false" in res_dry.stdout

    res_rm = runner.invoke(app, ["profile", "remove", "work", "--yes", "--json"])
    assert res_rm.exit_code == 0
    assert json.loads(res_rm.stdout)["removed"] == "work"


def test_completions_show_bash():
    res = runner.invoke(app, ["completions", "show", "bash"])
    assert res.exit_code == 0
    assert "_GEMDELEGATE_COMPLETE" in res.stdout


def test_ask_command_and_spec_aliases(monkeypatch, tmp_path):
    from gemdelegate import cli as cli_mod
    from gemdelegate.runner import AskResult

    captured: dict[str, object] = {}

    def _fake_ask(cfg, **kwargs):
        captured.update(kwargs)
        return AskResult(
            response="hello world",
            model="gemini-2.5-pro",
            profile="work",
            profile_type="paid",
            chat_url="https://gemini.google.com/app/abc",
            repo_path=str(tmp_path),
            elapsed_ms=42,
            completed_at="2026-12-10T00:00:00Z",
        )

    monkeypatch.setenv("GEMDELEGATE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setattr(cli_mod, "execute_ask", _fake_ask)
    prompt_file = tmp_path / "p.txt"
    prompt_file.write_text("hi", encoding="utf-8")

    res = runner.invoke(
        app,
        [
            "ask",
            "--prompt-file",
            str(prompt_file),
            "--repo-path",
            str(tmp_path),
            "--profile",
            "work",
            "--json",
        ],
    )
    assert res.exit_code == 0
    payload = json.loads(res.stdout)
    assert payload["response"] == "hello world"
    assert captured["prompt_file"] == prompt_file
    assert captured["repo_path"] == tmp_path
    assert captured["profile_name"] == "work"


def test_status_and_doctor_commands(monkeypatch, tmp_path):
    from gemdelegate import cli as cli_mod
    from gemdelegate.runner import StatusResult

    monkeypatch.setenv("GEMDELEGATE_CONFIG_DIR", str(tmp_path / "cfg"))
    seen: dict[str, object] = {}

    def _fake_status(cfg, **kwargs):
        seen.update(kwargs)
        return StatusResult(
            profile="work",
            profile_type="paid",
            proxy_url="socks5://localhost:20170",
            timezone="America/New_York",
            detected_timezone="America/New_York",
            authenticated=True,
            active_slots=0,
            max_concurrency=3,
        )

    monkeypatch.setattr(cli_mod, "execute_status", _fake_status)
    res_status = runner.invoke(app, ["status", "--profile", "work", "-o", "json"])
    assert res_status.exit_code == 0
    assert json.loads(res_status.stdout)["profile"] == "work"
    assert seen["profile_name"] == "work"

    monkeypatch.setattr(
        cli_mod,
        "run_doctor",
        lambda cfg, **kwargs: (True, [{"name": "proxy", "ok": True, "detail": "ok"}]),
    )
    res_doc = runner.invoke(app, ["doctor", "-o", "json"])
    assert res_doc.exit_code == 0
    assert json.loads(res_doc.stdout)["status"] == "ok"


def test_profile_add_spec_aliases(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMDELEGATE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("GEMDELEGATE_DATA_DIR", str(tmp_path / "data"))
    res = runner.invoke(
        app,
        [
            "profile",
            "add",
            "aliasprof",
            "--type",
            "paid",
            "--default-model",
            "gemini-2.5-pro",
            "--set-default",
            "--json",
        ],
    )
    assert res.exit_code == 0
    data = json.loads(res.stdout)
    assert data["name"] == "aliasprof"
    assert data["default"] is True


def test_import_brave_removed_and_profile_list_flags_legacy_imported(monkeypatch, tmp_path):
    from gemdelegate.config import add_profile
    from gemdelegate.safety import write_identity_marker

    monkeypatch.setenv("GEMDELEGATE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("GEMDELEGATE_DATA_DIR", str(tmp_path / "data"))

    res_removed = runner.invoke(app, ["profile", "import-brave", "--list"])
    assert res_removed.exit_code != 0

    _, fresh_dir = add_profile("fresh", "paid")
    write_identity_marker(fresh_dir, "side@example.com", created_via="login")
    add_profile("legacy-brave", "paid", browser_binary="/usr/bin/brave-browser")

    res_list = runner.invoke(app, ["profile", "list", "--json"])
    assert res_list.exit_code == 0
    rows = {row["name"]: row for row in json.loads(res_list.stdout)}
    assert rows["fresh"]["imported"] is False
    assert rows["fresh"]["identity"] == "side@example.com"
    assert rows["legacy-brave"]["imported"] is True
    assert rows["legacy-brave"]["browser_binary"] == "/usr/bin/brave-browser"
