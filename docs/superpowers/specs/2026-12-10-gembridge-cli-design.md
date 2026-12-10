# `gembridge-cli` Design Specification

**Date:** 2026-12-10
**Repository:** `ynsr/gembridge-cli` (public GitHub repository)
**CLI Binary:** `gembridge`
**Stack:** Python project tier (`typer`, `rich`, `pydantic`, `platformdirs`, `httpx`, `socksio`, `filelock`, `tomli-w`, `playwright`)

---

## 1. Overview & Scope

`gembridge` is a human-first, agent-capable CLI tool that sends prompts to `gemini.google.com` using a persistent Chromium browser profile and returns responses in either streaming or non-streaming formats.

### Primary Audience
- **Humans first:** Colorful Rich compact help (`-hc` / `--help-compact`), Rich-rendered Markdown responses on TTY (plain text when piped or with `--no-color`), and live streamed text chunks by default.
- **Full agent/machine support:** Explicit `--json` (or `-o json|jsonl|csv|tsv`), plain-text zero-ANSI `-h`/`--help` reference, `--help-json`, `gembridge schema` introspection, non-interactive `--no-input` guard, and structured JSON errors on `stderr`.

### Core Capabilities
1. **Prompt prefixing:** Automatically prepends `@Gembridge  Repo path is: <abs-repo-path>\n<user-prompt>` (with `--repo-path` defaulting to resolved `cwd`, or `--no-prefix` to omit).
2. **Multi-profile & tiered pools:** Supports multiple persistent Gemini account profiles, each typed as `free` or `paid`. Callers can target a specific `--profile NAME`, select from a pool via `--profile-type free|paid` (round-robin), or fall back to `config.default_profile`.
3. **Per-profile concurrency:** Up to 3 concurrent `gembridge ask` requests per profile sharing a single Chromium instance over `127.0.0.1` CDP with isolated tabs and cross-process slot locks.
4. **Optional model selection:** Precedence `--model` > `GEMBRIDGE_MODEL` > `profile.default_model` > `None`. When `None`, model selection is skipped and Gemini's current default model is used.
5. **Mandatory proxy & network hygiene:** Every Chromium session routes through a verified proxy (default `socks5://localhost:20170`), disables WebRTC UDP/peer connections, and enforces IP-location timezone alignment (default `America/New_York`).

### Explicit Safety Boundary
`gembridge` does **not** include CAPTCHA solving, anti-bot evasion, or challenge bypass mechanisms. Authentication and any human verification prompts are handled manually by the user in a visible Chromium window via `gembridge login`. If a human verification challenge appears during headless `ask`, `gembridge` fails fast with `VERIFICATION_REQUIRED` (exit `3`) and instructs the user to run `gembridge login --profile <name>`.

---

## 2. CLI Surface & Help Contract

### Global Options & Environment Overrides
- `-h`, `--help` — Plain-text, zero-ANSI, agent-grade full reference (`NAME`, `USAGE`, `WORKFLOWS`, `COMMANDS`, `CONTRACT & GOTCHAS`, `Exit codes`). No box-drawing characters.
- `-hc`, `--help-compact` — Colorful Rich human-readable compact help with footer: `Tip: pass --help (or -h) for full agent-friendly reference.`
- `--help-json` — Machine-readable JSON catalog of the command tree (exit `0`).
- `--version` — Print version and exit `0`.
- `-v` / `-q` — Increase or decrease diagnostic verbosity on `stderr`.
- `--no-color` — Disable ANSI styling (also honors `NO_COLOR` and `TERM=dumb`).
- `--no-input` — Fail immediately instead of blocking on missing input or interactive prompts (also active when stdin is non-TTY and no prompt is supplied, or `CI` is set).
- **Help mode env overrides:** `GEMBRIDGE_HELP=full|compact` (fallback `CLI_HELP_MODE=full|compact`).

### Subcommands

