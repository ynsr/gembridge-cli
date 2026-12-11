"""Unit tests for gemdelegate.locking: concurrency slot locks and browser metadata."""

import os

import pytest

from gemdelegate.errors import GemdelegateError
from gemdelegate.locking import (
    BrowserMetadata,
    acquire_all_slots,
    acquire_slot,
    active_slot_count,
    browser_lock,
    clear_browser_metadata,
    is_pid_alive,
    read_browser_metadata,
    try_acquire_slot,
    write_browser_metadata,
)


def test_up_to_three_concurrent_slots_and_fourth_busy(tmp_path):
    pdir = tmp_path / "prof"
    s0 = acquire_slot(pdir, 3, wait_s=0.1)
    s1 = acquire_slot(pdir, 3, wait_s=0.1)
    s2 = acquire_slot(pdir, 3, wait_s=0.1)
    assert active_slot_count(pdir, 3) == 3
    assert try_acquire_slot(pdir, 3) is None

    with pytest.raises(GemdelegateError) as exc_info:
        acquire_slot(pdir, 3, wait_s=0.05)
    assert exc_info.value.code == "PROFILE_BUSY"
    assert exc_info.value.exit_code == 3

    s1.release()
    assert active_slot_count(pdir, 3) == 2
    s_new = acquire_slot(pdir, 3, wait_s=0.1)
    assert s_new.slot_index == 1
    s0.release()
    s2.release()
    s_new.release()
    assert active_slot_count(pdir, 3) == 0


def test_acquire_all_slots_blocks_when_busy_and_succeeds_when_free(tmp_path):
    pdir = tmp_path / "prof"
    s0 = acquire_slot(pdir, 2, wait_s=0.1)
    with pytest.raises(GemdelegateError) as exc_info:
        with acquire_all_slots(pdir, 2, wait_s=0.05):
            pass
    assert exc_info.value.code == "PROFILE_BUSY"
    s0.release()

    with acquire_all_slots(pdir, 2, wait_s=0.2):
        assert active_slot_count(pdir, 2) == 2
    assert active_slot_count(pdir, 2) == 0


def test_stale_dead_pid_browser_metadata_is_cleaned(tmp_path):
    pdir = tmp_path / "prof"
    pdir.mkdir(mode=0o700)
    write_browser_metadata(
        pdir,
        BrowserMetadata(
            pid=99999999,
            ws_url="ws://127.0.0.1:9999/devtools/browser/1",
            proxy_url="socks5://localhost:20170",
            timezone="America/New_York",
        ),
    )
    meta = read_browser_metadata(pdir)
    assert meta is None
    assert not (pdir / ".browser.json").exists()
    clear_browser_metadata(pdir)


def test_live_browser_metadata_roundtrip_and_corrupt_cleanup(tmp_path):
    pdir = tmp_path / "prof"
    pdir.mkdir(mode=0o700)
    live_meta = BrowserMetadata(
        pid=os.getpid(),
        ws_url="ws://127.0.0.1:9222/devtools/browser/abc",
        proxy_url="socks5://localhost:20170",
        timezone="America/New_York",
    )
    write_browser_metadata(pdir, live_meta)
    assert (pdir / ".browser.json").stat().st_mode & 0o777 == 0o600
    assert read_browser_metadata(pdir) == live_meta

    (pdir / ".browser.json").write_text("{bad json", encoding="utf-8")
    assert read_browser_metadata(pdir) is None
    assert not (pdir / ".browser.json").exists()


def test_browser_lock_and_is_pid_alive(tmp_path):
    pdir = tmp_path / "prof"
    with browser_lock(pdir, wait_s=0.5):
        with pytest.raises(GemdelegateError) as exc_info:
            with browser_lock(pdir, wait_s=0.05):
                pass
        assert exc_info.value.code == "PROFILE_BUSY"

    assert is_pid_alive(os.getpid()) is True
    assert is_pid_alive(0) is False
    assert is_pid_alive(-1) is False

    with acquire_slot(pdir, 1, wait_s=0.1) as lease:
        assert lease.slot_index == 0
        assert active_slot_count(pdir, 1) == 1
    assert active_slot_count(pdir, 1) == 0
