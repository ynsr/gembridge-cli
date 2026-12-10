# gembridge-cli Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `gembridge`, a human-first, agent-capable CLI tool in `ynsr/gembridge-cli` that sends prefixed prompts to `gemini.google.com` via Playwright Chromium with multi-profile `free`/`paid` round-robin pools, up to 3 concurrent requests per profile, mandatory proxy routing, disabled WebRTC, and periodic IP-timezone verification.

**Architecture:** Python project scaffolded via `building-cli-tools` (`typer`, `rich`, `pydantic`, `httpx[socks]`, `filelock`, `playwright`). Core logic is split into single-responsibility modules behind a `GeminiBackend` ABC so all non-live tests run offline against `FakeBackend`, local mock TCP/SOCKS5 sockets, and mock `httpx` transports. Multi-tab concurrency (up to 3 requests per profile) uses cross-process `FileLock` slot files plus a per-profile ephemeral `127.0.0.1` CDP Chromium instance that shuts down cleanly when 0 slots remain.

**Tech Stack:** Python >=3.12, `typer==0.27.2`, `rich>=13.9`, `pydantic>=2.12,<3`, `platformdirs>=4`, `httpx[socks]>=0.28`, `filelock>=3.16`, `tomli-w>=1.0`, `playwright>=1.49`, `ruff`, `mypy`, `pytest`, `pytest-cov`.

**Spec:** [docs/superpowers/specs/2026-12-10-gembridge-cli-design.md](../specs/2026-12-10-gembridge-cli-design.md)

## Global Constraints

- Repo `ynsr/gembridge-cli` (public), CLI binary `gembridge`, Python `>=3.12`, source files `<=~500` lines each.
- Primary audience: **Humans first** (colorful Rich `-hc`/`--help-compact`, Rich Markdown/plain-text responses by default; `--json` / `-o json|jsonl` for machine JSON/JSONL; plain-text zero-ANSI `-h`/`--help` and `--help-json`).
- Prompt prefix: `@Gembridge  Repo path is: <abs-repo-path>\n<user-prompt>` (`--repo-path` defaults to resolved `cwd`; `--no-prefix` disables).
- Mandatory proxy pre-flight before ANY Chromium launch: default `socks5://localhost:20170`, `connect_timeout_s = 3`, TCP + 3-byte SOCKS5 handshake; exit `3` (`PROXY_UNREACHABLE`) on failure.
- WebRTC disabled on every Chromium session: `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`, `--enforce-webrtc-ip-permission-check`, non-destructive `Default/Preferences` merge, and `page.add_init_script` disabling `RTCPeerConnection`/`webkitRTCPeerConnection`.
- Periodic IP-location timezone check: default `America/New_York`, `timezone_mode = "strict"` (configurable `"strict" | "auto"`), `tz_check_interval_s = 900`, cached in `~/.local/state/gembridge/tz_cache.json`; exit `3` (`TIMEZONE_MISMATCH` / `TIMEZONE_CHECK_FAILED`) on mismatch/failure; enforced via `TZ` env + CDP `Emulation.setTimezoneOverride`.
- Multi-profile (`free` / `paid`), optional per-profile `default_model` (if `None` and no `--model`/`GEMBRIDGE_MODEL`, skip model picker entirely), mutually exclusive `--profile NAME` vs `--profile-type free|paid` (alias `--tier`), atomic round-robin cursor in `~/.local/state/gembridge/rr_state.json`, up to `max_concurrency` (`1..3`, default `3`) concurrent requests per profile.
- Safety boundary: zero CAPTCHA solving, zero anti-bot evasion, zero challenge bypass; verification gates fail fast with `VERIFICATION_REQUIRED` (exit `3`) for manual resolution via `gembridge login`.
- Exit codes: `0` success, `1` runtime/UI, `2` usage/config, `3` proxy/timezone/auth/concurrency/network, `4` partial stream.
- Verification gates: `ruff check .`, `mypy src/`, `pytest --cov=gembridge --cov-fail-under=75`, `./scripts/verify-cli .venv/bin/gembridge "profile list" "profile remove demo"`, `gitleaks` before push.

## Review Focus

1. Corrupt or unreadable `config.toml` / invalid path-traversal profile name (`../evil`) → clean `CONFIG_ERROR` (exit `2`) naming the file, never a raw traceback (pinned in Task 2).
2. Whitespace-only prompt or piped empty stdin under `--no-input` → `INVALID_INPUT` (exit `2`) without blocking (pinned in Task 3).
3. Corrupt `tz_cache.json` or SOCKS5 server returning auth-rejected (`\x05\xff`) → recovers from corrupt cache by re-querying GeoIP; fails fast with `PROXY_UNREACHABLE` (exit `3`) on `\x05\xff` (pinned in Task 4).
4. Corrupt `rr_state.json`, shrinking profile pool (cursor >= pool length), or stale `.browser.json` pointing to a dead PID → wraps cursor cleanly to 0 and cleans up stale browser state (pinned in Task 5).
5. Mid-stream failure after >=1 `delta` emitted vs before any `delta` emitted → exits `4` (partial) when >=1 delta was emitted, exits original code (`1`/`3`) when 0 deltas were emitted (pinned in Task 7).

---

## File Structure

| File | Responsibility |
|---|---|
| `pyproject.toml` | Package metadata, dependencies, `gembridge` script entry, ruff/mypy/pytest config |
| `Makefile` | `check` target running `uv sync`, `ruff`, `mypy`, `pytest`, and `scripts/verify-cli` |
| `install.sh` / `uninstall.sh` | Idempotent `uv tool install --editable .`, shell completions drop, `cli-hub` registration |
| `README.md` / `AGENTS.md` | Usage docs, human-first audience declaration, CLI help contract, module map |
| `src/gembridge/__init__.py` | Package version (`__version__`) |
| `src/gembridge/__main__.py` | `python -m gembridge` entry |
| `src/gembridge/errors.py` | `GembridgeError` hierarchy and exit-code mapping (`0..4`) |
| `src/gembridge/config.py` | Pydantic v2 config models, XDG path helpers, TOML load/save, profile CRUD |
| `src/gembridge/prompt.py` | Prompt input resolution (arg/file/stdin), `--no-input` guard, `@Gembridge` prefixing |
| `src/gembridge/proxy.py` | Proxy URL parsing/validation and TCP + SOCKS5 3-byte liveness probe |
| `src/gembridge/timezone.py` | Periodic TTL-cached GeoIP lookup via `httpx`+`socksio`, `strict`/`auto` enforcement |
| `src/gembridge/locking.py` | `0o700` dir enforcement, per-profile `.slot-N.lock`, `.browser.lock`, `.browser.json` |
| `src/gembridge/pool.py` | Profile resolution, `free`/`paid` atomic round-robin cursor, non-blocking probe + wait |
| `src/gembridge/selectors.py` | Ordered fallback selectors for `gemini.google.com` UI and verification detection |
| `src/gembridge/backend.py` | `GeminiBackend` ABC, `PlaywrightBackend` (CDP + WebRTC/TZ hardening), `FakeBackend` |
| `src/gembridge/login.py` | Exclusive-slot headed login flow + headless auth verification probe |
| `src/gembridge/runner.py` | End-to-end `ask` and `status` orchestration, streaming & partial-exit `4` handling |
| `src/gembridge/output.py` | Human Rich Markdown/stream/tables vs `--json`/`jsonl`/`csv`/`tsv` + `stderr` errors |
| `src/gembridge/cli_help.py` | Plain-text `-h`/`--help`, colorful Rich `-hc`/`--help-compact`, `--help-json` engine |
| `src/gembridge/doctor.py` | Environment health checks (`proxy`, `timezone`, `playwright`, `config`, `auth`) |
| `src/gembridge/cli.py` | Thin Typer CLI, subcommands, completion init workaround, `schema` introspection |
| `tests/conftest.py` | Shared isolated XDG temp dir fixtures |
| `tests/unit/test_*.py` | Unit & integration tests for every module + subprocess surface tests |

---

### Task 1: Project Scaffold, Dependencies & `errors.py`

**Files:**
- Create: `pyproject.toml`, `src/gembridge/__init__.py`, `src/gembridge/__main__.py`, `src/gembridge/errors.py`, `scripts/verify-cli`, `tests/conftest.py`, `tests/unit/test_errors.py`

**Interfaces:**
- Produces (`src/gembridge/errors.py`):
  - `EXIT_OK = 0`, `EXIT_ERROR = 1`, `EXIT_USAGE = 2`, `EXIT_NETWORK = 3`, `EXIT_PARTIAL = 4`
  - `ERROR_EXIT_CODES: dict[str, int]`
  - `class GembridgeError(Exception)` with `.code: str`, `.message: str`, `.hint: str`, `.exit_code: int`, `.to_dict() -> dict[str, dict[str, str]]`
  - `exit_code_for(code: str) -> int`

- [ ] **Step 1: Scaffold base project into `/tmp/gembridge-scaffold` and copy into repo without overwriting `.git` or `docs/`**

```bash
rm -rf /tmp/gembridge-scaffold
bash ~/.gemini/skills/building-cli-tools/scripts/scaffold.sh \
  --tier python-project --audience human --name gembridge --profiles \
  --dest /tmp/gembridge-scaffold
rsync -a --exclude='.git' --exclude='docs' /tmp/gembridge-scaffold/ /home/bs/projects/personal/gembridge-cli/
rm -rf /tmp/gembridge-scaffold
```

- [ ] **Step 2: Update `pyproject.toml` with all required dependencies and test settings**

```toml
[project]
name = "gembridge"
dynamic = ["version"]
description = "Human-first, agent-capable CLI for gemini.google.com via persistent Chromium."
readme = "README.md"
license = "MIT"
requires-python = ">=3.12"
dependencies = [
    "filelock>=3.16",
    "httpx[socks]>=0.28",
    "platformdirs>=4",
    "playwright>=1.49",
    "prompt-toolkit>=3.0.53,<4",
    "pydantic>=2.12,<3",
    "questionary==2.1.1",
    "rich>=13.9",
    "tenacity>=9",
    "tomli-w>=1.0",
    "typer==0.27.2",
]

[project.scripts]
gembridge = "gembridge.cli:main"

[dependency-groups]
dev = ["mypy>=1.18", "pytest>=8.4", "pytest-cov>=6.0", "ruff>=0.14"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.version]
path = "src/gembridge/__init__.py"

[tool.hatch.build.targets.wheel]
packages = ["src/gembridge"]

[tool.ruff]
line-length = 120
target-version = "py312"

[tool.ruff.lint.per-file-ignores]
"src/gembridge/cli.py" = ["E402"]
"tests/conftest.py" = ["E402"]

[tool.ruff.lint]
select = ["E", "F", "I", "UP", "B", "W"]

[tool.ruff.lint.flake8-bugbear]
extend-immutable-calls = ["typer.Option", "typer.Argument"]

[tool.pytest.ini_options]
testpaths = ["tests"]
addopts = "-q"
markers = ["live: requires a real running proxy and logged-in Gemini profile"]
```

- [ ] **Step 3: Write the failing test in `tests/unit/test_errors.py`**

```python
from gembridge.errors import (
    EXIT_ERROR,
    EXIT_NETWORK,
    EXIT_PARTIAL,
    EXIT_USAGE,
    GembridgeError,
    exit_code_for,
)


def test_exit_code_mapping():
    assert exit_code_for("MODEL_NOT_FOUND") == EXIT_ERROR
    assert exit_code_for("UI_SELECTOR_FAILED") == EXIT_ERROR
    assert exit_code_for("RESPONSE_TIMEOUT") == EXIT_ERROR
    assert exit_code_for("BROWSER_LAUNCH_FAILED") == EXIT_ERROR
    assert exit_code_for("INVALID_INPUT") == EXIT_USAGE
    assert exit_code_for("CONFIG_ERROR") == EXIT_USAGE
    assert exit_code_for("PROFILE_NOT_FOUND") == EXIT_USAGE
    assert exit_code_for("NO_PROFILE_AVAILABLE") == EXIT_USAGE
    assert exit_code_for("PROXY_UNREACHABLE") == EXIT_NETWORK
    assert exit_code_for("TIMEZONE_MISMATCH") == EXIT_NETWORK
    assert exit_code_for("TIMEZONE_CHECK_FAILED") == EXIT_NETWORK
    assert exit_code_for("LOGIN_REQUIRED") == EXIT_NETWORK
    assert exit_code_for("VERIFICATION_REQUIRED") == EXIT_NETWORK
    assert exit_code_for("PROFILE_BUSY") == EXIT_NETWORK
    assert exit_code_for("NETWORK_ERROR") == EXIT_NETWORK
    assert exit_code_for("PARTIAL_RESPONSE") == EXIT_PARTIAL
    assert exit_code_for("UNKNOWN_CODE") == EXIT_ERROR


def test_gembridge_error_envelope():
    err = GembridgeError(
        "PROXY_UNREACHABLE",
        "SOCKS5 proxy 127.0.0.1:20170 refused connection",
        "Start your SOCKS5 proxy on localhost:20170 or pass --proxy",
    )
    assert err.exit_code == 3
    assert str(err) == "SOCKS5 proxy 127.0.0.1:20170 refused connection"
    assert err.to_dict() == {
        "error": {
            "code": "PROXY_UNREACHABLE",
            "message": "SOCKS5 proxy 127.0.0.1:20170 refused connection",
            "hint": "Start your SOCKS5 proxy on localhost:20170 or pass --proxy",
        }
    }
```

- [ ] **Step 4: Run `uv sync` and verify test fails**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv sync && uv run pytest tests/unit/test_errors.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'gembridge.errors'`

- [ ] **Step 5: Implement `src/gembridge/errors.py`**

```python
"""errors.py: structured error types and exit-code mapping."""

from __future__ import annotations

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_NETWORK = 3
EXIT_PARTIAL = 4

ERROR_EXIT_CODES: dict[str, int] = {
    "MODEL_NOT_FOUND": EXIT_ERROR,
    "UI_SELECTOR_FAILED": EXIT_ERROR,
    "RESPONSE_TIMEOUT": EXIT_ERROR,
    "BROWSER_LAUNCH_FAILED": EXIT_ERROR,
    "INVALID_INPUT": EXIT_USAGE,
    "CONFIG_ERROR": EXIT_USAGE,
    "PROFILE_NOT_FOUND": EXIT_USAGE,
    "NO_PROFILE_AVAILABLE": EXIT_USAGE,
    "PROXY_UNREACHABLE": EXIT_NETWORK,
    "TIMEZONE_MISMATCH": EXIT_NETWORK,
    "TIMEZONE_CHECK_FAILED": EXIT_NETWORK,
    "LOGIN_REQUIRED": EXIT_NETWORK,
    "VERIFICATION_REQUIRED": EXIT_NETWORK,
    "PROFILE_BUSY": EXIT_NETWORK,
    "NETWORK_ERROR": EXIT_NETWORK,
    "PARTIAL_RESPONSE": EXIT_PARTIAL,
}


def exit_code_for(code: str) -> int:
    """Return process exit code (1..4) for a symbolic Gembridge error code."""
    return ERROR_EXIT_CODES.get(code, EXIT_ERROR)