#### `gembridge ask [PROMPT]`
Send a prompt to Gemini and print the response.
- **Prompt input:** Positional `PROMPT`, `--prompt-file PATH`, or `stdin` (`-` or piped). Empty prompts fail with `INVALID_INPUT` (exit `2`).
- `--repo-path PATH` — Repository path to include in the prefix (default: resolved `cwd`).
- `--no-prefix` — Send raw prompt without `@Gembridge  Repo path is: ...`.
- `--profile NAME` — Target a specific configured profile (mutually exclusive with `--profile-type`).
- `--profile-type free|paid` (alias `--tier`) — Select the next available enabled profile of the given type in round-robin order (mutually exclusive with `--profile`).
- `--model NAME` — Model label to select in Gemini UI (overrides `GEMBRIDGE_MODEL` and `profile.default_model`).
- `--chat-url URL` — Continue an existing `https://gemini.google.com/app/...` conversation instead of starting a fresh chat.
- `--stream` — Stream response chunks as they arrive.
- `--json` — Emit machine-readable JSON (non-streaming) or JSONL (with `--stream`).
- `-o`, `--output text|markdown|json|jsonl` — Explicit output format. Precedence: `-o/--output` > `--json` > default (`markdown` on TTY / `text` on non-TTY for non-stream; `text` for `--stream`).
- `--proxy URL` — Override proxy URL for this invocation.
- `--timezone IANA_TZ` — Override expected IANA timezone for this invocation.
- `--refresh-timezone` — Force a fresh GeoIP timezone check through the proxy, bypassing TTL cache.
- `--timeout SECONDS` — Overall response timeout (default `300`).
- `--headed` — Launch Chromium visibly instead of headless (useful for debugging).

#### `gembridge login`
Authenticate a profile interactively in a visible browser window.
- `--profile NAME` — Target profile (default: `config.default_profile`).
- `--proxy URL` — Override proxy URL.
- `--timezone IANA_TZ` — Override expected IANA timezone.
- `--timeout SECONDS` — Headed login wait timeout (default `600`).
- **Behavior:** Acquires all concurrency slots for the profile exclusively (shutting down any headless Chromium instance on that profile first), runs proxy + timezone pre-flight, launches headed Chromium to `https://gemini.google.com/app`, waits for the user to complete login (and any verification) and close the browser window, then launches headless to verify authentication.

#### `gembridge status`
Read-only check of proxy, timezone, slot occupancy, and authentication state.
- `--profile NAME` | `--profile-type free|paid` (alias `--tier`) — Mutually exclusive; defaults to `config.default_profile`.
- `--json` / `-o table|json|csv|tsv` — Output format.

#### `gembridge profile <subcommand>`
Manage persistent browser profiles:
- `gembridge profile list [-o table|json|csv|tsv] [--json]` — List all configured profiles, types, default models, and paths.
- `gembridge profile show NAME [--json]` — Show full profile configuration and slot status.
- `gembridge profile add NAME --type free|paid [--default-model MODEL] [--proxy URL] [--timezone TZ] [--max-concurrency 1..3] [--user-data-dir PATH] [--set-default]` — Create a new profile directory (`0700`) and register it in `config.toml`.
- `gembridge profile use NAME` — Set `default_profile = NAME` in `config.toml`.
- `gembridge profile remove NAME [--delete-data] [--dry-run] [--yes|--force]` — Remove profile from `config.toml` (and optionally delete `user_data_dir` when `--delete-data` and `--yes/--force` are passed; `--dry-run` prints the planned action without mutating).

#### `gembridge doctor`
Verify environment health and readiness.
- `--refresh-timezone` — Force fresh GeoIP check.
- `--json` / `-o table|json` — Output format.
- **Checks:** Proxy TCP/SOCKS5 liveness, GeoIP timezone alignment, Playwright/Chromium binary availability, `config.toml` schema validity, profile directory `0700` permissions, and default profile auth (`status: ok|missing`).

