import pytest

from gemdelegate.config import Config, ProfileConfig, resolve_profile_dir
from gemdelegate.errors import EXIT_NEEDS_HUMAN, GemdelegateError
from gemdelegate.pool import resolve_and_acquire_profile, resolve_profile_for_status
from gemdelegate.safety import write_halt_state


def test_resolve_and_acquire_explicit_and_default_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMDELEGATE_DATA_DIR", str(tmp_path / "data"))
    cfg = Config(
        default_profile="work",
        profiles={
            "work": ProfileConfig(type="paid"),
            "side2": ProfileConfig(type="paid"),
        },
    )
    acq1 = resolve_and_acquire_profile(cfg)
    assert acq1.name == "work"
    acq1.lease.release()

    acq2 = resolve_and_acquire_profile(cfg, profile_name="side2")
    assert acq2.name == "side2"
    acq2.lease.release()


def test_acquire_refuses_halted_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMDELEGATE_DATA_DIR", str(tmp_path / "data"))
    cfg = Config(
        default_profile="work",
        profiles={"work": ProfileConfig(type="paid")},
    )
    pdir = resolve_profile_dir("work", cfg.profiles["work"])
    write_halt_state(pdir, profile="work", code="RATE_LIMITED", reason="HTTP 429")
    with pytest.raises(GemdelegateError) as exc:
        resolve_and_acquire_profile(cfg, profile_name="work")
    assert exc.value.code == "PROFILE_HALTED"
    assert exc.value.exit_code == EXIT_NEEDS_HUMAN


def test_resolve_profile_for_status_and_disabled_profile(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMDELEGATE_DATA_DIR", str(tmp_path / "data"))
    cfg = Config(
        default_profile="disabled",
        profiles={"disabled": ProfileConfig(type="paid", enabled=False)},
    )
    name, prof, pdir = resolve_profile_for_status(cfg)
    assert name == "disabled"
    assert prof.enabled is False
    assert pdir.name == "disabled"

    with pytest.raises(GemdelegateError) as exc:
        resolve_and_acquire_profile(cfg)
    assert exc.value.code == "NO_PROFILE_AVAILABLE"