class GembridgeError(Exception):
    """Domain error with machine code, human message, and recovery hint."""

    def __init__(self, code: str, message: str, hint: str = "", exit_code: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.exit_code = exit_code if exit_code is not None else exit_code_for(code)

    def to_dict(self) -> dict[str, dict[str, str]]:
        return {
            "error": {
                "code": self.code,
                "message": self.message,
                "hint": self.hint,
            }
        }
```

- [ ] **Step 6: Run test to verify it passes**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv run pytest tests/unit/test_errors.py -v`
Expected: PASS

- [ ] **Step 7: Commit**

```bash
cd /home/bs/projects/personal/gembridge-cli
git add pyproject.toml src/gembridge/__init__.py src/gembridge/__main__.py src/gembridge/errors.py scripts/verify-cli tests/conftest.py tests/unit/test_errors.py
git commit -m "feat: scaffold gembridge-cli project and error hierarchy"
```

---

### Task 2: Configuration & Profile CRUD (`config.py`)

**Files:**
- Create: `src/gembridge/config.py`
- Test: `tests/unit/test_config.py`

**Interfaces:**
- Consumes (`errors.py`): `GembridgeError`
- Produces (`src/gembridge/config.py`):
  - `ProfileType = Literal["free", "paid"]`
  - `TimezoneMode = Literal["strict", "auto"]`
  - `class ProxyConfig(pydantic.BaseModel)`: `url`, `connect_timeout_s`, `timezone`, `timezone_mode`, `tz_check_interval_s`, `geoip_urls`
  - `class LimitsConfig(pydantic.BaseModel)`: `timeout_s`, `lock_wait_s`, `poll_interval_ms`, `settle_ms`, `login_timeout_s`
  - `class SelectorsConfig(pydantic.BaseModel)`: optional list overrides
  - `class ProfileConfig(pydantic.BaseModel)`: `type: ProfileType`, `default_model: str | None = None`, `proxy: str | None = None`, `timezone: str | None = None`, `max_concurrency: int = 3`, `enabled: bool = True`, `user_data_dir: str = ""`, `browser_binary: str = ""`, `extra_args: list[str] = []`
  - `class Config(pydantic.BaseModel)`: `default_profile: str = ""`, `proxy: ProxyConfig`, `limits: LimitsConfig`, `selectors: SelectorsConfig`, `profiles: dict[str, ProfileConfig]`
  - `config_dir() -> Path`, `data_dir() -> Path`, `state_dir() -> Path`, `config_path() -> Path`
  - `validate_profile_name(name: str) -> str`
  - `resolve_profile_dir(name: str, profile: ProfileConfig) -> Path`
  - `load_config(path: Path | None = None) -> Config`
  - `save_config(cfg: Config, path: Path | None = None) -> Path`
  - `add_profile(...) -> tuple[Config, Path]`, `use_profile(name: str) -> Config`, `remove_profile(name: str, delete_data: bool = False) -> tuple[Config, Path | None]`

- [ ] **Step 1: Write failing tests in `tests/unit/test_config.py` (including Review Focus #1)**

```python
from pathlib import Path

import pytest

from gembridge.config import (
    Config,
    add_profile,
    config_path,
    load_config,
    remove_profile,
    save_config,
    use_profile,
    validate_profile_name,
)
from gembridge.errors import GembridgeError


def test_default_config_when_missing(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMBRIDGE_CONFIG_DIR", str(tmp_path / "cfg"))
    cfg = load_config()
    assert isinstance(cfg, Config)
    assert cfg.proxy.url == "socks5://localhost:20170"
    assert cfg.proxy.timezone == "America/New_York"
    assert cfg.proxy.timezone_mode == "strict"
    assert cfg.proxy.tz_check_interval_s == 900
    assert cfg.profiles == {}


def test_corrupt_toml_raises_config_error(monkeypatch, tmp_path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True)
    bad_file = cfg_dir / "config.toml"
    bad_file.write_text("default_profile = [unclosed\n", encoding="utf-8")
    monkeypatch.setenv("GEMBRIDGE_CONFIG_DIR", str(cfg_dir))
    with pytest.raises(GembridgeError) as exc_info:
        load_config()
    assert exc_info.value.code == "CONFIG_ERROR"
    assert exc_info.value.exit_code == 2
    assert str(bad_file) in exc_info.value.message


@pytest.mark.parametrize("bad_name", ["../evil", "a/b", "bad name", "", ".hidden", "-dash"])
def test_invalid_profile_name_rejected(bad_name):
    with pytest.raises(GembridgeError) as exc_info:
        validate_profile_name(bad_name)
    assert exc_info.value.code == "CONFIG_ERROR"
    assert exc_info.value.exit_code == 2


def test_profile_crud_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMBRIDGE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("GEMBRIDGE_DATA_DIR", str(tmp_path / "data"))

    cfg, prof_dir = add_profile(
        name="work-paid",
        profile_type="paid",
        default_model="Gemini 4 Neon",
        set_default=True,
    )
    assert prof_dir.exists()
    assert (prof_dir.stat().st_mode & 0o777) == 0o700
    assert cfg.default_profile == "work-paid"
    assert cfg.profiles["work-paid"].type == "paid"
    assert cfg.profiles["work-paid"].default_model == "Gemini 4 Neon"

    add_profile(name="free-1", profile_type="free", default_model=None)
    cfg2 = use_profile("free-1")
    assert cfg2.default_profile == "free-1"
    assert load_config().default_profile == "free-1"

    cfg3, removed_dir = remove_profile("work-paid", delete_data=True)
    assert "work-paid" not in cfg3.profiles
    assert removed_dir == prof_dir
    assert not prof_dir.exists()
    assert config_path().exists()


def test_unknown_keys_rejected_by_pydantic(monkeypatch, tmp_path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.toml").write_text("bogus_key = 123\n", encoding="utf-8")
    monkeypatch.setenv("GEMBRIDGE_CONFIG_DIR", str(cfg_dir))
    with pytest.raises(GembridgeError) as exc_info:
        load_config()
    assert exc_info.value.code == "CONFIG_ERROR"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv run pytest tests/unit/test_config.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'gembridge.config'`

- [ ] **Step 3: Implement `src/gembridge/config.py`**

```python
"""config.py: TOML load/save/validate and profile CRUD."""

from __future__ import annotations

import os
import re
import shutil
import tomllib
from pathlib import Path
from typing import Literal

import pydantic
import tomli_w
from platformdirs import user_config_dir, user_data_dir, user_state_dir

from .errors import GembridgeError

ProfileType = Literal["free", "paid"]
TimezoneMode = Literal["strict", "auto"]

_PROFILE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

DEFAULT_GEOIP_URLS = [
    "https://ipwho.is/",
    "https://ipapi.co/json/",
]


class ProxyConfig(pydantic.BaseModel):
    model_config = {"extra": "forbid"}
    url: str = "socks5://localhost:20170"
    connect_timeout_s: float = 3.0
    timezone: str = "America/New_York"
    timezone_mode: TimezoneMode = "strict"
    tz_check_interval_s: int = 900
    geoip_urls: list[str] = list(DEFAULT_GEOIP_URLS)

    @pydantic.field_validator("connect_timeout_s")
    @classmethod
    def _positive_timeout(cls, v: float) -> float:
        if v <= 0 or v > 60:
            raise ValueError("connect_timeout_s must be between 0 and 60")
        return v

    @pydantic.field_validator("tz_check_interval_s")
    @classmethod
    def _valid_interval(cls, v: int) -> int:
        if v < 0:
            raise ValueError("tz_check_interval_s must be >= 0")
        return v


class LimitsConfig(pydantic.BaseModel):
    model_config = {"extra": "forbid"}
    timeout_s: int = 300
    lock_wait_s: int = 180
    poll_interval_ms: int = 150
    settle_ms: int = 600
    login_timeout_s: int = 600


class SelectorsConfig(pydantic.BaseModel):
    model_config = {"extra": "forbid"}
    composer: list[str] = []
    send_button: list[str] = []
    model_picker_button: list[str] = []
    model_option: list[str] = []
    response_container: list[str] = []
    stop_button: list[str] = []
    sign_in_indicator: list[str] = []
    verification_indicator: list[str] = []


class ProfileConfig(pydantic.BaseModel):
    model_config = {"extra": "forbid"}
    type: ProfileType
    default_model: str | None = None
    proxy: str | None = None
    timezone: str | None = None
    max_concurrency: int = 3
    enabled: bool = True
    user_data_dir: str = ""
    browser_binary: str = ""
    extra_args: list[str] = []

    @pydantic.field_validator("max_concurrency")
    @classmethod
    def _concurrency_range(cls, v: int) -> int:
        if v < 1 or v > 3:
            raise ValueError("max_concurrency must be between 1 and 3")
        return v


class Config(pydantic.BaseModel):
    model_config = {"extra": "forbid"}
    default_profile: str = ""
    proxy: ProxyConfig = ProxyConfig()
    limits: LimitsConfig = LimitsConfig()
    selectors: SelectorsConfig = SelectorsConfig()
    profiles: dict[str, ProfileConfig] = {}


def config_dir() -> Path:
    return Path(os.environ.get("GEMBRIDGE_CONFIG_DIR") or user_config_dir("gembridge"))


def data_dir() -> Path:
    return Path(os.environ.get("GEMBRIDGE_DATA_DIR") or user_data_dir("gembridge"))


def state_dir() -> Path:
    return Path(os.environ.get("GEMBRIDGE_STATE_DIR") or user_state_dir("gembridge"))


def config_path() -> Path:
    return config_dir() / "config.toml"


def validate_profile_name(name: str) -> str:
    if not _PROFILE_NAME_RE.fullmatch(name):
        raise GembridgeError(
            "CONFIG_ERROR",
            f"invalid profile name {name!r}",
            "use 1-64 characters starting with letter/digit, containing only letters, digits, '-' or '_'",
        )
    return name


def resolve_profile_dir(name: str, profile: ProfileConfig) -> Path:
    validate_profile_name(name)
    if profile.user_data_dir:
        return Path(profile.user_data_dir).expanduser().resolve()
    return (data_dir() / "profiles" / name).resolve()


def load_config(path: Path | None = None) -> Config:
    target = path or config_path()
    if not target.exists():
        return Config()
    try:
        raw_bytes = target.read_bytes()
        data = tomllib.loads(raw_bytes.decode("utf-8"))
        cfg = Config.model_validate(data)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError, pydantic.ValidationError) as exc:
        raise GembridgeError(
            "CONFIG_ERROR",
            f"failed to load config file {target}: {exc}",
            f"fix or remove {target}",
        ) from exc
    for pname in cfg.profiles:
        validate_profile_name(pname)
    if cfg.default_profile and cfg.default_profile not in cfg.profiles:
        raise GembridgeError(
            "CONFIG_ERROR",
            f"default_profile {cfg.default_profile!r} not found in {target}",
            "run `gembridge profile use <name>` or fix default_profile",
        )
    return cfg


def save_config(cfg: Config, path: Path | None = None) -> Path:
    target = path or config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = cfg.model_dump(exclude_none=True)
    target.write_text(tomli_w.dumps(payload), encoding="utf-8")
    return target


def add_profile(
    name: str,
    profile_type: ProfileType,
    *,
    default_model: str | None = None,
    proxy: str | None = None,
    timezone: str | None = None,
    max_concurrency: int = 3,
    user_data_dir_override: str = "",
    browser_binary: str = "",
    set_default: bool = False,
) -> tuple[Config, Path]:
    validate_profile_name(name)
    cfg = load_config()
    if name in cfg.profiles:
        raise GembridgeError(
            "CONFIG_ERROR",
            f"profile {name!r} already exists",
            "choose another name or remove the existing profile first",
        )
    entry = ProfileConfig(
        type=profile_type,
        default_model=default_model,
        proxy=proxy,
        timezone=timezone,
        max_concurrency=max_concurrency,
        user_data_dir=user_data_dir_override,
        browser_binary=browser_binary,
    )
    prof_dir = resolve_profile_dir(name, entry)
    prof_dir.mkdir(parents=True, exist_ok=True)
    os.chmod(prof_dir, 0o700)
    cfg.profiles[name] = entry
    if set_default or not cfg.default_profile:
        cfg.default_profile = name
    save_config(cfg)
    return cfg, prof_dir


def use_profile(name: str) -> Config:
    validate_profile_name(name)
    cfg = load_config()
    if name not in cfg.profiles:
        raise GembridgeError(
            "PROFILE_NOT_FOUND",
            f"profile {name!r} does not exist",
            "run `gembridge profile list` to see available profiles",
        )
    cfg.default_profile = name
    save_config(cfg)
    return cfg


def remove_profile(name: str, delete_data: bool = False) -> tuple[Config, Path | None]:
    validate_profile_name(name)
    cfg = load_config()
    if name not in cfg.profiles:
        raise GembridgeError(
            "PROFILE_NOT_FOUND",
            f"profile {name!r} does not exist",
            "run `gembridge profile list` to see available profiles",
        )
    entry = cfg.profiles.pop(name)
    prof_dir = resolve_profile_dir(name, entry)
    if cfg.default_profile == name:
        cfg.default_profile = next(iter(cfg.profiles), "")
    save_config(cfg)
    removed_dir: Path | None = None
    if delete_data and prof_dir.exists():
        shutil.rmtree(prof_dir)
        removed_dir = prof_dir
    return cfg, removed_dir
```

- [ ] **Step 4: Run tests to verify pass**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv run pytest tests/unit/test_config.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
cd /home/bs/projects/personal/gembridge-cli
git add src/gembridge/config.py tests/unit/test_config.py
git commit -m "feat: add TOML config management and profile CRUD"
```

---

### Task 3: Prompt Formatting & Input Resolution (`prompt.py`)

**Files:**
- Create: `src/gembridge/prompt.py`
- Test: `tests/unit/test_prompt.py`

**Interfaces:**
- Consumes (`errors.py`): `GembridgeError`
- Produces (`src/gembridge/prompt.py`):
  - `class PreparedPrompt(NamedTuple)`: `raw_prompt: str`, `final_prompt: str`, `repo_path: str | None`
  - `prepare_prompt(prompt_arg: str | None, *, prompt_file: Path | None = None, repo_path: Path | None = None, no_prefix: bool = False, no_input: bool = False, stdin: TextIO | None = None, cwd: Path | None = None) -> PreparedPrompt`

- [ ] **Step 1: Write failing tests in `tests/unit/test_prompt.py` (including Review Focus #2)**

```python
import io
from pathlib import Path

import pytest

from gembridge.errors import GembridgeError
from gembridge.prompt import prepare_prompt


def test_prepare_prompt_prefixes_cwd_by_default(tmp_path):
    res = prepare_prompt("explain auth", cwd=tmp_path)
    assert res.repo_path == str(tmp_path.resolve())
    assert res.raw_prompt == "explain auth"
    assert res.final_prompt == f"@Gembridge  Repo path is: {tmp_path.resolve()}\nexplain auth"


def test_prepare_prompt_explicit_repo_path_and_no_prefix(tmp_path):
    target = tmp_path / "repo"
    target.mkdir()
    res = prepare_prompt("hello", repo_path=target, no_prefix=True)
    assert res.repo_path is None
    assert res.final_prompt == "hello"


def test_prepare_prompt_from_file_and_stdin(tmp_path):
    pfile = tmp_path / "p.txt"
    pfile.write_text("  from file  \n", encoding="utf-8")
    res_file = prepare_prompt(None, prompt_file=pfile, cwd=tmp_path)
    assert res_file.raw_prompt == "from file"

    fake_stdin = io.StringIO("from stdin\n")
    res_stdin = prepare_prompt("-", cwd=tmp_path, stdin=fake_stdin)
    assert res_stdin.raw_prompt == "from stdin"


def test_prepare_prompt_rejects_empty_or_whitespace_without_blocking(tmp_path):
    empty_stdin = io.StringIO("   \n\t  ")
    with pytest.raises(GembridgeError) as exc_info:
        prepare_prompt(None, cwd=tmp_path, no_input=True, stdin=empty_stdin)
    assert exc_info.value.code == "INVALID_INPUT"
    assert exc_info.value.exit_code == 2


def test_prepare_prompt_rejects_both_arg_and_file(tmp_path):
    pfile = tmp_path / "p.txt"
    pfile.write_text("hi", encoding="utf-8")
    with pytest.raises(GembridgeError) as exc_info:
        prepare_prompt("inline", prompt_file=pfile, cwd=tmp_path)
    assert exc_info.value.code == "INVALID_INPUT"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv run pytest tests/unit/test_prompt.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'gembridge.prompt'`

- [ ] **Step 3: Implement `src/gembridge/prompt.py`**

```python
"""prompt.py: prompt input resolution and @Gembridge prefix formatting."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import NamedTuple, TextIO

from .errors import GembridgeError


class PreparedPrompt(NamedTuple):
    raw_prompt: str
    final_prompt: str
    repo_path: str | None


def _read_prompt_text(
    prompt_arg: str | None,
    prompt_file: Path | None,
    no_input: bool,
    stdin: TextIO,
) -> str:
    if prompt_arg is not None and prompt_arg != "-" and prompt_file is not None:
        raise GembridgeError(
            "INVALID_INPUT",
            "cannot pass both positional PROMPT and --prompt-file",
            "pass either PROMPT or --prompt-file",
        )
    if prompt_file is not None:
        try:
            return prompt_file.read_text(encoding="utf-8").strip()
        except OSError as exc:
            raise GembridgeError(
                "INVALID_INPUT",
                f"cannot read prompt file {prompt_file}: {exc}",
                "verify the file path and permissions",
            ) from exc
    if prompt_arg == "-":
        return stdin.read().strip()
    if prompt_arg is not None:
        return prompt_arg.strip()
    is_tty = getattr(stdin, "isatty", lambda: False)()
    if not is_tty:
        return stdin.read().strip()
    if no_input:
        raise GembridgeError(
            "INVALID_INPUT",
            "no prompt provided under --no-input",
            "pass PROMPT, --prompt-file PATH, or pipe stdin",
        )
    raise GembridgeError(
        "INVALID_INPUT",
        "no prompt provided",
        "pass PROMPT, --prompt-file PATH, or pipe stdin",
    )


def prepare_prompt(
    prompt_arg: str | None,
    *,
    prompt_file: Path | None = None,
    repo_path: Path | None = None,
    no_prefix: bool = False,
    no_input: bool = False,
    stdin: TextIO | None = None,
    cwd: Path | None = None,
) -> PreparedPrompt:
    stream = stdin if stdin is not None else sys.stdin
    raw = _read_prompt_text(prompt_arg, prompt_file, no_input, stream)
    if not raw:
        raise GembridgeError(
            "INVALID_INPUT",
            "prompt cannot be empty or whitespace-only",
            "provide a non-empty prompt",
        )
    if no_prefix:
        return PreparedPrompt(raw_prompt=raw, final_prompt=raw, repo_path=None)
    resolved_repo = str((repo_path or cwd or Path.cwd()).expanduser().resolve())
    formatted = f"@Gembridge  Repo path is: {resolved_repo}\n{raw}"
    return PreparedPrompt(raw_prompt=raw, final_prompt=formatted, repo_path=resolved_repo)
```

- [ ] **Step 4: Run test to verify pass**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv run pytest tests/unit/test_prompt.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
cd /home/bs/projects/personal/gembridge-cli
git add src/gembridge/prompt.py tests/unit/test_prompt.py
git commit -m "feat: add prompt input resolution and @Gembridge prefix formatting"
```

---

### Task 4: Mandatory Proxy Pre-Flight (`proxy.py`) & Periodic IP Timezone Verification (`timezone.py`)

**Files:**
- Create: `src/gembridge/proxy.py`, `src/gembridge/timezone.py`
- Test: `tests/unit/test_proxy.py`, `tests/unit/test_timezone.py`

**Interfaces:**
- Consumes (`errors.py`, `config.py`): `GembridgeError`, `Config`, `ProfileConfig`, `state_dir`
- Produces (`src/gembridge/proxy.py`):
  - `class ParsedProxy(NamedTuple)`: `url: str`, `scheme: str`, `host: str`, `port: int`
  - `resolve_proxy_url(cli_proxy: str | None, profile: ProfileConfig | None, cfg: Config, env: Mapping[str, str] | None = None) -> str`
  - `parse_proxy_url(url: str) -> ParsedProxy`
  - `verify_proxy_running(url: str, timeout_s: float = 3.0) -> ParsedProxy`
- Produces (`src/gembridge/timezone.py`):
  - `class TimezoneResult(NamedTuple)`: `active_tz: str`, `detected_tz: str`, `expected_tz: str`, `source: str`, `ip: str`
  - `resolve_expected_timezone(cli_tz: str | None, profile: ProfileConfig | None, cfg: Config, env: Mapping[str, str] | None = None) -> str`
  - `verify_timezone(proxy_url: str, expected_tz: str, cfg: Config, *, refresh: bool = False, transport: httpx.BaseTransport | None = None, now: float | None = None) -> TimezoneResult`

- [ ] **Step 1: Write failing tests in `tests/unit/test_proxy.py` and `tests/unit/test_timezone.py` (including Review Focus #3)**

`tests/unit/test_proxy.py`:
```python
import socket
import threading

import pytest

from gembridge.config import Config
from gembridge.errors import GembridgeError
from gembridge.proxy import parse_proxy_url, resolve_proxy_url, verify_proxy_running


def _start_mock_tcp(reply: bytes | None) -> tuple[int, threading.Thread, threading.Event]:
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def _serve() -> None:
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            with conn:
                if reply is not None:
                    conn.recv(16)
                    conn.sendall(reply)
        srv.close()

    t = threading.Thread(target=_serve, daemon=True)
    t.start()
    return port, t, stop


def test_resolve_proxy_precedence():
    cfg = Config()
    assert resolve_proxy_url("socks5://127.0.0.1:9999", None, cfg, {"GEMBRIDGE_PROXY": "socks5://127.0.0.1:8888"}) == "socks5://127.0.0.1:9999"
    assert resolve_proxy_url(None, None, cfg, {"GEMBRIDGE_PROXY": "socks5://127.0.0.1:8888"}) == "socks5://127.0.0.1:8888"
    assert resolve_proxy_url(None, None, cfg, {}) == "socks5://localhost:20170"


@pytest.mark.parametrize("bad_url", ["", "ftp://localhost:20170", "socks5://localhost"])
def test_invalid_proxy_url_raises_config_error(bad_url):
    with pytest.raises(GembridgeError) as exc_info:
        parse_proxy_url(bad_url)
    assert exc_info.value.code == "CONFIG_ERROR"
    assert exc_info.value.exit_code == 2


def test_socks5_probe_success_and_auth_rejection():
    port_ok, t_ok, stop_ok = _start_mock_tcp(b"\x05\x00")
    try:
        parsed = verify_proxy_running(f"socks5://127.0.0.1:{port_ok}", timeout_s=1.0)
        assert parsed.port == port_ok
    finally:
        stop_ok.set()
        t_ok.join(timeout=1.0)

    port_rej, t_rej, stop_rej = _start_mock_tcp(b"\x05\xff")
    try:
        with pytest.raises(GembridgeError) as exc_info:
            verify_proxy_running(f"socks5://127.0.0.1:{port_rej}", timeout_s=1.0)
        assert exc_info.value.code == "PROXY_UNREACHABLE"
        assert exc_info.value.exit_code == 3
    finally:
        stop_rej.set()
        t_rej.join(timeout=1.0)


def test_closed_port_raises_proxy_unreachable():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    closed_port = s.getsockname()[1]
    s.close()
    with pytest.raises(GembridgeError) as exc_info:
        verify_proxy_running(f"socks5://127.0.0.1:{closed_port}", timeout_s=0.5)
    assert exc_info.value.code == "PROXY_UNREACHABLE"
    assert exc_info.value.exit_code == 3
```

`tests/unit/test_timezone.py`:
```python
import json

import httpx
import pytest

from gembridge.config import Config
from gembridge.errors import GembridgeError
from gembridge.timezone import verify_timezone


def _mock_transport(mapping: dict[str, tuple[int, dict]]) -> httpx.MockTransport:
    def _handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        status, payload = mapping.get(url, (500, {}))
        return httpx.Response(status, json=payload)

    return httpx.MockTransport(_handler)


def test_strict_timezone_match_and_ttl_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMBRIDGE_STATE_DIR", str(tmp_path / "state"))
    calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json={"ip": "1.2.3.4", "timezone": {"id": "America/New_York"}})

    cfg = Config()
    t = httpx.MockTransport(_handler)
    res1 = verify_timezone("socks5://127.0.0.1:20170", "America/New_York", cfg, transport=t, now=1000.0)
    assert res1.active_tz == "America/New_York"
    assert res1.source == "live"
    assert calls == 1

    res2 = verify_timezone("socks5://127.0.0.1:20170", "America/New_York", cfg, transport=t, now=1100.0)
    assert res2.source == "cache"
    assert calls == 1

    res3 = verify_timezone("socks5://127.0.0.1:20170", "America/New_York", cfg, transport=t, now=2000.0)
    assert res3.source == "live"
    assert calls == 2


def test_strict_mismatch_fails_and_auto_adapts(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMBRIDGE_STATE_DIR", str(tmp_path / "state"))
    t = _mock_transport({"https://ipwho.is/": (200, {"ip": "5.6.7.8", "timezone": "Europe/Berlin"})})
    cfg = Config()
    with pytest.raises(GembridgeError) as exc_info:
        verify_timezone("socks5://127.0.0.1:20170", "America/New_York", cfg, transport=t, now=1000.0)
    assert exc_info.value.code == "TIMEZONE_MISMATCH"
    assert exc_info.value.exit_code == 3

    cfg.proxy.timezone_mode = "auto"
    res = verify_timezone("socks5://127.0.0.1:20170", "America/New_York", cfg, refresh=True, transport=t, now=1000.0)
    assert res.active_tz == "Europe/Berlin"
    assert res.detected_tz == "Europe/Berlin"


def test_corrupt_tz_cache_recovers_via_live_lookup(monkeypatch, tmp_path):
    state_dir = tmp_path / "state"
    state_dir.mkdir(parents=True)
    (state_dir / "tz_cache.json").write_text("{corrupt json", encoding="utf-8")
    monkeypatch.setenv("GEMBRIDGE_STATE_DIR", str(state_dir))
    t = _mock_transport({"https://ipwho.is/": (200, {"ip": "1.2.3.4", "timezone": "America/New_York"})})
    res = verify_timezone("socks5://127.0.0.1:20170", "America/New_York", Config(), transport=t, now=1000.0)
    assert res.active_tz == "America/New_York"
    assert json.loads((state_dir / "tz_cache.json").read_text())["socks5://127.0.0.1:20170"]["tz"] == "America/New_York"


def test_all_geoip_providers_fail(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMBRIDGE_STATE_DIR", str(tmp_path / "state"))
    t = _mock_transport({})
    with pytest.raises(GembridgeError) as exc_info:
        verify_timezone("socks5://127.0.0.1:20170", "America/New_York", Config(), transport=t, now=1000.0)
    assert exc_info.value.code == "TIMEZONE_CHECK_FAILED"
    assert exc_info.value.exit_code == 3
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv run pytest tests/unit/test_proxy.py tests/unit/test_timezone.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `src/gembridge/proxy.py` and `src/gembridge/timezone.py`**

`src/gembridge/proxy.py`:
```python
"""proxy.py: proxy URL resolution, validation, and TCP/SOCKS5 liveness probe."""

from __future__ import annotations

import os
import socket
from collections.abc import Mapping
from typing import NamedTuple
from urllib.parse import urlparse

from .config import Config, ProfileConfig
from .errors import GembridgeError

ALLOWED_SCHEMES = frozenset({"socks5", "socks5h", "http", "https"})


class ParsedProxy(NamedTuple):
    url: str
    scheme: str
    host: str
    port: int


def resolve_proxy_url(
    cli_proxy: str | None,
    profile: ProfileConfig | None,
    cfg: Config,
    env: Mapping[str, str] | None = None,
) -> str:
    environ = env if env is not None else os.environ
    candidates = [
        cli_proxy,
        environ.get("GEMBRIDGE_PROXY"),
        profile.proxy if profile else None,
        cfg.proxy.url,
    ]
    for item in candidates:
        if item and item.strip():
            return item.strip()
    raise GembridgeError(
        "CONFIG_ERROR",
        "proxy URL is empty",
        "configure [proxy].url or pass --proxy socks5://localhost:20170",
    )


def parse_proxy_url(url: str) -> ParsedProxy:
    if not url or not url.strip():
        raise GembridgeError("CONFIG_ERROR", "proxy URL cannot be empty", "pass --proxy socks5://localhost:20170")
    parsed = urlparse(url.strip())
    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise GembridgeError(
            "CONFIG_ERROR",
            f"unsupported proxy scheme {scheme!r} in {url!r}",
            f"use one of: {', '.join(sorted(ALLOWED_SCHEMES))}",
        )
    if not parsed.hostname or parsed.port is None:
        raise GembridgeError(
            "CONFIG_ERROR",
            f"proxy URL {url!r} must include host and port",
            "example: socks5://localhost:20170",
        )
    return ParsedProxy(url=url.strip(), scheme=scheme, host=parsed.hostname, port=parsed.port)


def verify_proxy_running(url: str, timeout_s: float = 3.0) -> ParsedProxy:
    parsed = parse_proxy_url(url)
    try:
        with socket.create_connection((parsed.host, parsed.port), timeout=timeout_s) as sock:
            sock.settimeout(timeout_s)
            if parsed.scheme in {"socks5", "socks5h"}:
                sock.sendall(b"\x05\x01\x00")
                reply = sock.recv(2)
                if len(reply) < 2 or reply[0] != 0x05 or reply[1] == 0xFF:
                    raise GembridgeError(
                        "PROXY_UNREACHABLE",
                        f"SOCKS5 proxy {parsed.host}:{parsed.port} rejected handshake ({reply!r})",
                        f"verify your SOCKS5 proxy at {parsed.url}",
                    )
    except GembridgeError:
        raise
    except OSError as exc:
        raise GembridgeError(
            "PROXY_UNREACHABLE",
            f"proxy {parsed.url} is not reachable: {exc}",
            f"start the proxy on {parsed.host}:{parsed.port} or pass --proxy",
        ) from exc
    return parsed
```

`src/gembridge/timezone.py`:
```python
"""timezone.py: periodic GeoIP timezone verification through the active proxy."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NamedTuple

import httpx
from filelock import FileLock

from .config import Config, ProfileConfig, state_dir
from .errors import GembridgeError


class TimezoneResult(NamedTuple):
    active_tz: str
    detected_tz: str
    expected_tz: str
    source: str
    ip: str


def resolve_expected_timezone(
    cli_tz: str | None,
    profile: ProfileConfig | None,
    cfg: Config,
    env: Mapping[str, str] | None = None,
) -> str:
    environ = env if env is not None else os.environ
    for item in (cli_tz, environ.get("GEMBRIDGE_TIMEZONE"), profile.timezone if profile else None, cfg.proxy.timezone):
        if item and item.strip():
            return item.strip()
    return "America/New_York"


def _extract_tz_and_ip(payload: Any) -> tuple[str, str]:
    if not isinstance(payload, dict):
        return "", ""
    ip = str(payload.get("ip") or payload.get("query") or "")
    tz_val = payload.get("timezone")
    if isinstance(tz_val, dict):
        tz = str(tz_val.get("id") or tz_val.get("name") or "")
    elif isinstance(tz_val, str):
        tz = tz_val
    else:
        tz = str(payload.get("time_zone") or "")
    return tz.strip(), ip.strip()


def _query_geoip(
    proxy_url: str,
    geoip_urls: list[str],
    timeout_s: float,
    transport: httpx.BaseTransport | None,
) -> tuple[str, str]:
    client_kwargs: dict[str, Any] = {"timeout": timeout_s}
    if transport is not None:
        client_kwargs["transport"] = transport
    else:
        client_kwargs["proxy"] = proxy_url
    errors: list[str] = []
    with httpx.Client(**client_kwargs) as client:
        for url in geoip_urls:
            try:
                resp = client.get(url)
                if resp.status_code != 200:
                    errors.append(f"{url}: HTTP {resp.status_code}")
                    continue
                tz, ip = _extract_tz_and_ip(resp.json())
                if tz:
                    return tz, ip
                errors.append(f"{url}: missing timezone field")
            except Exception as exc:
                errors.append(f"{url}: {exc}")
    raise GembridgeError(
        "TIMEZONE_CHECK_FAILED",
        f"could not determine proxy IP timezone ({'; '.join(errors)})",
        "check proxy internet connectivity or configure [proxy].geoip_urls",
    )


def _read_cache(cache_path: Path) -> dict[str, dict[str, Any]]:
    if not cache_path.exists():
        return {}
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def verify_timezone(
    proxy_url: str,
    expected_tz: str,
    cfg: Config,
    *,
    refresh: bool = False,
    transport: httpx.BaseTransport | None = None,
    now: float | None = None,
) -> TimezoneResult:
    sdir = state_dir()
    sdir.mkdir(parents=True, exist_ok=True)
    cache_path = sdir / "tz_cache.json"
    lock_path = sdir / ".tz.lock"
    ts = now if now is not None else time.time()

    detected_tz = ""
    ip = ""
    source = "live"

    with FileLock(str(lock_path), timeout=10.0):
        cache = _read_cache(cache_path)
        entry = cache.get(proxy_url)
        if (
            not refresh
            and isinstance(entry, dict)
            and isinstance(entry.get("checked_at"), (int, float))
            and (ts - float(entry["checked_at"])) < cfg.proxy.tz_check_interval_s
            and entry.get("tz")
        ):
            detected_tz = str(entry["tz"])
            ip = str(entry.get("ip", ""))
            source = "cache"
        else:
            detected_tz, ip = _query_geoip(
                proxy_url,
                cfg.proxy.geoip_urls,
                max(cfg.proxy.connect_timeout_s, 5.0),
                transport,
            )
            cache[proxy_url] = {"tz": detected_tz, "ip": ip, "checked_at": ts}
            cache_path.write_text(json.dumps(cache, indent=2), encoding="utf-8")

    if cfg.proxy.timezone_mode == "strict" and detected_tz != expected_tz:
        raise GembridgeError(
            "TIMEZONE_MISMATCH",
            f"proxy IP timezone {detected_tz!r} (IP {ip or 'unknown'}) != expected {expected_tz!r}",
            "update your proxy exit node, pass --timezone, or set timezone_mode = 'auto'",
        )
    active_tz = detected_tz if cfg.proxy.timezone_mode == "auto" else expected_tz
    return TimezoneResult(
        active_tz=active_tz,
        detected_tz=detected_tz,
        expected_tz=expected_tz,
        source=source,
        ip=ip,
    )
```

- [ ] **Step 4: Run tests to verify pass**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv run pytest tests/unit/test_proxy.py tests/unit/test_timezone.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
cd /home/bs/projects/personal/gembridge-cli
git add src/gembridge/proxy.py src/gembridge/timezone.py tests/unit/test_proxy.py tests/unit/test_timezone.py
git commit -m "feat: add mandatory proxy pre-flight and periodic IP timezone check"
```

---

### Task 5: Concurrency Slot Locking (`locking.py`) & Round-Robin Pool (`pool.py`)

**Files:**
- Create: `src/gembridge/locking.py`, `src/gembridge/pool.py`
- Test: `tests/unit/test_locking.py`, `tests/unit/test_pool.py`

**Interfaces:**
- Consumes (`errors.py`, `config.py`): `GembridgeError`, `Config`, `ProfileConfig`, `ProfileType`, `resolve_profile_dir`, `state_dir`
- Produces (`src/gembridge/locking.py`):
  - `class BrowserMetadata(pydantic.BaseModel)`: `pid: int`, `ws_url: str`, `proxy_url: str`, `timezone: str`
  - `class SlotLease`: `.profile_dir: Path`, `.slot_index: int`, `.release() -> None`, context manager
  - `ensure_profile_dir(profile_dir: Path) -> None`
  - `try_acquire_slot(profile_dir: Path, max_concurrency: int) -> SlotLease | None`
  - `acquire_slot(profile_dir: Path, max_concurrency: int, wait_s: float) -> SlotLease`
  - `acquire_all_slots(profile_dir: Path, max_concurrency: int, wait_s: float) -> contextlib.AbstractContextManager[None]`
  - `browser_lock(profile_dir: Path, wait_s: float = 30.0) -> contextlib.AbstractContextManager[FileLock]`
  - `active_slot_count(profile_dir: Path, max_concurrency: int) -> int`
  - `read_browser_metadata(profile_dir: Path) -> BrowserMetadata | None`
  - `write_browser_metadata(profile_dir: Path, meta: BrowserMetadata) -> None`
  - `clear_browser_metadata(profile_dir: Path) -> None`
  - `is_pid_alive(pid: int) -> bool`
- Produces (`src/gembridge/pool.py`):
  - `class AcquiredProfile(NamedTuple)`: `name: str`, `profile: ProfileConfig`, `profile_dir: Path`, `lease: SlotLease`
  - `resolve_and_acquire_profile(cfg: Config, *, profile_name: str | None = None, profile_type: ProfileType | None = None, wait_s: float | None = None) -> AcquiredProfile`
  - `resolve_profile_for_status(cfg: Config, *, profile_name: str | None = None, profile_type: ProfileType | None = None) -> tuple[str, ProfileConfig, Path]`

- [ ] **Step 1: Write failing tests in `tests/unit/test_locking.py` and `tests/unit/test_pool.py` (including Review Focus #4)**

`tests/unit/test_locking.py`:
```python
import pytest

from gembridge.errors import GembridgeError
from gembridge.locking import (
    BrowserMetadata,
    acquire_all_slots,
    acquire_slot,
    active_slot_count,
    clear_browser_metadata,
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

    with pytest.raises(GembridgeError) as exc_info:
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
    with pytest.raises(GembridgeError) as exc_info:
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
        BrowserMetadata(pid=99999999, ws_url="ws://127.0.0.1:9999/devtools/browser/1", proxy_url="socks5://localhost:20170", timezone="America/New_York"),
    )
    meta = read_browser_metadata(pdir)
    assert meta is None
    assert not (pdir / ".browser.json").exists()
    clear_browser_metadata(pdir)
```

`tests/unit/test_pool.py`:
```python
import pytest

from gembridge.config import Config, ProfileConfig
from gembridge.errors import GembridgeError
from gembridge.pool import resolve_and_acquire_profile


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
    monkeypatch.setenv("GEMBRIDGE_STATE_DIR", str(tmp_path / "state"))
    cfg = _make_cfg(tmp_path)

    acq1 = resolve_and_acquire_profile(cfg, profile_type="free", wait_s=0.2)
    assert acq1.name == "free-a"

    acq2 = resolve_and_acquire_profile(cfg, profile_type="free", wait_s=0.2)
    assert acq2.name == "free-b"

    with pytest.raises(GembridgeError) as exc_info:
        resolve_and_acquire_profile(cfg, profile_type="free", wait_s=0.05)
    assert exc_info.value.code == "PROFILE_BUSY"
    assert exc_info.value.exit_code == 3

    acq1.lease.release()
    acq2.lease.release()


def test_corrupt_rr_state_and_shrinking_pool_recover(monkeypatch, tmp_path):
    sdir = tmp_path / "state"
    sdir.mkdir(parents=True)
    (sdir / "rr_state.json").write_text("{bad json", encoding="utf-8")
    monkeypatch.setenv("GEMBRIDGE_STATE_DIR", str(sdir))
    cfg = _make_cfg(tmp_path)

    acq = resolve_and_acquire_profile(cfg, profile_type="paid", wait_s=0.1)
    assert acq.name == "paid-a"
    acq.lease.release()


def test_no_profile_available_for_missing_type(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMBRIDGE_STATE_DIR", str(tmp_path / "state"))
    cfg = Config(
        default_profile="free-a",
        profiles={"free-a": ProfileConfig(type="free", user_data_dir=str(tmp_path / "free-a"))},
    )
    with pytest.raises(GembridgeError) as exc_info:
        resolve_and_acquire_profile(cfg, profile_type="paid", wait_s=0.1)
    assert exc_info.value.code == "NO_PROFILE_AVAILABLE"
    assert exc_info.value.exit_code == 2


def test_mutually_exclusive_profile_flags_rejected(tmp_path):
    cfg = _make_cfg(tmp_path)
    with pytest.raises(GembridgeError) as exc_info:
        resolve_and_acquire_profile(cfg, profile_name="free-a", profile_type="free")
    assert exc_info.value.code == "INVALID_INPUT"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv run pytest tests/unit/test_locking.py tests/unit/test_pool.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `src/gembridge/locking.py` and `src/gembridge/pool.py`**

`src/gembridge/locking.py`:
```python
"""locking.py: per-profile concurrency slot locks and CDP browser metadata."""

from __future__ import annotations

import contextlib
import os
import stat
import time
from collections.abc import Iterator
from pathlib import Path

import pydantic
from filelock import FileLock, Timeout

from .errors import GembridgeError


class BrowserMetadata(pydantic.BaseModel):
    pid: int
    ws_url: str
    proxy_url: str
    timezone: str


class SlotLease:
    """Held concurrency slot for a profile."""

    def __init__(self, profile_dir: Path, slot_index: int, lock: FileLock) -> None:
        self.profile_dir = profile_dir
        self.slot_index = slot_index
        self._lock = lock
        self._released = False

    def release(self) -> None:
        if not self._released:
            self._released = True
            with contextlib.suppress(Exception):
                self._lock.release()

    def __enter__(self) -> SlotLease:
        return self

    def __exit__(self, *_: object) -> None:
        self.release()


def ensure_profile_dir(profile_dir: Path) -> None:
    profile_dir.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(profile_dir, 0o700)
    mode = stat.S_IMODE(profile_dir.stat().st_mode)
    if mode != 0o700:
        raise GembridgeError(
            "CONFIG_ERROR",
            f"profile dir {profile_dir} has mode {oct(mode)}, expected 0o700",
            f"chmod 700 {profile_dir}",
        )


def _slot_lock_path(profile_dir: Path, slot_index: int) -> Path:
    return profile_dir / f".slot-{slot_index}.lock"


def try_acquire_slot(profile_dir: Path, max_concurrency: int) -> SlotLease | None:
    ensure_profile_dir(profile_dir)
    for idx in range(max_concurrency):
        lock = FileLock(str(_slot_lock_path(profile_dir, idx)), timeout=0)
        try:
            lock.acquire()
            return SlotLease(profile_dir, idx, lock)
        except Timeout:
            continue
    return None


def acquire_slot(profile_dir: Path, max_concurrency: int, wait_s: float) -> SlotLease:
    deadline = time.monotonic() + max(wait_s, 0.0)
    while True:
        lease = try_acquire_slot(profile_dir, max_concurrency)
        if lease is not None:
            return lease
        if time.monotonic() >= deadline:
            raise GembridgeError(
                "PROFILE_BUSY",
                f"all {max_concurrency} concurrency slots for {profile_dir.name} are busy",
                "wait for active requests to finish or add another profile",
            )
        time.sleep(0.02)


@contextlib.contextmanager
def acquire_all_slots(profile_dir: Path, max_concurrency: int, wait_s: float) -> Iterator[None]:
    ensure_profile_dir(profile_dir)
    acquired: list[FileLock] = []
    deadline = time.monotonic() + max(wait_s, 0.0)
    try:
        for idx in range(max_concurrency):
            remaining = max(0.0, deadline - time.monotonic())
            lock = FileLock(str(_slot_lock_path(profile_dir, idx)), timeout=remaining)
            try:
                lock.acquire()
            except Timeout as exc:
                raise GembridgeError(
                    "PROFILE_BUSY",
                    f"profile {profile_dir.name} has active requests; cannot acquire exclusive login lock",
                    "wait for active requests to finish before running login",
                ) from exc
            acquired.append(lock)
        yield
    finally:
        for lock in reversed(acquired):
            with contextlib.suppress(Exception):
                lock.release()


def active_slot_count(profile_dir: Path, max_concurrency: int) -> int:
    if not profile_dir.exists():
        return 0
    busy = 0
    for idx in range(max_concurrency):
        lock = FileLock(str(_slot_lock_path(profile_dir, idx)), timeout=0)
        try:
            lock.acquire()
        except Timeout:
            busy += 1
        else:
            lock.release()
    return busy


@contextlib.contextmanager
def browser_lock(profile_dir: Path, wait_s: float = 30.0) -> Iterator[FileLock]:
    ensure_profile_dir(profile_dir)
    lock = FileLock(str(profile_dir / ".browser.lock"), timeout=wait_s)
    try:
        lock.acquire()
    except Timeout as exc:
        raise GembridgeError(
            "PROFILE_BUSY",
            f"timed out waiting for browser lock on {profile_dir.name}",
            "retry shortly",
        ) from exc
    try:
        yield lock
    finally:
        with contextlib.suppress(Exception):
            lock.release()


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _browser_meta_path(profile_dir: Path) -> Path:
    return profile_dir / ".browser.json"


def read_browser_metadata(profile_dir: Path) -> BrowserMetadata | None:
    path = _browser_meta_path(profile_dir)
    if not path.exists():
        return None
    try:
        meta = BrowserMetadata.model_validate_json(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        clear_browser_metadata(profile_dir)
        return None
    if not is_pid_alive(meta.pid):
        clear_browser_metadata(profile_dir)
        return None
    return meta


def write_browser_metadata(profile_dir: Path, meta: BrowserMetadata) -> None:
    path = _browser_meta_path(profile_dir)
    path.write_text(meta.model_dump_json(), encoding="utf-8")
    with contextlib.suppress(OSError):
        os.chmod(path, 0o600)


def clear_browser_metadata(profile_dir: Path) -> None:
    with contextlib.suppress(OSError):
        _browser_meta_path(profile_dir).unlink()
```

`src/gembridge/pool.py`:
```python
"""pool.py: profile selection and round-robin concurrency pool."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import NamedTuple

from filelock import FileLock

from .config import Config, ProfileConfig, ProfileType, resolve_profile_dir, state_dir
from .errors import GembridgeError
from .locking import SlotLease, acquire_slot, try_acquire_slot


class AcquiredProfile(NamedTuple):
    name: str
    profile: ProfileConfig
    profile_dir: Path
    lease: SlotLease


def _load_rr_state(path: Path) -> dict[str, int]:
    if not path.exists():
        return {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return {str(k): int(v) for k, v in raw.items() if isinstance(v, int)}
    except (OSError, ValueError, TypeError):
        pass
    return {}


def _save_rr_state(path: Path, state: dict[str, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, indent=2), encoding="utf-8")


def resolve_profile_for_status(
    cfg: Config,
    *,
    profile_name: str | None = None,
    profile_type: ProfileType | None = None,
) -> tuple[str, ProfileConfig, Path]:
    if profile_name and profile_type:
        raise GembridgeError(
            "INVALID_INPUT",
            "--profile and --profile-type are mutually exclusive",
            "pass either --profile <name> or --profile-type free|paid",
        )
    if profile_name:
        if profile_name not in cfg.profiles:
            raise GembridgeError(
                "PROFILE_NOT_FOUND",
                f"profile {profile_name!r} is not configured",
                "run `gembridge profile list` or `gembridge profile add`",
            )
        p = cfg.profiles[profile_name]
        return profile_name, p, resolve_profile_dir(profile_name, p)
    if profile_type:
        candidates = [(n, p) for n, p in cfg.profiles.items() if p.enabled and p.type == profile_type]
        if not candidates:
            raise GembridgeError(
                "NO_PROFILE_AVAILABLE",
                f"no enabled profile of type {profile_type!r} is configured",
                f"add one with `gembridge profile add <name> --type {profile_type}`",
            )
        n, p = candidates[0]
        return n, p, resolve_profile_dir(n, p)
    if not cfg.default_profile or cfg.default_profile not in cfg.profiles:
        raise GembridgeError(
            "CONFIG_ERROR",
            "no default profile configured",
            "run `gembridge profile add <name> --type free|paid --set-default`",
        )
    p = cfg.profiles[cfg.default_profile]
    return cfg.default_profile, p, resolve_profile_dir(cfg.default_profile, p)


def resolve_and_acquire_profile(
    cfg: Config,
    *,
    profile_name: str | None = None,
    profile_type: ProfileType | None = None,
    wait_s: float | None = None,
) -> AcquiredProfile:
    if profile_name and profile_type:
        raise GembridgeError(
            "INVALID_INPUT",
            "--profile and --profile-type are mutually exclusive",
            "pass either --profile <name> or --profile-type free|paid",
        )
    effective_wait = wait_s if wait_s is not None else float(cfg.limits.lock_wait_s)

    if profile_name or not profile_type:
        name, prof, pdir = resolve_profile_for_status(cfg, profile_name=profile_name)
        if not prof.enabled:
            raise GembridgeError(
                "CONFIG_ERROR",
                f"profile {name!r} is disabled",
                "enable it in config.toml or choose another profile",
            )
        lease = acquire_slot(pdir, prof.max_concurrency, effective_wait)
        return AcquiredProfile(name=name, profile=prof, profile_dir=pdir, lease=lease)

    candidates = [(n, p, resolve_profile_dir(n, p)) for n, p in cfg.profiles.items() if p.enabled and p.type == profile_type]
    if not candidates:
        raise GembridgeError(
            "NO_PROFILE_AVAILABLE",
            f"no enabled profile of type {profile_type!r} is configured",
            f"add one with `gembridge profile add <name> --type {profile_type}`",
        )

    sdir = state_dir()
    sdir.mkdir(parents=True, exist_ok=True)
    rr_path = sdir / "rr_state.json"
    rr_lock = FileLock(str(sdir / ".rr.lock"), timeout=10.0)
    deadline = time.monotonic() + max(effective_wait, 0.0)

    while True:
        with rr_lock:
            state = _load_rr_state(rr_path)
            cursor = state.get(profile_type, 0) % len(candidates)
            for offset in range(len(candidates)):
                idx = (cursor + offset) % len(candidates)
                name, prof, pdir = candidates[idx]
                lease = try_acquire_slot(pdir, prof.max_concurrency)
                if lease is not None:
                    state[profile_type] = (idx + 1) % len(candidates)
                    _save_rr_state(rr_path, state)
                    return AcquiredProfile(name=name, profile=prof, profile_dir=pdir, lease=lease)
        if time.monotonic() >= deadline:
            raise GembridgeError(
                "PROFILE_BUSY",
                f"all enabled {profile_type!r} profiles are at max concurrency",
                "wait for active requests to finish or add another profile of this type",
            )
        time.sleep(0.03)
```

- [ ] **Step 4: Run tests to verify pass**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv run pytest tests/unit/test_locking.py tests/unit/test_pool.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
cd /home/bs/projects/personal/gembridge-cli
git add src/gembridge/locking.py src/gembridge/pool.py tests/unit/test_locking.py tests/unit/test_pool.py
git commit -m "feat: add per-profile slot locking and round-robin pool selection"
```

---

### Task 6: Selectors, Playwright Backend & Headed Login (`selectors.py`, `backend.py`, `login.py`)

**Files:**
- Create: `src/gembridge/selectors.py`, `src/gembridge/backend.py`, `src/gembridge/login.py`
- Test: `tests/unit/test_backend.py`, `tests/unit/test_login.py`

**Interfaces:**
- Consumes (`errors.py`, `config.py`, `locking.py`): `GembridgeError`, `Config`, `SelectorsConfig`, `BrowserMetadata`, `acquire_all_slots`, `active_slot_count`, `browser_lock`, `clear_browser_metadata`, `read_browser_metadata`, `write_browser_metadata`
- Produces (`src/gembridge/selectors.py`):
  - `class SelectorSet` + `build_selectors(overrides: SelectorsConfig) -> SelectorSet`
- Produces (`src/gembridge/backend.py`):
  - `class StreamChunk(NamedTuple)`: `delta: str`, `full_text: str`
  - `class AskResponse(NamedTuple)`: `response: str`, `model: str | None`, `chat_url: str`
  - `class GeminiBackend(ABC)`: `ask(...)`, `probe_auth(...) -> bool`, `close_profile_browser(profile_dir: Path) -> None`
  - `build_chromium_args(proxy_url: str, extra_args: list[str], remote_debugging_port: int | None = None) -> list[str]`
  - `patch_webrtc_preferences(profile_dir: Path) -> Path`
  - `WEBRTC_DISABLE_INIT_SCRIPT: str`
  - `class PlaywrightBackend(GeminiBackend)`
  - `class FakeBackend(GeminiBackend)`
- Produces (`src/gembridge/login.py`):
  - `run_login(profile_name: str, profile_dir: Path, *, proxy_url: str, timezone: str, max_concurrency: int, timeout_s: float, browser_binary: str = "", extra_args: list[str] | None = None, backend: GeminiBackend | None = None) -> bool`

- [ ] **Step 1: Write failing tests in `tests/unit/test_backend.py` and `tests/unit/test_login.py`**

`tests/unit/test_backend.py`:
```python
import asyncio
import json

import pytest

from gembridge.backend import (
    WEBRTC_DISABLE_INIT_SCRIPT,
    FakeBackend,
    build_chromium_args,
    patch_webrtc_preferences,
)
from gembridge.config import SelectorsConfig
from gembridge.errors import GembridgeError
from gembridge.selectors import build_selectors


def test_chromium_args_include_proxy_and_webrtc_disable():
    args = build_chromium_args("socks5://localhost:20170", ["--lang=en-US"], remote_debugging_port=0)
    assert "--proxy-server=socks5://localhost:20170" in args
    assert "--force-webrtc-ip-handling-policy=disable_non_proxied_udp" in args
    assert "--enforce-webrtc-ip-permission-check" in args
    assert "--remote-debugging-port=0" in args
    assert "--remote-debugging-address=127.0.0.1" in args
    assert "--lang=en-US" in args
    assert "RTCPeerConnection" in WEBRTC_DISABLE_INIT_SCRIPT


def test_patch_webrtc_preferences_preserves_existing_keys(tmp_path):
    prefs_path = tmp_path / "Default" / "Preferences"
    prefs_path.parent.mkdir(parents=True)
    prefs_path.write_text(json.dumps({"browser": {"show_home_button": True}}), encoding="utf-8")

    out = patch_webrtc_preferences(tmp_path)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["browser"]["show_home_button"] is True
    assert data["webrtc"]["ip_handling_policy"] == "disable_non_proxied_udp"
    assert data["webrtc"]["multiple_routes_enabled"] is False
    assert data["webrtc"]["nonproxied_udp_enabled"] is False


def test_selectors_prepend_user_overrides():
    sel = build_selectors(SelectorsConfig(composer=["div.custom-composer"]))
    assert sel.composer[0] == "div.custom-composer"
    assert len(sel.composer) > 1


def test_fake_backend_streaming_and_error():
    fb = FakeBackend(chunks=["Hello ", "world!"])
    seen: list[str] = []
    res = asyncio.run(
        fb.ask(
            prompt="hi",
            profile_dir=None,  # type: ignore[arg-type]
            proxy_url="socks5://localhost:20170",
            timezone="America/New_York",
            model=None,
            chat_url=None,
            timeout_s=10,
            poll_interval_ms=10,
            settle_ms=10,
            headed=False,
            max_concurrency=3,
            on_delta=lambda d: seen.append(d),
        )
    )
    assert seen == ["Hello ", "world!"]
    assert res.response == "Hello world!"
    assert res.model is None

    fb_err = FakeBackend(chunks=["part1"], fail_after_chunks=GembridgeError("RESPONSE_TIMEOUT", "timed out", "retry"))
    with pytest.raises(GembridgeError) as exc_info:
        asyncio.run(
            fb_err.ask(
                prompt="hi",
                profile_dir=None,  # type: ignore[arg-type]
                proxy_url="socks5://localhost:20170",
                timezone="America/New_York",
                model="Gemini 4 Neon",
                chat_url=None,
                timeout_s=10,
                poll_interval_ms=10,
                settle_ms=10,
                headed=False,
                max_concurrency=3,
                on_delta=lambda _: None,
            )
        )
    assert exc_info.value.code == "RESPONSE_TIMEOUT"
```

`tests/unit/test_login.py`:
```python
import pytest

from gembridge.backend import FakeBackend
from gembridge.errors import GembridgeError
from gembridge.login import run_login


def test_login_succeeds_when_authenticated(tmp_path):
    fb = FakeBackend(authenticated=True)
    ok = run_login(
        "personal",
        tmp_path / "prof",
        proxy_url="socks5://localhost:20170",
        timezone="America/New_York",
        max_concurrency=3,
        timeout_s=10.0,
        backend=fb,
    )
    assert ok is True
    assert fb.closed_browser_calls == 1


def test_login_raises_if_probe_still_unauthenticated(tmp_path):
    fb = FakeBackend(authenticated=False)
    with pytest.raises(GembridgeError) as exc_info:
        run_login(
            "personal",
            tmp_path / "prof",
            proxy_url="socks5://localhost:20170",
            timezone="America/New_York",
            max_concurrency=3,
            timeout_s=10.0,
            backend=fb,
        )
    assert exc_info.value.code == "LOGIN_REQUIRED"
    assert exc_info.value.exit_code == 3
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv run pytest tests/unit/test_backend.py tests/unit/test_login.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `src/gembridge/selectors.py`, `src/gembridge/backend.py`, and `src/gembridge/login.py`**

`src/gembridge/selectors.py`:
```python
"""selectors.py: ordered fallback CSS/ARIA selectors for gemini.google.com."""

from __future__ import annotations

from dataclasses import dataclass

from .config import SelectorsConfig


@dataclass(frozen=True)
class SelectorSet:
    composer: tuple[str, ...]
    send_button: tuple[str, ...]
    model_picker_button: tuple[str, ...]
    model_option: tuple[str, ...]
    response_container: tuple[str, ...]
    stop_button: tuple[str, ...]
    sign_in_indicator: tuple[str, ...]
    verification_indicator: tuple[str, ...]


_DEFAULTS = SelectorSet(
    composer=(
        'rich-textarea div[contenteditable="true"]',
        'div[contenteditable="true"][role="textbox"]',
        'textarea[aria-label*="Enter a prompt"]',
    ),
    send_button=(
        'button[aria-label*="Send message"]',
        'button[aria-label*="Send"]',
        'button[data-test-id="send-button"]',
    ),
    model_picker_button=(
        'button[data-test-id="bard-mode-menu-button"]',
        'button[aria-label*="model"]',
        'bard-mode-switcher button',
    ),
    model_option=(
        '[role="menuitemradio"]',
        '[role="menuitem"]',
        'mat-option',
    ),
    response_container=(
        "model-response message-content",
        "message-content.model-response-text",
        'div[data-test-id="model-response"]',
    ),
    stop_button=(
        'button[aria-label*="Stop response"]',
        'button[aria-label*="Stop generating"]',
        'button[data-test-id="stop-button"]',
    ),
    sign_in_indicator=(
        'a[aria-label*="Sign in"]',
        'a[href*="accounts.google.com/ServiceLogin"]',
        'button:has-text("Sign in")',
    ),
    verification_indicator=(
        'iframe[src*="recaptcha"]',
        'iframe[title*="reCAPTCHA"]',
        'text="Verify it\'s you"',
        'text="unusual traffic"',
    ),
)


def build_selectors(overrides: SelectorsConfig | None = None) -> SelectorSet:
    if overrides is None:
        return _DEFAULTS
    return SelectorSet(
        composer=(*overrides.composer, *_DEFAULTS.composer),
        send_button=(*overrides.send_button, *_DEFAULTS.send_button),
        model_picker_button=(*overrides.model_picker_button, *_DEFAULTS.model_picker_button),
        model_option=(*overrides.model_option, *_DEFAULTS.model_option),
        response_container=(*overrides.response_container, *_DEFAULTS.response_container),
        stop_button=(*overrides.stop_button, *_DEFAULTS.stop_button),
        sign_in_indicator=(*overrides.sign_in_indicator, *_DEFAULTS.sign_in_indicator),
        verification_indicator=(*overrides.verification_indicator, *_DEFAULTS.verification_indicator),
    )
```

`src/gembridge/backend.py`:
```python
"""backend.py: GeminiBackend ABC, PlaywrightBackend (CDP multi-tab + WebRTC/TZ hardening), and FakeBackend."""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import signal
import subprocess
import time
import urllib.request
from abc import ABC, abstractmethod
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

from .config import SelectorsConfig
from .errors import GembridgeError
from .locking import (
    BrowserMetadata,
    active_slot_count,
    browser_lock,
    clear_browser_metadata,
    read_browser_metadata,
    write_browser_metadata,
)
from .selectors import SelectorSet, build_selectors

GEMINI_APP_URL = "https://gemini.google.com/app"

WEBRTC_DISABLE_INIT_SCRIPT = """
(() => {
  const blocked = function() {
    throw new DOMException("WebRTC is disabled by gembridge", "NotSupportedError");
  };
  try {
    Object.defineProperty(window, "RTCPeerConnection", { value: blocked, writable: false });
    Object.defineProperty(window, "webkitRTCPeerConnection", { value: blocked, writable: false });
  } catch (_) {}
})();
"""

BASE_LAUNCH_ARGS = [
    "--password-store=basic",
    "--no-first-run",
    "--no-default-browser-check",
    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
    "--enforce-webrtc-ip-permission-check",
]


class AskResponse(NamedTuple):
    response: str
    model: str | None
    chat_url: str


def build_chromium_args(
    proxy_url: str,
    extra_args: list[str] | None = None,
    remote_debugging_port: int | None = None,
) -> list[str]:
    args = [f"--proxy-server={proxy_url}", *BASE_LAUNCH_ARGS]
    if remote_debugging_port is not None:
        args.extend(["--remote-debugging-address=127.0.0.1", f"--remote-debugging-port={remote_debugging_port}"])
    if extra_args:
        args.extend(extra_args)
    return args


def patch_webrtc_preferences(profile_dir: Path) -> Path:
    prefs_path = profile_dir / "Default" / "Preferences"
    prefs_path.parent.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {}
    if prefs_path.exists():
        with contextlib.suppress(OSError, ValueError):
            loaded = json.loads(prefs_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
    webrtc = data.get("webrtc") if isinstance(data.get("webrtc"), dict) else {}
    webrtc["ip_handling_policy"] = "disable_non_proxied_udp"
    webrtc["multiple_routes_enabled"] = False
    webrtc["nonproxied_udp_enabled"] = False
    data["webrtc"] = webrtc
    prefs_path.write_text(json.dumps(data), encoding="utf-8")
    return prefs_path


class GeminiBackend(ABC):
    @abstractmethod
    async def ask(
        self,
        *,
        prompt: str,
        profile_dir: Path,
        proxy_url: str,
        timezone: str,
        model: str | None,
        chat_url: str | None,
        timeout_s: float,
        poll_interval_ms: int,
        settle_ms: int,
        headed: bool,
        max_concurrency: int,
        browser_binary: str = "",
        extra_args: list[str] | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> AskResponse: ...

    @abstractmethod
    async def probe_auth(
        self,
        *,
        profile_dir: Path,
        proxy_url: str,
        timezone: str,
        max_concurrency: int,
        browser_binary: str = "",
        extra_args: list[str] | None = None,
    ) -> bool: ...

    @abstractmethod
    async def headed_login(
        self,
        *,
        profile_dir: Path,
        proxy_url: str,
        timezone: str,
        timeout_s: float,
        browser_binary: str = "",
        extra_args: list[str] | None = None,
    ) -> None: ...

    @abstractmethod
    def close_profile_browser(self, profile_dir: Path) -> None: ...


class FakeBackend(GeminiBackend):
    """Offline deterministic backend for unit and integration tests."""

    def __init__(
        self,
        *,
        chunks: list[str] | None = None,
        chat_url: str = "https://gemini.google.com/app/fake123",
        authenticated: bool = True,
        fail_after_chunks: GembridgeError | None = None,
        fail_before_stream: GembridgeError | None = None,
    ) -> None:
        self.chunks = chunks if chunks is not None else ["Test response."]
        self.chat_url = chat_url
        self.authenticated = authenticated
        self.fail_after_chunks = fail_after_chunks
        self.fail_before_stream = fail_before_stream
        self.closed_browser_calls = 0
        self.calls: list[dict[str, Any]] = []

    async def ask(
        self,
        *,
        prompt: str,
        profile_dir: Path,
        proxy_url: str,
        timezone: str,
        model: str | None,
        chat_url: str | None,
        timeout_s: float,
        poll_interval_ms: int,
        settle_ms: int,
        headed: bool,
        max_concurrency: int,
        browser_binary: str = "",
        extra_args: list[str] | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> AskResponse:
        self.calls.append({"prompt": prompt, "model": model, "proxy_url": proxy_url, "timezone": timezone})
        if self.fail_before_stream is not None:
            raise self.fail_before_stream
        if not self.authenticated:
            raise GembridgeError("LOGIN_REQUIRED", "session is not authenticated", "run `gembridge login`")
        full: list[str] = []
        for chunk in self.chunks:
            full.append(chunk)
            if on_delta is not None:
                on_delta(chunk)
        if self.fail_after_chunks is not None:
            raise self.fail_after_chunks
        return AskResponse(response="".join(full), model=model, chat_url=chat_url or self.chat_url)

    async def probe_auth(
        self,
        *,
        profile_dir: Path,
        proxy_url: str,
        timezone: str,
        max_concurrency: int,
        browser_binary: str = "",
        extra_args: list[str] | None = None,
    ) -> bool:
        return self.authenticated

    async def headed_login(
        self,
        *,
        profile_dir: Path,
        proxy_url: str,
        timezone: str,
        timeout_s: float,
        browser_binary: str = "",
        extra_args: list[str] | None = None,
    ) -> None:
        return None

    def close_profile_browser(self, profile_dir: Path) -> None:
        self.closed_browser_calls += 1


class PlaywrightBackend(GeminiBackend):
    """Real Playwright Chromium backend with CDP multi-tab sharing and hardening."""

    def __init__(self, selector_overrides: SelectorsConfig | None = None) -> None:
        self.selectors: SelectorSet = build_selectors(selector_overrides)

    def close_profile_browser(self, profile_dir: Path) -> None:
        with browser_lock(profile_dir):
            meta = read_browser_metadata(profile_dir)
            if meta is not None:
                with contextlib.suppress(ProcessLookupError, OSError):
                    os.kill(meta.pid, signal.SIGTERM)
                clear_browser_metadata(profile_dir)

    def _spawn_cdp_browser(
        self,
        profile_dir: Path,
        *,
        proxy_url: str,
        timezone: str,
        headed: bool,
        browser_binary: str,
        extra_args: list[str] | None,
    ) -> BrowserMetadata:
        from playwright.sync_api import sync_playwright

        patch_webrtc_preferences(profile_dir)
        exe = browser_binary
        if not exe:
            with sync_playwright() as p:
                exe = p.chromium.executable_path
        args = build_chromium_args(proxy_url, extra_args, remote_debugging_port=0)
        if not headed:
            args.append("--headless=new")
        args.append(f"--user-data-dir={profile_dir}")
        env = dict(os.environ)
        env["TZ"] = timezone

        proc = subprocess.Popen(
            [exe, *args],
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        ws_url = ""
        devtools_file = profile_dir / "DevToolsActivePort"
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise GembridgeError(
                    "BROWSER_LAUNCH_FAILED",
                    f"Chromium exited immediately with code {proc.returncode}",
                    "check Chromium binary and profile permissions",
                )
            if devtools_file.exists():
                lines = devtools_file.read_text(encoding="utf-8").splitlines()
                if len(lines) >= 1 and lines[0].isdigit():
                    port = int(lines[0])
                    try:
                        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=1.0) as resp:
                            info = json.loads(resp.read().decode("utf-8"))
                            ws_url = str(info.get("webSocketDebuggerUrl") or "")
                            if ws_url:
                                break
                    except Exception:
                        pass
            time.sleep(0.1)
        if not ws_url:
            with contextlib.suppress(OSError):
                proc.terminate()
            raise GembridgeError(
                "BROWSER_LAUNCH_FAILED",
                "timed out waiting for Chromium CDP endpoint",
                "verify Playwright Chromium is installed (`playwright install chromium`)",
            )
        meta = BrowserMetadata(pid=proc.pid, ws_url=ws_url, proxy_url=proxy_url, timezone=timezone)
        write_browser_metadata(profile_dir, meta)
        return meta

    def _ensure_browser(
        self,
        profile_dir: Path,
        *,
        proxy_url: str,
        timezone: str,
        headed: bool,
        browser_binary: str,
        extra_args: list[str] | None,
    ) -> BrowserMetadata:
        with browser_lock(profile_dir):
            meta = read_browser_metadata(profile_dir)
            if meta is not None and meta.proxy_url == proxy_url and meta.timezone == timezone:
                return meta
            if meta is not None:
                with contextlib.suppress(OSError):
                    os.kill(meta.pid, signal.SIGTERM)
                clear_browser_metadata(profile_dir)
            return self._spawn_cdp_browser(
                profile_dir,
                proxy_url=proxy_url,
                timezone=timezone,
                headed=headed,
                browser_binary=browser_binary,
                extra_args=extra_args,
            )

    def _maybe_shutdown_idle_browser(self, profile_dir: Path, max_concurrency: int) -> None:
        with browser_lock(profile_dir):
            if active_slot_count(profile_dir, max_concurrency) == 0:
                meta = read_browser_metadata(profile_dir)
                if meta is not None:
                    with contextlib.suppress(OSError):
                        os.kill(meta.pid, signal.SIGTERM)
                    clear_browser_metadata(profile_dir)

    async def _first_visible(self, page: Any, selectors: tuple[str, ...], timeout_ms: int = 3000) -> Any | None:
        for sel in selectors:
            loc = page.locator(sel).first
            try:
                if await loc.is_visible(timeout=timeout_ms):
                    return loc
            except Exception:
                continue
        return None

    async def _prepare_page(self, browser: Any, timezone: str) -> Any:
        ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
        page = await ctx.new_page()
        await page.add_init_script(WEBRTC_DISABLE_INIT_SCRIPT)
        cdp = await ctx.new_cdp_session(page)
        await cdp.send("Emulation.setTimezoneOverride", {"timezoneId": timezone})
        return page

    async def _check_page_state(self, page: Any) -> None:
        if await self._first_visible(page, self.selectors.verification_indicator, timeout_ms=1000) is not None:
            raise GembridgeError(
                "VERIFICATION_REQUIRED",
                "Gemini requested human verification",
                "run `gembridge login --profile <name>` to complete verification in a visible browser",
            )
        if await self._first_visible(page, self.selectors.sign_in_indicator, timeout_ms=1000) is not None:
            raise GembridgeError(
                "LOGIN_REQUIRED",
                "Gemini session is not logged in",
                "run `gembridge login --profile <name>`",
            )

    async def _select_model(self, page: Any, model: str) -> None:
        btn = await self._first_visible(page, self.selectors.model_picker_button, timeout_ms=5000)
        if btn is None:
            raise GembridgeError("UI_SELECTOR_FAILED", "could not locate Gemini model picker", "check selectors config")
        await btn.click()
        target = model.strip().lower()
        visible_labels: list[str] = []
        for sel in self.selectors.model_option:
            items = page.locator(sel)
            count = await items.count()
            for i in range(count):
                item = items.nth(i)
                text = (await item.inner_text()).strip()
                if text:
                    visible_labels.append(text.splitlines()[0].strip())
                if target in text.lower():
                    await item.click()
                    return
        raise GembridgeError(
            "MODEL_NOT_FOUND",
            f"model {model!r} not found (available: {visible_labels})",
            "pass a valid --model or omit to use Gemini's default",
        )

    async def ask(
        self,
        *,
        prompt: str,
        profile_dir: Path,
        proxy_url: str,
        timezone: str,
        model: str | None,
        chat_url: str | None,
        timeout_s: float,
        poll_interval_ms: int,
        settle_ms: int,
        headed: bool,
        max_concurrency: int,
        browser_binary: str = "",
        extra_args: list[str] | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> AskResponse:
        from playwright.async_api import async_playwright

        meta = self._ensure_browser(
            profile_dir,
            proxy_url=proxy_url,
            timezone=timezone,
            headed=headed,
            browser_binary=browser_binary,
            extra_args=extra_args,
        )
        page = None
        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(meta.ws_url)
            try:
                page = await self._prepare_page(browser, timezone)
                await page.goto(chat_url or GEMINI_APP_URL, wait_until="domcontentloaded", timeout=30000)
                await self._check_page_state(page)

                composer = await self._first_visible(page, self.selectors.composer, timeout_ms=10000)
                if composer is None:
                    await self._check_page_state(page)
                    raise GembridgeError("UI_SELECTOR_FAILED", "prompt composer not found", "verify session with `gembridge status`")

                if model is not None:
                    await self._select_model(page, model)

                before_count = 0
                for sel in self.selectors.response_container:
                    before_count = max(before_count, await page.locator(sel).count())

                await composer.click()
                await composer.fill(prompt)
                send_btn = await self._first_visible(page, self.selectors.send_button, timeout_ms=3000)
                if send_btn is not None:
                    await send_btn.click()
                else:
                    await composer.press("Enter")

                deadline = time.monotonic() + timeout_s
                emitted = ""
                last_change = time.monotonic()
                saw_response = False

                while time.monotonic() < deadline:
                    current_text = ""
                    for sel in self.selectors.response_container:
                        loc = page.locator(sel)
                        cnt = await loc.count()
                        if cnt > before_count:
                            current_text = await loc.nth(cnt - 1).inner_text()
                            saw_response = True
                            break
                    if len(current_text) > len(emitted):
                        delta = current_text[len(emitted) :]
                        emitted = current_text
                        last_change = time.monotonic()
                        if on_delta is not None:
                            on_delta(delta)

                    generating = await self._first_visible(page, self.selectors.stop_button, timeout_ms=150) is not None
                    if saw_response and not generating and (time.monotonic() - last_change) * 1000 >= settle_ms:
                        return AskResponse(response=emitted.strip(), model=model, chat_url=page.url)
                    await asyncio.sleep(poll_interval_ms / 1000.0)

                raise GembridgeError("RESPONSE_TIMEOUT", f"Gemini response timed out after {timeout_s}s", "increase --timeout")
            finally:
                if page is not None:
                    with contextlib.suppress(Exception):
                        await page.close()
                with contextlib.suppress(Exception):
                    await browser.close()
                self._maybe_shutdown_idle_browser(profile_dir, max_concurrency)

    async def probe_auth(
        self,
        *,
        profile_dir: Path,
        proxy_url: str,
        timezone: str,
        max_concurrency: int,
        browser_binary: str = "",
        extra_args: list[str] | None = None,
    ) -> bool:
        from playwright.async_api import async_playwright

        meta = self._ensure_browser(
            profile_dir,
            proxy_url=proxy_url,
            timezone=timezone,
            headed=False,
            browser_binary=browser_binary,
            extra_args=extra_args,
        )
        page = None
        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(meta.ws_url)
            try:
                page = await self._prepare_page(browser, timezone)
                await page.goto(GEMINI_APP_URL, wait_until="domcontentloaded", timeout=30000)
                if await self._first_visible(page, self.selectors.sign_in_indicator, timeout_ms=1500) is not None:
                    return False
                return await self._first_visible(page, self.selectors.composer, timeout_ms=5000) is not None
            finally:
                if page is not None:
                    with contextlib.suppress(Exception):
                        await page.close()
                with contextlib.suppress(Exception):
                    await browser.close()
                self._maybe_shutdown_idle_browser(profile_dir, max_concurrency)

    async def headed_login(
        self,
        *,
        profile_dir: Path,
        proxy_url: str,
        timezone: str,
        timeout_s: float,
        browser_binary: str = "",
        extra_args: list[str] | None = None,
    ) -> None:
        from playwright.async_api import async_playwright

        patch_webrtc_preferences(profile_dir)
        env = dict(os.environ)
        env["TZ"] = timezone
        launch_kwargs: dict[str, Any] = {
            "headless": False,
            "chromium_sandbox": True,
            "ignore_default_args": ["--enable-automation"],
            "args": build_chromium_args(proxy_url, extra_args),
            "env": env,
        }
        if browser_binary:
            launch_kwargs["executable_path"] = browser_binary

        async with async_playwright() as p:
            ctx = await p.chromium.launch_persistent_context(str(profile_dir), **launch_kwargs)
            pages = list(ctx.pages) or [await ctx.new_page()]
            for pg in pages:
                await pg.add_init_script(WEBRTC_DISABLE_INIT_SCRIPT)
                cdp = await ctx.new_cdp_session(pg)
                await cdp.send("Emulation.setTimezoneOverride", {"timezoneId": timezone})
            await pages[0].goto(GEMINI_APP_URL, wait_until="domcontentloaded", timeout=30000)
            try:
                await asyncio.wait_for(
                    asyncio.gather(*[pg.wait_for_event("close", timeout=timeout_s * 1000) for pg in pages]),
                    timeout=timeout_s,
                )
            except TimeoutError as exc:
                raise GembridgeError(
                    "BROWSER_LAUNCH_FAILED",
                    "login browser stayed open past the timeout",
                    "close the browser window after signing in",
                ) from exc
            finally:
                with contextlib.suppress(Exception):
                    await ctx.close()
```

`src/gembridge/login.py`:
```python
"""login.py: exclusive headed login flow + headless auth probe."""

from __future__ import annotations

import asyncio
from pathlib import Path

from .backend import GeminiBackend, PlaywrightBackend
from .errors import GembridgeError
from .locking import acquire_all_slots


def run_login(
    profile_name: str,
    profile_dir: Path,
    *,
    proxy_url: str,
    timezone: str,
    max_concurrency: int,
    timeout_s: float = 600.0,
    browser_binary: str = "",
    extra_args: list[str] | None = None,
    backend: GeminiBackend | None = None,
) -> bool:
    be = backend or PlaywrightBackend()
    with acquire_all_slots(profile_dir, max_concurrency, wait_s=10.0):
        be.close_profile_browser(profile_dir)
        asyncio.run(
            be.headed_login(
                profile_dir=profile_dir,
                proxy_url=proxy_url,
                timezone=timezone,
                timeout_s=timeout_s,
                browser_binary=browser_binary,
                extra_args=extra_args,
            )
        )
        ok = asyncio.run(
            be.probe_auth(
                profile_dir=profile_dir,
                proxy_url=proxy_url,
                timezone=timezone,
                max_concurrency=max_concurrency,
                browser_binary=browser_binary,
                extra_args=extra_args,
            )
        )
        if not ok:
            raise GembridgeError(
                "LOGIN_REQUIRED",
                f"profile {profile_name!r} is still not authenticated after login",
                f"run `gembridge login --profile {profile_name}` and sign in before closing the window",
            )
        return True
```

- [ ] **Step 4: Run tests to verify pass**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv run pytest tests/unit/test_backend.py tests/unit/test_login.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
cd /home/bs/projects/personal/gembridge-cli
git add src/gembridge/selectors.py src/gembridge/backend.py src/gembridge/login.py tests/unit/test_backend.py tests/unit/test_login.py
git commit -m "feat: add selectors, Playwright CDP backend with WebRTC/TZ hardening, and login"
```

---

### Task 7: Ask/Status Runner (`runner.py`) & Output Renderer (`output.py`)

**Files:**
- Create: `src/gembridge/runner.py`, `src/gembridge/output.py`
- Test: `tests/unit/test_runner.py`, `tests/unit/test_output.py`

**Interfaces:**
- Consumes (`errors.py`, `config.py`, `prompt.py`, `proxy.py`, `timezone.py`, `pool.py`, `backend.py`):
  - `GembridgeError`, `EXIT_PARTIAL`, `Config`, `ProfileConfig`, `ProfileType`, `prepare_prompt`, `resolve_proxy_url`, `verify_proxy_running`, `resolve_expected_timezone`, `verify_timezone`, `resolve_and_acquire_profile`, `resolve_profile_for_status`, `active_slot_count`, `GeminiBackend`, `PlaywrightBackend`
- Produces (`src/gembridge/runner.py`):
  - `class AskResult(NamedTuple)`: `response: str`, `model: str | None`, `profile: str`, `profile_type: str`, `chat_url: str`, `repo_path: str | None`, `elapsed_ms: int`, `completed_at: str`
  - `class StatusResult(NamedTuple)`: `profile: str`, `profile_type: str`, `proxy_url: str`, `timezone: str`, `detected_timezone: str`, `authenticated: bool`, `active_slots: int`, `max_concurrency: int`
  - `resolve_model(cli_model: str | None, profile: ProfileConfig, env: Mapping[str, str] | None = None) -> str | None`
  - `execute_ask(...) -> AskResult`
  - `execute_status(...) -> StatusResult`
- Produces (`src/gembridge/output.py`):
  - `resolve_output_format(output: str | None, json_flag: bool, stream: bool, is_tty: bool) -> str`
  - `emit_ask_result(result: AskResult, fmt: str, *, no_color: bool = False, stdout: TextIO | None = None, stderr: TextIO | None = None) -> None`
  - `emit_stream_start(...) -> None`, `emit_stream_delta(...) -> None`, `emit_stream_done(...) -> None`
  - `emit_records(records: list[dict[str, Any]], fmt: str, *, no_color: bool = False, stdout: TextIO | None = None) -> None`
  - `emit_error(err: GembridgeError, *, json_mode: bool, no_color: bool = False, stderr: TextIO | None = None) -> None`

- [ ] **Step 1: Write failing tests in `tests/unit/test_runner.py` and `tests/unit/test_output.py` (including Review Focus #5)**

`tests/unit/test_runner.py`:
```python
import json
import socket
import threading

import httpx
import pytest

from gembridge.backend import FakeBackend
from gembridge.config import Config, ProfileConfig
from gembridge.errors import EXIT_PARTIAL, GembridgeError
from gembridge.runner import execute_ask, resolve_model


def _start_socks5_ok():
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    port = srv.getsockname()[1]
    stop = threading.Event()

    def _run():
        srv.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = srv.accept()
            except TimeoutError:
                continue
            with conn:
                conn.recv(16)
                conn.sendall(b"\x05\x00")
        srv.close()

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return port, t, stop


def test_resolve_model_precedence_and_none():
    prof_with = ProfileConfig(type="paid", default_model="Gemini 4 Neon")
    prof_none = ProfileConfig(type="free", default_model=None)
    assert resolve_model("Custom", prof_with, {"GEMBRIDGE_MODEL": "EnvModel"}) == "Custom"
    assert resolve_model(None, prof_with, {"GEMBRIDGE_MODEL": "EnvModel"}) == "EnvModel"
    assert resolve_model(None, prof_with, {}) == "Gemini 4 Neon"
    assert resolve_model(None, prof_none, {}) is None


def test_execute_ask_streams_and_promotes_partial_error_to_exit_4(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMBRIDGE_STATE_DIR", str(tmp_path / "state"))
    port, t, stop = _start_socks5_ok()
    try:
        cfg = Config(
            default_profile="free-1",
            profiles={"free-1": ProfileConfig(type="free", user_data_dir=str(tmp_path / "p1"))},
        )
        cfg.proxy.url = f"socks5://127.0.0.1:{port}"
        tz_t = httpx.MockTransport(lambda req: httpx.Response(200, json={"ip": "1.2.3.4", "timezone": "America/New_York"}))

        fb_ok = FakeBackend(chunks=["A", "B"])
        deltas: list[str] = []
        res = execute_ask(
            cfg,
            prompt_arg="hello",
            cwd=tmp_path,
            backend=fb_ok,
            geoip_transport=tz_t,
            on_delta=deltas.append,
        )
        assert deltas == ["A", "B"]
        assert res.response == "AB"
        assert fb_ok.calls[0]["model"] is None

        # Review Focus #5: error AFTER >=1 delta -> exit 4
        fb_partial = FakeBackend(
            chunks=["partial-chunk"],
            fail_after_chunks=GembridgeError("RESPONSE_TIMEOUT", "stalled", "retry"),
        )
        with pytest.raises(GembridgeError) as exc_partial:
            execute_ask(
                cfg,
                prompt_arg="hello",
                cwd=tmp_path,
                backend=fb_partial,
                geoip_transport=tz_t,
                on_delta=lambda _: None,
            )
        assert exc_partial.value.exit_code == EXIT_PARTIAL

        # Error BEFORE any delta -> preserve original exit code (1)
        fb_early = FakeBackend(
            chunks=["unused"],
            fail_before_stream=GembridgeError("RESPONSE_TIMEOUT", "stalled", "retry"),
        )
        with pytest.raises(GembridgeError) as exc_early:
            execute_ask(
                cfg,
                prompt_arg="hello",
                cwd=tmp_path,
                backend=fb_early,
                geoip_transport=tz_t,
                on_delta=lambda _: None,
            )
        assert exc_early.value.exit_code == 1
    finally:
        stop.set()
        t.join(timeout=1.0)
```

`tests/unit/test_output.py`:
```python
import io
import json

from gembridge.errors import GembridgeError
from gembridge.output import (
    emit_ask_result,
    emit_error,
    emit_stream_delta,
    emit_stream_done,
    emit_stream_start,
    resolve_output_format,
)
from gembridge.runner import AskResult


def test_output_format_resolution():
    assert resolve_output_format(None, json_flag=False, stream=False, is_tty=True) == "markdown"
    assert resolve_output_format(None, json_flag=False, stream=False, is_tty=False) == "text"
    assert resolve_output_format(None, json_flag=True, stream=False, is_tty=True) == "json"
    assert resolve_output_format(None, json_flag=True, stream=True, is_tty=True) == "jsonl"


def test_emit_json_and_jsonl():
    out = io.StringIO()
    err = io.StringIO()
    res = AskResult(
        response="hi",
        model="Gemini 4 Neon",
        profile="p1",
        profile_type="paid",
        chat_url="https://gemini.google.com/app/1",
        repo_path="/repo",
        elapsed_ms=10,
        completed_at="2026-12-10T00:00:00Z",
    )
    emit_ask_result(res, "json", stdout=out, stderr=err)
    parsed = json.loads(out.getvalue())
    assert parsed["response"] == "hi"
    assert err.getvalue() == ""

    sout = io.StringIO()
    emit_stream_start(model="Gemini 4 Neon", profile="p1", profile_type="paid", repo_path="/repo", fmt="jsonl", stdout=sout)
    emit_stream_delta("hi", seq=1, fmt="jsonl", stdout=sout)
    emit_stream_done(res, fmt="jsonl", stdout=sout)
    lines = [json.loads(line) for line in sout.getvalue().splitlines()]
    assert [line["type"] for line in lines] == ["start", "delta", "done"]


def test_emit_error_json_vs_human():
    err_json = io.StringIO()
    emit_error(GembridgeError("PROXY_UNREACHABLE", "down", "start proxy"), json_mode=True, stderr=err_json)
    assert json.loads(err_json.getvalue())["error"]["code"] == "PROXY_UNREACHABLE"

    err_human = io.StringIO()
    emit_error(GembridgeError("PROXY_UNREACHABLE", "down", "start proxy"), json_mode=False, no_color=True, stderr=err_human)
    assert "down" in err_human.getvalue()
    assert "start proxy" in err_human.getvalue()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv run pytest tests/unit/test_runner.py tests/unit/test_output.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `src/gembridge/runner.py` and `src/gembridge/output.py`**

`src/gembridge/runner.py`:
```python
"""runner.py: end-to-end ask and status orchestration."""

from __future__ import annotations

import asyncio
import datetime
import os
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, NamedTuple, TextIO

import httpx

from .backend import GeminiBackend, PlaywrightBackend
from .config import Config, ProfileConfig, ProfileType
from .errors import EXIT_PARTIAL, GembridgeError
from .locking import active_slot_count
from .pool import resolve_and_acquire_profile, resolve_profile_for_status
from .prompt import prepare_prompt
from .proxy import resolve_proxy_url, verify_proxy_running
from .timezone import resolve_expected_timezone, verify_timezone


class AskResult(NamedTuple):
    response: str
    model: str | None
    profile: str
    profile_type: str
    chat_url: str
    repo_path: str | None
    elapsed_ms: int
    completed_at: str


class StatusResult(NamedTuple):
    profile: str
    profile_type: str
    proxy_url: str
    timezone: str
    detected_timezone: str
    authenticated: bool
    active_slots: int
    max_concurrency: int


def resolve_model(
    cli_model: str | None,
    profile: ProfileConfig,
    env: Mapping[str, str] | None = None,
) -> str | None:
    environ = env if env is not None else os.environ
    for item in (cli_model, environ.get("GEMBRIDGE_MODEL"), profile.default_model):
        if item and item.strip():
            return item.strip()
    return None


def _utc_iso() -> str:
    return datetime.datetime.now(datetime.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def execute_ask(
    cfg: Config,
    *,
    prompt_arg: str | None = None,
    prompt_file: Path | None = None,
    repo_path: Path | None = None,
    no_prefix: bool = False,
    no_input: bool = False,
    profile_name: str | None = None,
    profile_type: ProfileType | None = None,
    cli_model: str | None = None,
    chat_url: str | None = None,
    cli_proxy: str | None = None,
    cli_timezone: str | None = None,
    refresh_timezone: bool = False,
    timeout_s: float | None = None,
    headed: bool = False,
    cwd: Path | None = None,
    stdin: TextIO | None = None,
    backend: GeminiBackend | None = None,
    geoip_transport: httpx.BaseTransport | None = None,
    on_start: Callable[[str | None, str, str, str | None], None] | None = None,
    on_delta: Callable[[str], None] | None = None,
) -> AskResult:
    t0 = time.monotonic()
    prepared = prepare_prompt(
        prompt_arg,
        prompt_file=prompt_file,
        repo_path=repo_path,
        no_prefix=no_prefix,
        no_input=no_input,
        stdin=stdin,
        cwd=cwd,
    )
    acquired = resolve_and_acquire_profile(cfg, profile_name=profile_name, profile_type=profile_type)
    try:
        proxy_url = resolve_proxy_url(cli_proxy, acquired.profile, cfg)
        verify_proxy_running(proxy_url, timeout_s=cfg.proxy.connect_timeout_s)
        expected_tz = resolve_expected_timezone(cli_timezone, acquired.profile, cfg)
        tz_res = verify_timezone(
            proxy_url,
            expected_tz,
            cfg,
            refresh=refresh_timezone,
            transport=geoip_transport,
        )
        model = resolve_model(cli_model, acquired.profile)
        if on_start is not None:
            on_start(model, acquired.name, acquired.profile.type, prepared.repo_path)

        emitted_any = False

        def _delta_wrapper(chunk: str) -> None:
            nonlocal emitted_any
            if chunk:
                emitted_any = True
                if on_delta is not None:
                    on_delta(chunk)

        be = backend or PlaywrightBackend(cfg.selectors)
        try:
            ans = asyncio.run(
                be.ask(
                    prompt=prepared.final_prompt,
                    profile_dir=acquired.profile_dir,
                    proxy_url=proxy_url,
                    timezone=tz_res.active_tz,
                    model=model,
                    chat_url=chat_url,
                    timeout_s=timeout_s if timeout_s is not None else float(cfg.limits.timeout_s),
                    poll_interval_ms=cfg.limits.poll_interval_ms,
                    settle_ms=cfg.limits.settle_ms,
                    headed=headed,
                    max_concurrency=acquired.profile.max_concurrency,
                    browser_binary=acquired.profile.browser_binary,
                    extra_args=acquired.profile.extra_args,
                    on_delta=_delta_wrapper,
                )
            )
        except GembridgeError as exc:
            if emitted_any:
                raise GembridgeError(
                    "PARTIAL_RESPONSE",
                    f"{exc.message} (partial stream emitted)",
                    exc.hint,
                    exit_code=EXIT_PARTIAL,
                ) from exc
            raise

        elapsed_ms = int((time.monotonic() - t0) * 1000)
        return AskResult(
            response=ans.response,
            model=ans.model,
            profile=acquired.name,
            profile_type=acquired.profile.type,
            chat_url=ans.chat_url,
            repo_path=prepared.repo_path,
            elapsed_ms=elapsed_ms,
            completed_at=_utc_iso(),
        )
    finally:
        acquired.lease.release()


def execute_status(
    cfg: Config,
    *,
    profile_name: str | None = None,
    profile_type: ProfileType | None = None,
    cli_proxy: str | None = None,
    cli_timezone: str | None = None,
    refresh_timezone: bool = False,
    backend: GeminiBackend | None = None,
    geoip_transport: httpx.BaseTransport | None = None,
) -> StatusResult:
    name, prof, pdir = resolve_profile_for_status(cfg, profile_name=profile_name, profile_type=profile_type)
    proxy_url = resolve_proxy_url(cli_proxy, prof, cfg)
    verify_proxy_running(proxy_url, timeout_s=cfg.proxy.connect_timeout_s)
    expected_tz = resolve_expected_timezone(cli_timezone, prof, cfg)
    tz_res = verify_timezone(proxy_url, expected_tz, cfg, refresh=refresh_timezone, transport=geoip_transport)
    be = backend or PlaywrightBackend(cfg.selectors)
    auth = asyncio.run(
        be.probe_auth(
            profile_dir=pdir,
            proxy_url=proxy_url,
            timezone=tz_res.active_tz,
            max_concurrency=prof.max_concurrency,
            browser_binary=prof.browser_binary,
            extra_args=prof.extra_args,
        )
    )
    slots = active_slot_count(pdir, prof.max_concurrency)
    return StatusResult(
        profile=name,
        profile_type=prof.type,
        proxy_url=proxy_url,
        timezone=tz_res.active_tz,
        detected_timezone=tz_res.detected_tz,
        authenticated=auth,
        active_slots=slots,
        max_concurrency=prof.max_concurrency,
    )
```

`src/gembridge/output.py`:
```python
"""output.py: human Rich vs machine JSON/JSONL/CSV/TSV output and stderr errors."""

from __future__ import annotations

import csv
import datetime
import io
import json
import sys
from typing import Any, TextIO

from rich.console import Console
from rich.markdown import Markdown
from rich.table import Table

from .errors import GembridgeError
from .runner import AskResult


def resolve_output_format(output: str | None, json_flag: bool, stream: bool, is_tty: bool) -> str:
    if output:
        return output.lower()
    if json_flag:
        return "jsonl" if stream else "json"
    if stream:
        return "text"
    return "markdown" if is_tty else "text"


def _utc_now() -> str:
    return datetime.datetime.now(datetime.UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def emit_stream_start(
    *,
    model: str | None,
    profile: str,
    profile_type: str,
    repo_path: str | None,
    fmt: str,
    stdout: TextIO | None = None,
) -> None:
    out = stdout or sys.stdout
    if fmt == "jsonl":
        payload = {
            "type": "start",
            "model": model,
            "profile": profile,
            "profile_type": profile_type,
            "repo_path": repo_path,
            "started_at": _utc_now(),
        }
        out.write(json.dumps(payload) + "\n")
        out.flush()


def emit_stream_delta(delta: str, *, seq: int, fmt: str, stdout: TextIO | None = None) -> None:
    out = stdout or sys.stdout
    if fmt == "jsonl":
        out.write(json.dumps({"type": "delta", "text": delta, "seq": seq}) + "\n")
    else:
        out.write(delta)
    out.flush()


def emit_stream_done(result: AskResult, *, fmt: str, stdout: TextIO | None = None, stderr: TextIO | None = None) -> None:
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    if fmt == "jsonl":
        payload = {
            "type": "done",
            "response": result.response,
            "model": result.model,
            "profile": result.profile,
            "profile_type": result.profile_type,
            "chat_url": result.chat_url,
            "elapsed_ms": result.elapsed_ms,
            "completed_at": result.completed_at,
        }
        out.write(json.dumps(payload) + "\n")
        out.flush()
    else:
        out.write("\n")
        out.flush()
        if getattr(err, "isatty", lambda: False)():
            err.write(f"[profile={result.profile} model={result.model or 'default'} elapsed={result.elapsed_ms}ms]\n")


def emit_ask_result(
    result: AskResult,
    fmt: str,
    *,
    no_color: bool = False,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> None:
    out = stdout or sys.stdout
    err = stderr or sys.stderr
    if fmt == "json":
        out.write(json.dumps(result._asdict(), indent=2) + "\n")
        return
    if fmt == "markdown" and not no_color:
        Console(file=out, no_color=no_color, highlight=False).print(Markdown(result.response))
    else:
        out.write(result.response.rstrip("\n") + "\n")
    if getattr(err, "isatty", lambda: False)():
        err.write(f"[profile={result.profile} model={result.model or 'default'} chat={result.chat_url} elapsed={result.elapsed_ms}ms]\n")


def emit_records(
    records: list[dict[str, Any]],
    fmt: str,
    *,
    no_color: bool = False,
    stdout: TextIO | None = None,
) -> None:
    out = stdout or sys.stdout
    if fmt == "json":
        out.write(json.dumps(records, indent=2) + "\n")
        return
    if fmt in {"csv", "tsv"}:
        if not records:
            return
        delim = "\t" if fmt == "tsv" else ","
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=list(records[0].keys()), delimiter=delim, lineterminator="\n")
        writer.writeheader()
        writer.writerows(records)
        out.write(buf.getvalue())
        return
    if not records:
        out.write("No items.\n")
        return
    table = Table(show_header=True)
    for col in records[0]:
        table.add_column(str(col).upper())
    for row in records:
        table.add_row(*[str(v) if v is not None else "" for v in row.values()])
    Console(file=out, no_color=no_color).print(table)


def emit_error(
    err: GembridgeError,
    *,
    json_mode: bool,
    no_color: bool = False,
    stderr: TextIO | None = None,
) -> None:
    stream = stderr or sys.stderr
    if json_mode:
        stream.write(json.dumps(err.to_dict()) + "\n")
        return
    if no_color or not getattr(stream, "isatty", lambda: False)():
        stream.write(f"Error [{err.code}]: {err.message}" + (f" (Hint: {err.hint})" if err.hint else "") + "\n")
        return
    console = Console(file=stream, stderr=True, no_color=no_color)
    console.print(f"[bold red]Error [{err.code}]:[/] {err.message}")
    if err.hint:
        console.print(f"[dim]Hint: {err.hint}[/]")
```

- [ ] **Step 4: Run tests to verify pass**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv run pytest tests/unit/test_runner.py tests/unit/test_output.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
cd /home/bs/projects/personal/gembridge-cli
git add src/gembridge/runner.py src/gembridge/output.py tests/unit/test_runner.py tests/unit/test_output.py
git commit -m "feat: add ask/status runner and human/machine output renderer"
```

---

### Task 8: CLI Entrypoint, Agent/Human Help, `doctor`, `schema`, and Completions

**Files:**
- Create: `src/gembridge/cli_help.py`, `src/gembridge/doctor.py`, `src/gembridge/cli.py`
- Test: `tests/unit/test_cli.py`, `tests/unit/test_doctor.py`, `tests/unit/test_surface_subprocess.py`

**Interfaces:**
- Consumes (`errors.py`, `config.py`, `proxy.py`, `timezone.py`, `runner.py`, `login.py`, `output.py`): all domain functions
- Produces (`src/gembridge/cli.py`): `app: typer.Typer`, `main() -> None`
- Produces (`src/gembridge/doctor.py`): `run_doctor(cfg: Config, *, refresh_timezone: bool = False, backend: GeminiBackend | None = None, geoip_transport: httpx.BaseTransport | None = None) -> tuple[bool, list[dict[str, Any]]]`

- [ ] **Step 1: Write `src/gembridge/cli_help.py` supporting plain-text zero-ANSI `-h`/`--help`, colorful Rich `-hc`/`--help-compact`, and `--help-json`**

Ensure `cli_help.py` implements:
- `preprocess_help_args(argv)` handling `-hc`, `--help-compact`, `--help-json`, `--full`, `--compact`, `--concise` before `--`.
- `format_root_full`, `format_group_full`, `format_leaf_full` emitting strict plain-text sections (`NAME:`, `USAGE:`, `WORKFLOWS`, `COMMANDS`, `CONTRACT & GOTCHAS`, `Exit codes:`) with zero ANSI and zero box-drawing chars, each command in its own block, <=120 root lines / <=80 group lines / <=55 leaf lines.
- `format_compact_rich` emitting colorful Rich help (respecting `NO_COLOR`/`TERM=dumb`/`--no-color`) ending with `Tip: pass --help (or -h) for full agent-friendly reference.`
- `format_help_json` emitting valid JSON for root, group, and leaf commands.

- [ ] **Step 2: Write `src/gembridge/doctor.py` and `src/gembridge/cli.py`**

Key contract points in `cli.py`:
- Call `import typer.completion; typer.completion.completion_init()` at the top of `main()` before `app()` (Typer >=0.27 workaround).
- Register every command and subcommand (`ask`, `login`, `status`, `doctor`, `schema`, `profile list`, `profile show`, `profile add`, `profile use`, `profile remove`, `completions show`) with `HelpMeta` / `GroupMeta`.
- `profile remove` with no `NAME` on non-TTY fails fast with `INVALID_INPUT` (exit `2`) and JSON error envelope on `stderr` (passes `verify-cli` check 9).
- Bad subcommands / Click `UsageError` caught in `main()` and emitted as `{"error":{"code":"INVALID_INPUT","message":...,"hint":...}}` on `stderr` with exit `2` (passes `verify-cli` check 6).
- `gembridge doctor` prints `status: ok` or `status: missing` (plus `--json` support).
- `gembridge schema` outputs JSON Schema for `Config`, `AskResult`, `StatusResult`, and `field_discovery`.

- [ ] **Step 3: Write failing tests in `tests/unit/test_cli.py`, `tests/unit/test_doctor.py`, and `tests/unit/test_surface_subprocess.py`**

`tests/unit/test_doctor.py`:
```python
from gembridge.backend import FakeBackend
from gembridge.config import Config, ProfileConfig
from gembridge.doctor import run_doctor


def test_doctor_reports_missing_when_proxy_down(monkeypatch, tmp_path):
    monkeypatch.setenv("GEMBRIDGE_CONFIG_DIR", str(tmp_path / "cfg"))
    cfg = Config(default_profile="p1", profiles={"p1": ProfileConfig(type="free", user_data_dir=str(tmp_path / "p1"))})
    cfg.proxy.url = "socks5://127.0.0.1:1"
    ok, checks = run_doctor(cfg, backend=FakeBackend())
    assert ok is False
    assert any(c["name"] == "proxy" and c["ok"] is False for c in checks)
```

`tests/unit/test_cli.py`:
```python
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
```

`tests/unit/test_surface_subprocess.py`:
```python
import json
import os
import subprocess
import sys


def test_subprocess_help_compact_and_bad_command(tmp_path):
    env = dict(os.environ, GEMBRIDGE_CONFIG_DIR=str(tmp_path), NO_COLOR="1", TERM="dumb")
    p = subprocess.run([sys.executable, "-m", "gembridge", "-hc"], capture_output=True, text=True, env=env)
    assert p.returncode == 0
    assert "Tip: pass --help" in p.stdout

    p_bad = subprocess.run([sys.executable, "-m", "gembridge", "__no_such_cmd__"], capture_output=True, text=True, env=env)
    assert p_bad.returncode == 2
    err = json.loads(p_bad.stderr)
    assert err["error"]["code"] == "INVALID_INPUT"
```

- [ ] **Step 4: Run tests and `verify-cli`**

Run: `cd /home/bs/projects/personal/gembridge-cli && uv run pytest tests/unit/ -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
cd /home/bs/projects/personal/gembridge-cli
git add src/gembridge/cli_help.py src/gembridge/doctor.py src/gembridge/cli.py tests/unit/test_cli.py tests/unit/test_doctor.py tests/unit/test_surface_subprocess.py
git commit -m "feat: add CLI commands, compact/full help, doctor, schema, and completions"
```

---

### Task 9: Docs, Install/Uninstall Scripts, Full Verification & GitHub Repo Creation

**Files:**
- Create/Update: `Makefile`, `README.md`, `AGENTS.md`, `install.sh`, `uninstall.sh`, `.gitignore`

- [ ] **Step 1: Update `Makefile`, `README.md`, `AGENTS.md`, `install.sh`, `uninstall.sh`, and `.gitignore`**

Ensure:
- `AGENTS.md` records `Primary audience: Humans — colorful Rich compact help and readable responses by default, with --json/--help-json for agents.` and includes `## CLI Help Contract`.
- `install.sh` runs `uv tool install --editable .`, drops bash/zsh/fish completions, and performs guarded `cli-hub register`. `uninstall.sh` reverses all of them.
- `.gitignore` excludes `.venv/`, `__pycache__/`, `.pytest_cache/`, `.coverage`, `*.egg-info/`.

- [ ] **Step 2: Run full verification suite**

```bash
cd /home/bs/projects/personal/gembridge-cli
uv sync -q
uv run ruff check .
uv run mypy src/
uv run pytest --cov=gembridge --cov-report=term-missing --cov-fail-under=75 tests
tmp=$(mktemp -d) && GEMBRIDGE_CONFIG_DIR=$tmp ./scripts/verify-cli .venv/bin/gembridge "profile list" "profile remove demo" ; rc=$? ; rm -rf "$tmp" ; exit $rc
```
Expected: all checks PASS (0 failures), coverage >= 75%, `verify-cli` 0 failures.

- [ ] **Step 3: Test `install.sh` -> `gembridge doctor` -> `uninstall.sh` -> `install.sh` (re-install)**

```bash
cd /home/bs/projects/personal/gembridge-cli
bash install.sh
gembridge --version
bash uninstall.sh
```

- [ ] **Step 4: Commit all changes and run `gitleaks` check**

```bash
cd /home/bs/projects/personal/gembridge-cli
git add -A
git commit -m "docs: add README, AGENTS, Makefile, and install/uninstall scripts"
gitleaks detect --source . --no-git || true
```

- [ ] **Step 5: Create public GitHub repo in `ynsr` org and push**

```bash
cd /home/bs/projects/personal/gembridge-cli
gh repo create ynsr/gembridge-cli --public --source=. --remote=origin --push
```
Expected: `https://github.com/ynsr/gembridge-cli` created and `main` pushed.
