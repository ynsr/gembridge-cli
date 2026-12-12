"""Subprocess surface tests for gemdelegate CLI."""

from __future__ import annotations

import json
import os
import subprocess
import sys


def test_subprocess_help_compact_and_bad_command(tmp_path):
    env = dict(os.environ, GEMDELEGATE_CONFIG_DIR=str(tmp_path), NO_COLOR="1", TERM="dumb")
    p = subprocess.run([sys.executable, "-m", "gemdelegate", "-hc"], capture_output=True, text=True, env=env)
    assert p.returncode == 0
    assert "Tip: pass --help" in p.stdout

    p_bad = subprocess.run(
        [sys.executable, "-m", "gemdelegate", "__no_such_cmd__"], capture_output=True, text=True, env=env
    )
    assert p_bad.returncode == 2
    err = json.loads(p_bad.stderr)
    assert err["error"]["code"] == "INVALID_INPUT"


def test_subprocess_profile_remove_no_name_fails_fast(tmp_path):
    env = dict(os.environ, GEMDELEGATE_CONFIG_DIR=str(tmp_path), NO_COLOR="1", TERM="dumb")
    p = subprocess.run(
        [sys.executable, "-m", "gemdelegate", "profile", "remove"],
        input="",
        capture_output=True,
        text=True,
        env=env,
    )
    assert p.returncode == 2
    assert p.stdout == ""
    err = json.loads(p.stderr)
    assert err["error"]["code"] == "INVALID_INPUT"


def test_subprocess_version(tmp_path):
    env = dict(os.environ, GEMDELEGATE_CONFIG_DIR=str(tmp_path), NO_COLOR="1", TERM="dumb")
    p = subprocess.run([sys.executable, "-m", "gemdelegate", "--version"], capture_output=True, text=True, env=env)
    assert p.returncode == 0
    assert p.stdout.startswith("gemdelegate ")


def test_subprocess_doctor_unhealthy_exits_one(tmp_path):
    env = dict(os.environ, GEMDELEGATE_CONFIG_DIR=str(tmp_path), NO_COLOR="1", TERM="dumb")
    p = subprocess.run(
        [sys.executable, "-m", "gemdelegate", "doctor", "--json"],
        capture_output=True,
        text=True,
        env=env,
    )
    assert p.returncode == 1
    data = json.loads(p.stdout)
    assert data["status"] == "missing"
