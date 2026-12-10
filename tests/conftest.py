"""Shared fixtures: isolated config dir (ambient env purged), no network."""

import sys
from pathlib import Path

import pytest

SRC = Path(__file__).resolve().parents[1] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from gembridge import config as cfg


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    """Every test gets its own config/data/state dir; ambient env must not leak in."""
    monkeypatch.setenv("GEMBRIDGE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("GEMBRIDGE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("GEMBRIDGE_STATE_DIR", str(tmp_path / "state"))
    for var in ("GEMBRIDGE_URL", "GEMBRIDGE_TOKEN", "GEMBRIDGE_PROFILE", "GEMBRIDGE_OUTPUT", "GEMBRIDGE_LIMIT",
                "GEMBRIDGE_VERBOSE", "GEMBRIDGE_QUIET", "GEMBRIDGE_NO_INPUT", "NO_COLOR", "CI",
                "ALL_PROXY", "all_proxy", "HTTP_PROXY", "http_proxy",
                "HTTPS_PROXY", "https_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(var, raising=False)
    (tmp_path / "cfg").mkdir(parents=True, exist_ok=True)
    return tmp_path / "cfg"


@pytest.fixture
def make_profile():
    def _make(name: str = "test", profile_type: cfg.ProfileType = "free", **overrides):
        return cfg.add_profile(name=name, profile_type=profile_type, **overrides)

    return _make