#### `gembridge schema`
Emit JSON Schema for all command inputs/outputs plus a `field_discovery` map pointing to read-only discovery commands (e.g. `gembridge profile list --json`, `gembridge status --json`).

---

## 3. Output & Error Schemas

`stdout` carries data only; all logs, progress indicators, and errors go to `stderr`.

### Human Defaults (no `--json`)
- **Non-streaming `ask`:** Rich-rendered Markdown on TTY; clean plain text when `stdout` is piped or `--no-color` is active. Subtle metadata footer (`profile`, `model`, `chat_url`, `elapsed_ms`) printed to `stderr` on TTY.
- **Streaming `ask --stream`:** Streams raw response text deltas directly to `stdout` (`flush=True`) as they arrive, ending with a trailing newline on completion.
- **List commands (`profile list`):** Rich table on TTY.

### Machine Output (`--json` or `-o json|jsonl`)
- **Non-streaming (`json`):**
  ```json
  {
    "response": "Full assistant markdown response...",
    "model": "Gemini 4 Neon",
    "profile": "work-paid-1",
    "profile_type": "paid",
    "chat_url": "https://gemini.google.com/app/abc123",
    "repo_path": "/home/bs/projects/personal/workagent",
    "elapsed_ms": 8420,
    "completed_at": "2026-12-10T03:40:50Z"
  }
  ```
  (`model` is `null` if no model was explicitly selected; `repo_path` is `null` if `--no-prefix` was used.)
- **Streaming (`jsonl`, one object per line, flushed immediately):**
  ```json
  {"type":"start","model":"Gemini 4 Neon","profile":"work-paid-1","profile_type":"paid","repo_path":"/home/bs/projects/personal/workagent","started_at":"2026-12-10T03:40:42Z"}
  {"type":"delta","text":"Checking the repository...","seq":1}
  {"type":"delta","text":" Found 3 issues.","seq":2}
  {"type":"done","response":"Checking the repository... Found 3 issues.","model":"Gemini 4 Neon","profile":"work-paid-1","profile_type":"paid","chat_url":"https://gemini.google.com/app/abc123","elapsed_ms":8420,"completed_at":"2026-12-10T03:40:50Z"}
  ```

### Errors & Exit Codes
- **Human TTY (non-JSON):** Styled one-line error + actionable hint on `stderr`.
- **Machine (`--json`, `-o json|jsonl`, or non-TTY):** Single JSON object on `stderr`:
  ```json
  {"error":{"code":"PROXY_UNREACHABLE","message":"SOCKS5 proxy 127.0.0.1:20170 connection refused","hint":"Start your SOCKS5 proxy on localhost:20170 or pass --proxy"}}
  ```
- **Exit Codes:**
  - `0` — Success
  - `1` — Runtime/UI error (`MODEL_NOT_FOUND`, `UI_SELECTOR_FAILED`, `RESPONSE_TIMEOUT`, `BROWSER_LAUNCH_FAILED`)
  - `2` — Usage/config error (`INVALID_INPUT`, `CONFIG_ERROR`, `PROFILE_NOT_FOUND`, `NO_PROFILE_AVAILABLE`)
  - `3` — Proxy/timezone/auth/concurrency/network error (`PROXY_UNREACHABLE`, `TIMEZONE_MISMATCH`, `TIMEZONE_CHECK_FAILED`, `LOGIN_REQUIRED`, `VERIFICATION_REQUIRED`, `PROFILE_BUSY`, `NETWORK_ERROR`)
  - `4` — Partial response (error occurred mid-stream after at least one `delta` was emitted)

---

## 4. Configuration & Storage Layout

