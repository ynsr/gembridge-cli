"""Unit tests for cli.py."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from gembridge.cli import app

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
    assert data["name"] == "gembridge"
    assert len(data["commands"]) >= 5


def test_schema_command():
    res = runner.invoke(app, ["schema"])
    assert res.exit_code == 0
    data = json.loads(res.stdout)
    assert "field_discovery" in data
    assert "profiles" in data["field_discovery"]
    assert "config_schema" in data


def test_profile_crud_and_csv_header(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMBRIDGE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("GEMBRIDGE_DATA_DIR", str(tmp_path / "data"))

    # Empty profile list in CSV still emits header row
    res_csv = runner.invoke(app, ["profile", "list", "-o", "csv"])
    assert res_csv.exit_code == 0
    assert res_csv.stdout.splitlines()[0] == "name,type,default_model,max_concurrency,enabled,user_data_dir"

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
    assert "_GEMBRIDGE_COMPLETE" in res.stdout
