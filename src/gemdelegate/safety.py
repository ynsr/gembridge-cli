"""safety.py: Per-profile identity markers, persistent halt state, and rotation audit log."""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path

from .errors import GemdelegateError

IDENTITY_FILENAME = ".identity.json"
HALT_FILENAME = ".halted.json"
ROTATION_AUDIT_FILENAME = "rotation_audit.jsonl"

HALT_ERROR_CODES: frozenset[str] = frozenset(
    {
        "LOGIN_REQUIRED",
        "VERIFICATION_REQUIRED",
        "ACCOUNT_MISMATCH",
        "TOS_REQUIRED",
        "UNRECOGNIZED_CARD",
        "UNKNOWN_DIALOG",
        "RATE_LIMITED",
    }
)


@dataclass(frozen=True)
class IdentityMarker:
    expected_email: str
    created_via: str
    recorded_at: str


@dataclass(frozen=True)
class HaltState:
    profile: str
    code: str
    reason: str
    halted_at: str


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def hash_email(email: str) -> str:
    """Return lowercase SHA-256 hex digest of a normalized email address."""
    return hashlib.sha256(email.strip().lower().encode("utf-8")).hexdigest()


def identity_marker_path(profile_dir: Path) -> Path:
    return profile_dir / IDENTITY_FILENAME


def read_identity_marker(profile_dir: Path) -> IdentityMarker | None:
    path = identity_marker_path(profile_dir)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return IdentityMarker(
            expected_email=str(data["expected_email"]).strip().lower(),
            created_via=str(data.get("created_via", "unknown")),
            recorded_at=str(data.get("recorded_at", "")),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


def write_identity_marker(
    profile_dir: Path,
    expected_email: str,
    *,
    created_via: str = "login",
) -> IdentityMarker:
    normalized = expected_email.strip().lower()
    if "@" not in normalized or " " in normalized:
        raise GemdelegateError(
            "INVALID_INPUT",
            f"invalid expected email: {expected_email!r}",
            "provide a valid email address for the dedicated side account",
        )
    profile_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(profile_dir, 0o700)
    marker = IdentityMarker(
        expected_email=normalized,
        created_via=created_via,
        recorded_at=_utc_now_iso(),
    )
    path = identity_marker_path(profile_dir)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(asdict(marker), indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    return marker


def verify_account_identity(
    observed_emails: list[str],
    marker: IdentityMarker | None,
    forbidden_hashes: list[str] | None = None,
) -> str:
    """Fail-closed identity check against the profile marker and forbidden hash list."""
    if marker is None or not marker.expected_email:
        raise GemdelegateError(
            "ACCOUNT_MISMATCH",
            "profile has no identity marker; refusing to run without a verified account",
            "run `gmd login --profile <name> --expected-email <email>` first",
        )
    unique_observed = sorted({e.strip().lower() for e in observed_emails if e and "@" in e})
    if not unique_observed:
        raise GemdelegateError(
            "ACCOUNT_MISMATCH",
            "could not detect signed-in Google account on the Gemini page",
            "verify login in a headed browser with `gmd login --profile <name>`",
        )
    if len(unique_observed) > 1:
        raise GemdelegateError(
            "ACCOUNT_MISMATCH",
            f"multiple Google accounts detected ({len(unique_observed)}); only one dedicated side account is allowed",
            "sign out of extra accounts and keep one dedicated side account per profile",
        )
    observed = unique_observed[0]
    forbidden = {h.strip().lower() for h in (forbidden_hashes or []) if h.strip()}
    if hash_email(observed) in forbidden:
        raise GemdelegateError(
            "ACCOUNT_MISMATCH",
            "signed-in Google account matches a forbidden account hash",
            "immediately sign out; never use a forbidden/main account with gemdelegate",
        )
    if observed != marker.expected_email.strip().lower():
        raise GemdelegateError(
            "ACCOUNT_MISMATCH",
            "signed-in Google account does not match the profile identity marker",
            "sign in with the expected side account or re-verify with `gmd login --profile <name>`",
        )
    return observed


def halt_state_path(profile_dir: Path) -> Path:
    return profile_dir / HALT_FILENAME


def read_halt_state(profile_dir: Path) -> HaltState | None:
    path = halt_state_path(profile_dir)
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return HaltState(
            profile=str(data.get("profile", "")),
            code=str(data["code"]),
            reason=str(data.get("reason", "")),
            halted_at=str(data.get("halted_at", "")),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return HaltState(profile="", code="PROFILE_HALTED", reason="corrupted halt marker", halted_at="")


def write_halt_state(profile_dir: Path, *, profile: str, code: str, reason: str) -> HaltState:
    profile_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(profile_dir, 0o700)
    state = HaltState(
        profile=profile,
        code=code,
        reason=reason,
        halted_at=_utc_now_iso(),
    )
    path = halt_state_path(profile_dir)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(asdict(state), indent=2) + "\n", encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    return state


def clear_halt_state(profile_dir: Path) -> bool:
    path = halt_state_path(profile_dir)
    if not path.exists():
        return False
    path.unlink(missing_ok=True)
    return True


def halt_profile(
    profile_dir: Path,
    *,
    profile: str,
    code: str,
    reason: str,
    close_browser: bool = True,
) -> HaltState:
    """Persist .halted.json and close any running browser for this profile."""
    state = write_halt_state(profile_dir, profile=profile, code=code, reason=reason)
    if close_browser:
        from .browser_cdp import close_profile_browser

        try:
            close_profile_browser(profile_dir)
        except Exception:
            pass
    return state


def assert_profile_not_halted(profile_dir: Path, profile: str) -> None:
    state = read_halt_state(profile_dir)
    if state is not None:
        raise GemdelegateError(
            "PROFILE_HALTED",
            f"profile {profile!r} is halted ({state.code}: {state.reason})",
            f"resolve the issue manually, then run `gmd profile resume {profile}`",
        )


def rotation_audit_path(state_dir_path: Path) -> Path:
    return state_dir_path / ROTATION_AUDIT_FILENAME


def record_rotation_event(
    state_dir_path: Path,
    *,
    from_profile: str,
    to_profile: str,
    action: str = "use",
    warning: str = "",
) -> None:
    """Append a manual profile-switch entry to the local JSONL audit log."""
    state_dir_path.mkdir(parents=True, exist_ok=True)
    entry = {
        "timestamp": _utc_now_iso(),
        "action": action,
        "from_profile": from_profile,
        "to_profile": to_profile,
        "warning": warning,
    }
    path = rotation_audit_path(state_dir_path)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(entry, sort_keys=True) + "\n")


def find_recent_halt_warning(
    profile_dirs: dict[str, Path],
    *,
    target_profile: str,
    window_s: int,
    now: datetime | None = None,
) -> str | None:
    """Warn if another profile was halted within window_s seconds."""
    if window_s <= 0:
        return None
    current = now or datetime.now(UTC)
    for name, pdir in profile_dirs.items():
        if name == target_profile:
            continue
        state = read_halt_state(pdir)
        if state is None or not state.halted_at:
            continue
        try:
            halted_dt = datetime.fromisoformat(state.halted_at)
        except ValueError:
            continue
        if halted_dt.tzinfo is None:
            halted_dt = halted_dt.replace(tzinfo=UTC)
        try:
            age_s = (current - halted_dt).total_seconds()
        except TypeError:
            continue
        if 0 <= age_s <= window_s:
            return (
                f"profile {name!r} hit {state.code} {int(age_s)}s ago "
                f"(within {window_s}s window); do not switch profiles to bypass rate limits or challenges"
            )
    return None