- **Config file:** `~/.config/gembridge/config.toml` (overridable via `GEMBRIDGE_CONFIG_DIR`). Validated with Pydantic v2 (`extra="forbid"`).
- **Profile directories:** `~/.local/share/gembridge/profiles/<name>` (`0o700`, base overridable via `GEMBRIDGE_DATA_DIR`).
- **Runtime state:** `~/.local/state/gembridge/` (`0o700`, overridable via `GEMBRIDGE_STATE_DIR`):
  - `rr_state.json` + `.rr.lock` — Round-robin cursor per profile type (`free`, `paid`).
  - `tz_cache.json` + `.tz.lock` — Cached GeoIP timezone lookup keyed by proxy URL.

### Example `config.toml`
```toml
default_profile = "personal-free"

[proxy]
url = "socks5://localhost:20170"
connect_timeout_s = 3
timezone = "America/New_York"
timezone_mode = "strict"          # "strict" | "auto"
tz_check_interval_s = 900         # 15 minutes
geoip_urls = ["https://ipwho.is/", "https://ipapi.co/json/"]

[limits]
timeout_s = 300
lock_wait_s = 180
poll_interval_ms = 150
settle_ms = 600
login_timeout_s = 600

[selectors]
# Optional CSS/ARIA overrides for gemini.google.com UI elements

[profiles.personal-free]
type = "free"
default_model = "Gemini 4 Neon"
max_concurrency = 3
enabled = true

[profiles.work-paid]
type = "paid"
max_concurrency = 3
enabled = true
```

---

## 5. Architecture & Module Design (`src/gembridge/`)

| Module | Responsibility | Key Dependencies |
|---|---|---|
| `errors.py` | `GembridgeError(code, message, hint, exit_code)` hierarchy and exit-code mapping (`0..4`). | None |
| `config.py` | Load/save/validate `config.toml`, XDG path resolution, profile CRUD helpers. | `pydantic`, `tomli-w`, `platformdirs`, `errors` |
| `proxy.py` | Parse proxy URL, enforce non-empty supported scheme (`socks5`, `socks5h`, `http`, `https`), run TCP + SOCKS5 3-byte handshake probe. | `socket`, `urllib.parse`, `errors` |
| `timezone.py` | Periodic TTL-cached GeoIP lookup via `httpx` + `socksio` through the active proxy; enforce `strict` vs `auto` timezone policy. | `httpx`, `socksio`, `filelock`, `errors` |
| `locking.py` | `0o700` dir enforcement, per-profile `.slot-0.lock`..`.slot-<max-1>.lock` (`1..3`), `.browser.lock`, `.browser.json` (`0600`) metadata, and exclusive all-slot acquisition for `login`. | `filelock`, `errors` |
| `pool.py` | Profile resolution (`--profile`, `--profile-type` round-robin via `rr_state.json`, or `default_profile`), non-blocking slot probing across pool members, wait-on-saturation up to `lock_wait_s`. | `locking`, `config`, `errors` |
| `prompt.py` | Resolve `--repo-path`, read positional/`--prompt-file`/stdin, enforce `--no-input`, format `@Gembridge  Repo path is: <path>\n<prompt>`. | `errors` |
| `selectors.py` | Ordered fallback selector lists for auth state, verification/challenge banner, model picker, composer, send button, response container, and stop/generating indicator. | `config` |
| `backend.py` | `GeminiBackend` ABC, `PlaywrightBackend` (lazy Playwright import, CDP browser lifecycle, WebRTC/timezone hardening, DOM streaming), and `FakeBackend` for tests. | `playwright` (lazy), `selectors`, `proxy`, `timezone`, `errors` |
| `login.py` | Exclusive slot lock -> proxy/timezone pre-flight -> headed Chromium login wait -> headless auth verification probe. | `locking`, `proxy`, `timezone`, `backend`, `errors` |
| `runner.py` | Orchestrate `ask`: prompt formatting, proxy/timezone pre-flight, pool/slot acquisition, `backend.ask` stream/collect, partial-stream exit `4` handling. | `prompt`, `proxy`, `timezone`, `pool`, `backend`, `errors` |
| `output.py` | Render human Markdown/stream/tables (Rich) vs `--json`/`jsonl`/`csv`/`tsv`, and formatted vs JSON `stderr` errors. | `rich`, `errors` |
| `cli/` | Thin Typer command definitions, agent-grade `--help`/`-h` + Rich `-hc`/`--help-compact` + `--help-json`, and `schema` command. | `typer`, `runner`, `login`, `pool`, `config`, `output` |

