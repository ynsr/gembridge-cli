"""brave_import.py: discover and safely clone Brave browser profiles into gembridge."""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import sqlite3
from pathlib import Path
from typing import Any, NamedTuple

from .browser_cdp import patch_webrtc_preferences
from .errors import GembridgeError

DEFAULT_BRAVE_DIR = Path.home() / ".config" / "BraveSoftware" / "Brave-Browser"
_BRAVE_BIN_CANDIDATES = ("brave-browser", "brave-browser-stable", "brave")
_BRAVE_FALLBACK_PATH = Path("/opt/brave.com/brave/brave")

_SQLITE_FILES = ("Cookies", "Network/Cookies", "Web Data")
_PLAIN_FILES = ("Preferences", "Secure Preferences")
_COPY_DIRS = ("Local Storage", "IndexedDB", "Session Storage")
_STALE_LOCK_FILES = ("SingletonLock", "SingletonCookie", "SingletonSocket", "DevToolsActivePort")


class BraveProfileInfo(NamedTuple):
    dir_name: str
    display_name: str
    path: Path


def find_brave_binary() -> str:
    """Locate the installed Brave browser binary."""
    for name in _BRAVE_BIN_CANDIDATES:
        found = shutil.which(name)
        if found:
            return found
    if _BRAVE_FALLBACK_PATH.is_file() and os.access(_BRAVE_FALLBACK_PATH, os.X_OK):
        return str(_BRAVE_FALLBACK_PATH)
    return ""


def _resolve_brave_dir(brave_dir: Path | None) -> Path:
    return (brave_dir or DEFAULT_BRAVE_DIR).expanduser().resolve()


def _read_info_cache(root: Path) -> dict[str, str]:
    local_state = root / "Local State"
    if not local_state.is_file():
        return {}
    try:
        data = json.loads(local_state.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    profile = data.get("profile")
    if not isinstance(profile, dict):
        return {}
    info_cache = profile.get("info_cache")
    if not isinstance(info_cache, dict):
        return {}
    mapping: dict[str, str] = {}
    for dir_name, meta in info_cache.items():
        if isinstance(dir_name, str) and isinstance(meta, dict):
            display = str(meta.get("name") or meta.get("shortcut_name") or dir_name)
            mapping[dir_name] = display
    return mapping


def list_brave_profiles(brave_dir: Path | None = None) -> list[BraveProfileInfo]:
    """List existing Brave profiles under brave_dir (Default first, then alphabetical)."""
    root = _resolve_brave_dir(brave_dir)
    if not root.is_dir():
        return []

    info_cache = _read_info_cache(root)
    seen: dict[str, BraveProfileInfo] = {}

    for dir_name, display_name in info_cache.items():
        candidate = root / dir_name
        if candidate.is_dir():
            seen[dir_name] = BraveProfileInfo(dir_name=dir_name, display_name=display_name, path=candidate)

    for entry in root.iterdir():
        if not entry.is_dir() or entry.name in seen:
            continue
        if entry.name == "Default" or entry.name.startswith("Profile"):
            if (entry / "Preferences").is_file() or (entry / "Cookies").is_file():
                seen[entry.name] = BraveProfileInfo(dir_name=entry.name, display_name=entry.name, path=entry)

    return sorted(seen.values(), key=lambda p: (0 if p.dir_name == "Default" else 1, p.dir_name.lower()))


def resolve_brave_profile(source: str, brave_dir: Path | None = None) -> BraveProfileInfo:
    """Resolve a Brave profile by directory name or display name."""
    profiles = list_brave_profiles(brave_dir)
    query = source.strip()
    if not query:
        raise GembridgeError(
            "INVALID_INPUT",
            "Brave profile source cannot be empty",
            "run `gembridge profile import-brave --list` to see available profiles",
        )

    for p in profiles:
        if p.dir_name == query:
            return p
    low = query.lower()
    for p in profiles:
        if p.dir_name.lower() == low:
            return p

    exact_display = [p for p in profiles if p.display_name == query]
    if len(exact_display) == 1:
        return exact_display[0]
    if len(exact_display) > 1:
        dirs = ", ".join(p.dir_name for p in exact_display)
        raise GembridgeError(
            "INVALID_INPUT",
            f"ambiguous Brave profile name {source!r}; matches: {dirs}",
            "pass the exact directory name (e.g. --from 'Profile 2')",
        )

    ci_display = [p for p in profiles if p.display_name.lower() == low]
    if len(ci_display) == 1:
        return ci_display[0]
    if len(ci_display) > 1:
        dirs = ", ".join(p.dir_name for p in ci_display)
        raise GembridgeError(
            "INVALID_INPUT",
            f"ambiguous Brave profile name {source!r}; matches: {dirs}",
            "pass the exact directory name (e.g. --from 'Profile 2')",
        )

    raise GembridgeError(
        "PROFILE_NOT_FOUND",
        f"Brave profile {source!r} not found",
        "run `gembridge profile import-brave --list` to see available profiles",
    )


def _sqlite_backup(src: Path, dst: Path) -> None:
    """Safely snapshot a SQLite DB (including live WAL-mode databases) into dst."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    try:
        src_conn = sqlite3.connect(f"file:{src}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.Error:
        src_conn = sqlite3.connect(str(src), timeout=5.0)
    try:
        dst_conn = sqlite3.connect(str(dst))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()


def _copy_local_state(root: Path, dest_dir: Path) -> None:
    src = root / "Local State"
    if not src.is_file():
        return
    dst = dest_dir / "Local State"
    try:
        data: Any = json.loads(src.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            profile = data.get("profile")
            if isinstance(profile, dict):
                profile["last_used"] = "Default"
            dst.write_text(json.dumps(data), encoding="utf-8")
            return
    except (OSError, ValueError):
        pass
    shutil.copy2(src, dst)


def clone_brave_profile(
    source_info: BraveProfileInfo,
    dest_dir: Path,
    *,
    brave_dir: Path | None = None,
) -> None:
    """Clone a Brave profile into an isolated gembridge user_data_dir."""
    root = _resolve_brave_dir(brave_dir) if brave_dir is not None else source_info.path.parent.resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(dest_dir, 0o700)
    dest_default = dest_dir / "Default"
    dest_default.mkdir(parents=True, exist_ok=True)

    _copy_local_state(root, dest_dir)

    for rel in _SQLITE_FILES:
        src_db = source_info.path / rel
        if src_db.is_file():
            _sqlite_backup(src_db, dest_default / rel)

    for rel in _PLAIN_FILES:
        src_file = source_info.path / rel
        if src_file.is_file():
            dst_file = dest_default / rel
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)

    for rel in _COPY_DIRS:
        src_sub = source_info.path / rel
        if src_sub.is_dir():
            shutil.copytree(src_sub, dest_default / rel, dirs_exist_ok=True)

    for lock_name in _STALE_LOCK_FILES:
        with contextlib.suppress(OSError):
            (dest_dir / lock_name).unlink()

    patch_webrtc_preferences(dest_dir)
    os.chmod(dest_dir, 0o700)
