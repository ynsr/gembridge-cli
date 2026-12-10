from __future__ import annotations

import json
import sqlite3
import stat
from pathlib import Path

import pytest
from typer.testing import CliRunner

from gembridge.brave_import import (
    clone_brave_profile,
    list_brave_profiles,
    resolve_brave_profile,
)
from gembridge.cli import app
from gembridge.config import load_config
from gembridge.errors import GembridgeError

runner = CliRunner()


def _make_fake_brave_dir(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    local_state = {
        "os_crypt": {"portal": "ok"},
        "profile": {
            "last_used": "Profile 2",
            "info_cache": {
                "Default": {"name": "MainUser"},
                "Profile 2": {"name": "work.account"},
                "StaleProfile": {"name": "Deleted"},
            },
        },
    }
    (root / "Local State").write_text(json.dumps(local_state), encoding="utf-8")

    for dirname in ("Default", "Profile 2"):
        pdir = root / dirname
        pdir.mkdir()
        (pdir / "Preferences").write_text(json.dumps({"browser": {"theme": dirname}}), encoding="utf-8")
        # Create a real WAL-mode SQLite Cookies DB
        db_path = pdir / "Cookies"
        conn = sqlite3.connect(str(db_path))
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("CREATE TABLE cookies (host TEXT, name TEXT)")
        conn.execute("INSERT INTO cookies VALUES ('gemini.google.com', ?)", (f"sess_{dirname}",))
        conn.commit()
        conn.close()
        ls_dir = pdir / "Local Storage"
        ls_dir.mkdir()
        (ls_dir / "leveldb.txt").write_text(f"ls-{dirname}", encoding="utf-8")

    return root


def test_list_and_resolve_brave_profiles(tmp_path):
    brave_root = _make_fake_brave_dir(tmp_path / "Brave-Browser")
    profiles = list_brave_profiles(brave_root)
    assert [p.dir_name for p in profiles] == ["Default", "Profile 2"]
    assert profiles[1].display_name == "work.account"

    assert resolve_brave_profile("Profile 2", brave_root).dir_name == "Profile 2"
    assert resolve_brave_profile("profile 2", brave_root).dir_name == "Profile 2"
    assert resolve_brave_profile("work.account", brave_root).dir_name == "Profile 2"
    assert resolve_brave_profile("WORK.ACCOUNT", brave_root).dir_name == "Profile 2"

    with pytest.raises(GembridgeError) as exc_info:
        resolve_brave_profile("nonexistent", brave_root)
    assert exc_info.value.code == "PROFILE_NOT_FOUND"


def test_clone_brave_profile_snapshots_sqlite_and_patches_webrtc(tmp_path):
    brave_root = _make_fake_brave_dir(tmp_path / "Brave-Browser")
    info = resolve_brave_profile("Profile 2", brave_root)
    dest = tmp_path / "dest-profile"
    dest.mkdir()
    (dest / "SingletonLock").write_text("stale", encoding="utf-8")

    clone_brave_profile(info, dest, brave_dir=brave_root)

    assert stat.S_IMODE(dest.stat().st_mode) == 0o700
    assert not (dest / "SingletonLock").exists()

    ls_data = json.loads((dest / "Local State").read_text(encoding="utf-8"))
    assert ls_data["os_crypt"] == {"portal": "ok"}
    assert ls_data["profile"]["last_used"] == "Default"

    prefs = json.loads((dest / "Default" / "Preferences").read_text(encoding="utf-8"))
    assert prefs["browser"]["theme"] == "Profile 2"
    assert prefs["webrtc"]["ip_handling_policy"] == "disable_non_proxied_udp"
    assert prefs["webrtc"]["nonproxied_udp_enabled"] is False

    conn = sqlite3.connect(str(dest / "Default" / "Cookies"))
    rows = conn.execute("SELECT host, name FROM cookies").fetchall()
    conn.close()
    assert rows == [("gemini.google.com", "sess_Profile 2")]
    assert (dest / "Default" / "Local Storage" / "leveldb.txt").read_text(encoding="utf-8") == "ls-Profile 2"


def test_cli_profile_import_brave_list_import_and_overwrite(tmp_path, monkeypatch):
    brave_root = _make_fake_brave_dir(tmp_path / "Brave-Browser")
    monkeypatch.setenv("GEMBRIDGE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("GEMBRIDGE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GEMBRIDGE_STATE_DIR", str(tmp_path / "state"))

    res_list = runner.invoke(app, ["profile", "import-brave", "--list", "--brave-dir", str(brave_root), "--json"])
    assert res_list.exit_code == 0, res_list.output
    items = json.loads(res_list.output)
    assert [i["dir_name"] for i in items] == ["Default", "Profile 2"]

    res_imp = runner.invoke(
        app,
        [
            "profile",
            "import-brave",
            "work",
            "--from",
            "work.account",
            "--type",
            "paid",
            "--brave-dir",
            str(brave_root),
            "--browser-binary",
            "/usr/bin/brave-browser",
            "--default",
            "--json",
        ],
    )
    assert res_imp.exit_code == 0, res_imp.output
    payload = json.loads(res_imp.output)
    assert payload["name"] == "work"
    assert payload["source_dir"] == "Profile 2"
    assert payload["password_store"] == "auto"
    assert payload["browser_binary"] == "/usr/bin/brave-browser"

    cfg = load_config()
    assert cfg.default_profile == "work"
    assert cfg.profiles["work"].password_store == "auto"
    assert cfg.profiles["work"].browser_binary == "/usr/bin/brave-browser"

    # Duplicate without --overwrite fails
    res_dup = runner.invoke(
        app,
        [
            "profile",
            "import-brave",
            "work",
            "--from",
            "Default",
            "--brave-dir",
            str(brave_root),
            "--browser-binary",
            "/usr/bin/brave-browser",
        ],
    )
    assert res_dup.exit_code != 0

    # Refresh with --overwrite succeeds
    res_ov = runner.invoke(
        app,
        [
            "profile",
            "import-brave",
            "work",
            "--from",
            "Default",
            "--brave-dir",
            str(brave_root),
            "--browser-binary",
            "/usr/bin/brave-browser",
            "--overwrite",
            "--json",
        ],
    )
    assert res_ov.exit_code == 0, res_ov.output
    assert json.loads(res_ov.output)["source_dir"] == "Default"