---

## 6. Key Mechanics & Data Flow

### 1. Mandatory Proxy Pre-Flight (`proxy.py`)
Runs before **any** Chromium launch (`ask`, `login`, `status`, `doctor`):
1. Resolve effective proxy: `--proxy` > `GEMBRIDGE_PROXY` > `profile.proxy` > `config.proxy.url` (`socks5://localhost:20170`).
2. Validate scheme (`socks5`, `socks5h`, `http`, `https`) and host/port (`CONFIG_ERROR`, exit `2` if invalid).
3. Open TCP socket to `(host, port)` with `connect_timeout_s` (`3s`).
4. For `socks5`/`socks5h`, send `0x05 0x01 0x00` and verify the reply starts with `0x05` (no-auth or valid method response).
5. On any failure, raise `PROXY_UNREACHABLE` (exit `3`) immediately without launching Chromium.

### 2. Periodic IP-Location Timezone Verification (`timezone.py`)
1. Resolve configured timezone: `--timezone` > `GEMBRIDGE_TIMEZONE` > `profile.timezone` > `config.proxy.timezone` (`America/New_York`).
2. Check `tz_cache.json` (under `.tz.lock`) keyed by proxy URL. If `now - checked_at < tz_check_interval_s` (default `900s`) and `--refresh-timezone` is not set, reuse cached `detected_tz`.
3. Otherwise, query `geoip_urls` in order through the proxy (`httpx` + `socksio`) until one returns a valid IANA timezone. If all fail, raise `TIMEZONE_CHECK_FAILED` (exit `3`).
4. Compare `detected_tz` against configured timezone:
   - `timezone_mode == "strict"` (default): mismatch raises `TIMEZONE_MISMATCH` (exit `3`) with detected vs. expected timezones.
   - `timezone_mode == "auto"`: adopt `detected_tz` as the active session timezone.

### 3. Chromium Proxy, WebRTC & Timezone Hardening (`backend.py`)
Every Chromium launch (headless `ask` and headed `login`) applies:
- **Proxy:** `--proxy-server=<proxy_url>`
- **WebRTC disabled:**
  - Args: `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`, `--enforce-webrtc-ip-permission-check`, `--password-store=basic`, `--no-first-run`, `--no-default-browser-check` (with `--enable-automation` omitted).
  - Pre-launch non-destructive merge into `<profile_dir>/Default/Preferences`:
    `webrtc.ip_handling_policy = "disable_non_proxied_udp"`, `webrtc.multiple_routes_enabled = false`, `webrtc.nonproxied_udp_enabled = false`.
  - Page init script (`page.add_init_script`): disables `window.RTCPeerConnection` and `window.webkitRTCPeerConnection`.
- **Timezone:** Subprocess env `TZ=<active_iana_tz>` plus CDP `Emulation.setTimezoneOverride(timezoneId=<active_iana_tz>)` on every opened page/tab.

