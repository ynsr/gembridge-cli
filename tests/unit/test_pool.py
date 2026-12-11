"""Unit tests for gemdelegate.pool: profile resolution and round-robin concurrency pool."""

import json

import pytest

from gemdelegate.config import Config, ProfileConfig
from gemdelegate.errors import GemdelegateError
from gemdelegate.pool import resolve_and_acquire_profile, resolve_profile_for_status


def _make_cfg(tmp_path) -> Config:
    return Config(
        default_profile="free-a",
        profiles={
            "free-a": ProfileConfig(type="free", max_concurrency=1, user_data_dir=str(tmp_path / "free-a")),
            "free-b": ProfileConfig(type="free", max_concurrency=1, user_data_dir=str(tmp_path / "free-b")),
            "paid-a": ProfileConfig(type="paid", max_concurrency=1, user_data_dir=str(tmp_path / "paid-a")),
        },
    )


def test_round_robin_rotates_and_skips_busy_profiles(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    cfg = _make_cfg(tmp_path)

    acq1 = resolve_and_acquire_profile(cfg, profile_type="free", wait_s=0.2)
    assert acq1.name == "free-a"

    acq2 = resolve_and_acquire_profile(cfg, profile_type="free", wait_s=0.2)
    assert acq2.name == "free-b"

    with pytest.raises(GemdelegateError) as exc_info:
        resolve_and_acquire_profile(cfg, profile_type="free", wait_s=0.05)
    assert exc_info.value.code == "PROFILE_BUSY"
    assert exc_info.value.exit_code == 3

    acq1.lease.release()
    acq2.lease.release()


def test_corrupt_rr_state_and_shrinking_pool_recover(monkeypatch, tmp_path):
    sdir = tmp_path / "state"
    sdir.mkdir(parents=True)
    (sdir / "rr_state.json").write_text("{bad json", encoding="utf-8")
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(sdir))
    cfg = _make_cfg(tmp_path)

    acq = resolve_and_acquire_profile(cfg, profile_type="paid", wait_s=0.1)
    assert acq.name == "paid-a"
    acq.lease.release()

    # Simulate a cursor stored for a larger pool that later shrank to 2 free profiles.
    (sdir / "rr_state.json").write_text(json.dumps({"free": 5}), encoding="utf-8")
    acq_free = resolve_and_acquire_profile(cfg, profile_type="free", wait_s=0.1)
    assert acq_free.name == "free-b"
    acq_free.lease.release()


def test_no_profile_available_for_missing_type(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    cfg = Config(
        default_profile="free-a",
        profiles={"free-a": ProfileConfig(type="free", user_data_dir=str(tmp_path / "free-a"))},
    )
    with pytest.raises(GemdelegateError) as exc_info:
        resolve_and_acquire_profile(cfg, profile_type="paid", wait_s=0.1)
    assert exc_info.value.code == "NO_PROFILE_AVAILABLE"
    assert exc_info.value.exit_code == 2


def test_mutually_exclusive_profile_flags_rejected(tmp_path):
    cfg = _make_cfg(tmp_path)
    with pytest.raises(GemdelegateError) as exc_info:
        resolve_and_acquire_profile(cfg, profile_name="free-a", profile_type="free")
    assert exc_info.value.code == "INVALID_INPUT"


def test_resolve_profile_for_status_and_disabled_profile(tmp_path):
    cfg = _make_cfg(tmp_path)
    cfg.profiles["free-a"].enabled = False

    name, prof, pdir = resolve_profile_for_status(cfg)
    assert name == "free-a"
    assert prof.type == "free"
    assert pdir == (tmp_path / "free-a").resolve()

    with pytest.raises(GemdelegateError) as exc_info:
        resolve_and_acquire_profile(cfg, profile_name="free-a", wait_s=0.1)
    assert exc_info.value.code == "CONFIG_ERROR"

    with pytest.raises(GemdelegateError) as missing_exc:
        resolve_profile_for_status(cfg, profile_name="nonexistent")
    assert missing_exc.value.code == "PROFILE_NOT_FOUND"