### 4. Multi-Profile & 3-Concurrent-Request Lifecycle (`locking.py` + `pool.py`)
- Each profile directory (`0o700`) has `max_concurrency` slot locks (`.slot-0.lock`..`.slot-<max-1>.lock`, `1..3`, default `3`) and `.browser.lock`.
- **Attaching / Launching:** Under `.browser.lock`, if `.browser.json` (`0600`) points to a live Chromium PID on `127.0.0.1` with matching `(proxy_url, active_tz)`, the request attaches via `connect_over_cdp` and opens a new tab (`context.new_page()`). If `(proxy_url, active_tz)` changed, the caller waits for active slots to drain and recycles the browser. Otherwise, a new headless Chromium process is launched with `--user-data-dir=<profile_dir>` and `--remote-debugging-port=0` on `127.0.0.1`, and `.browser.json` is updated.
- **Cleanup:** Each request closes only its own tab in `finally` and releases its slot lock. Under `.browser.lock`, if zero slot locks remain held, the Chromium process is shut down cleanly and `.browser.json` is removed.
- **Round-robin (`--profile-type free|paid`):** Under `.rr.lock`, filters enabled profiles of the requested type (`NO_PROFILE_AVAILABLE`, exit `2` if empty). Starting from the stored cursor, tries non-blocking slot acquisition across profiles; on first free slot, advances the cursor past that profile. If all profiles of that type are at max concurrency, waits up to `lock_wait_s` for any slot; timeout raises `PROFILE_BUSY` (exit `3`).

### 5. End-to-End `ask` Execution
1. Format prompt (`prompt.py`) and resolve effective proxy + active timezone (`proxy.py`, `timezone.py`).
2. Resolve profile & acquire concurrency slot (`pool.py`, `locking.py`).
3. Open tab on `https://gemini.google.com/app` (or `--chat-url`).
4. Check auth & verification state (`selectors.py`):
   - Unauthenticated → `LOGIN_REQUIRED` (exit `3`).
   - Verification challenge visible → `VERIFICATION_REQUIRED` (exit `3`, hint: run `gembridge login --profile <name>`).
5. If resolved model is not `None`, open model picker and select matching option (`MODEL_NOT_FOUND`, exit `1` if missing).
6. Fill composer, submit, and emit `start` event (in `--stream --json` mode).
7. Poll latest assistant response container every `poll_interval_ms` (`150ms`), emitting `delta` chunks as text grows. Complete when generating/stop indicator is absent and text is unchanged for `settle_ms` (`600ms`).
8. Capture `page.url` as `chat_url`, emit final output (`done` / JSON / Markdown / text), close tab, and release slot. If an error occurs after >=1 `delta` was emitted, exit with code `4`.

---

## 7. Testing & Verification Strategy

- **Unit & integration tests (`pytest`, >=75% core coverage):**
  - `prompt.py`: `@Gembridge  Repo path is: <path>\n<prompt>` formatting, `cwd` default, `--no-prefix`, stdin/`--prompt-file`/`--no-input` enforcement.
  - `proxy.py`: Mock local TCP and SOCKS5 servers testing valid handshake, refused connection (`PROXY_UNREACHABLE`), non-SOCKS5 reply, and invalid URLs (`CONFIG_ERROR`).
  - `timezone.py`: Mock `httpx` transport testing TTL cache hit/expiry, `--refresh-timezone`, `strict` mismatch (`TIMEZONE_MISMATCH`), `auto` adoption, and provider fallback/failure (`TIMEZONE_CHECK_FAILED`).
  - `locking.py` & `pool.py`: Real cross-process/multi-handle `FileLock` tests verifying 3 concurrent slots succeed on one profile, 4th raises `PROFILE_BUSY`, exclusive `login` acquisition, and `free`/`paid` round-robin rotation + busy-profile skipping + `NO_PROFILE_AVAILABLE`.
  - `backend.py`: Launch args & `Default/Preferences` WebRTC merge assertions, CDP timezone override invocation, and `FakeBackend` DOM streaming/error/partial-exit-`4` scenarios.
  - `cli/`: Typer `CliRunner` tests for human vs `--json` outputs, `-h`/`--help`, `-hc`/`--help-compact`, `--help-json`, `schema`, and `scripts/verify-cli gembridge`.
- **Live smoke test (`@pytest.mark.live`):** Opt-in test skipped by default in CI, used locally against a real logged-in profile and running proxy.
- **Security & release hygiene:** Run `gitleaks` before initial push to `ynsr/gembridge-cli`.
