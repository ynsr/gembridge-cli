# Phase 2 (M2–M6) Design Spec: gemdelegate (`gmd`) Hardening & GemBridge MCP Hub Integration

**Date:** 2026-12-11  
**Branch:** `feat/phase2-hardening` (base `93f5ff1` after M0/M0b/M1)  
**Scope:** Milestones M2 (Network & Browser), M3 (Pacing & Single Tab), M4 (DOM Hardening & Fixtures), M5 (`gmd mcp-stdio` 2-Tool Bridge & Task Queue), M5b (Approval Card Engine), M6 (Docs, CLI Help Catalog & Supervised M7 Protocol).

> **Safety disclaimer:** No browser or protocol design makes Google account flags or suspensions impossible. This design minimizes avoidable automation tells, removes brittle scraping where possible, and fails closed when human attention or rate-limiting occurs.

---

## 1. Architecture Overview

`gemdelegate` (`gmd` / `gemdelegate`) lets local scripts delegate coding/analysis tasks to the Gemini Web app (`gemini.google.com/app`) using a dedicated side-account Google AI Pro subscription.

### Execution Model (Pull Model via `GemBridge` Local MCP Hub)

```
User script
   │  gmd ask --repo ~/projects/foo "Fix X" --json
   ▼
gemdelegate (local CLI)
   ├─ 1. Enqueue task in local SQLite/JSON task_queue (single-use task_id, TTL, <=44 KB prompt)
   ├─ 2. Reuse single headed Chrome/Brave tab via loopback CDP (verified proxy, country, TZ, identity)
   ├─ 3. Type short wake-up prompt referencing @Gembridge + task_id
   ├─ 4. Watch page for:
   │     • Stop conditions (HTTP 429/403, redirects, verification, login) -> halt + exit 5/6
   │     • Approval cards (M5b policy engine: default always_allow on allowed_apps, fail-closed on foreign/loop)
   │     • Task completion via task_queue (updated by gmd mcp-stdio) or DOM settle fallback
   └─ 5. Emit structured JSON / summary stdout; mark output untrusted=true

Gemini Web  ──(OAuth 2.1 over Tailscale Funnel)──►  GemBridge (127.0.0.1:8787)
                                                       ├─ Local repo tools (~/projects, ~/dev as @dev)
                                                       └─ Local MCP Hub (Direct mode, server "gmd")
                                                             └─ stdio: gmd mcp-stdio
                                                                  ├─ gmd__get_pending_task (readOnlyHint=True)
                                                                  └─ gmd__report_task_done (non-RO, non-destructive)
```

### Key Architectural Decisions (Locked)
1. **No OAuth/HTTP server in `gemdelegate`:** Upstream [`mingzi206-gh/GemBridge`](https://github.com/mingzi206-gh/GemBridge) already handles OAuth 2.1 + PKCE + DCR + Tailscale Funnel + local repo access (`~/projects` primary workspace, `~/dev` extra mount as `@dev`). `gemdelegate` only adds a stdlib-only `stdio` MCP server (`gmd mcp-stdio`) bridged into `GemBridge`'s Local MCP Hub (`Direct` mode, server name `gmd`).
2. **Two-tool pull contract:** `get_pending_task` (`readOnlyHint=True`) and `report_task_done` (non-read-only, non-destructive). `GemBridge` `Direct` mode exposes them to Gemini as `gmd__get_pending_task` and `gmd__report_task_done`, and caps bridged tool output at 48 KB/block / 64 KB total (`mcp_hub.py`). `gemdelegate` enforces a 44 KB task prompt cap to stay comfortably inside that limit.
3. **Explicit DOM fallback only:** `--allow-dom-fallback` permits falling back to direct DOM prompt/scrape **only** on MCP capability/hub errors (e.g. `GemBridge` unreachable or MCP mode disabled). It MUST NEVER trigger on `LOGIN_REQUIRED`, `VERIFICATION_REQUIRED`, `RATE_LIMITED`, `ACCOUNT_MISMATCH`, `TOS_REQUIRED`, `UNRECOGNIZED_CARD`, or `PROFILE_HALTED`.
4. **Headed, long-lived, single-tab browser:** Real Chrome/Chromium/Brave via loopback CDP (`connect_over_cdp`), headed by default, kept alive across calls (not killed after every prompt), reusing a single `gemini.google.com` tab.
5. **No stealth, no jitter:** Deterministic fixed pacing only (`min_delay_s`, `daily_cap`, `model_cooldown_s`). No randomized delays, no persona spoofing, no auto-retry or auto-profile-switching on `NEEDS_HUMAN` (exit 5) or `RATE_LIMITED` (exit 6).
6. **File size discipline:** Keep every new/modified source file ≤~500 lines by splitting responsibilities cleanly (`pacing.py`, `dom_extract.py`, `task_queue.py`, `mcp_stdio.py`, `approvals.py`).

---

## 2. Milestone Designs

### M2 — Network & Browser Lifecycle

1. **Exit-country pinning (`config.py`, `timezone.py`):**
   - Add `expected_country: str | None = None` on `ProfileConfig` and `ProxyConfig` (ISO-3166-1 alpha-2, e.g. `"US"`, case-insensitive, normalized uppercase).
   - `_extract_tz_and_ip()` becomes `_extract_geoip()` returning `(tz, ip, country_code)` (supporting `country_code` from `ipwho.is` / `ipapi.co` and `countryCode` fallback).
   - Cache `country` alongside `tz` and `ip` in `tz_cache.json`.
   - `TimezoneResult` adds `country: str = ""` and `expected_country: str | None = None`.
   - When `expected_country` is set and detected `country` is missing or does not match, fail closed with `GemdelegateError("COUNTRY_MISMATCH", ..., exit_code=EXIT_NETWORK)`.
   - Redact proxy URL in `doctor.py` check output (`redact_proxy_url(proxy_url)`).

2. **CDP liveness probe & credential-safe metadata comparison (`browser_cdp.py`, `locking.py`):**
   - `ensure_cdp_browser()` compares `meta.proxy_url == redact_proxy_url(proxy_url)` (fixing M1's mismatch when proxy URL has credentials) AND checks `meta.headed == headed`.
   - Add `headed: bool = True` to `BrowserMetadata` (default `True` for backwards compatibility with existing `.browser.json`).
   - Add `is_cdp_endpoint_alive(ws_url: str, timeout_s: float = 1.0) -> bool` that parses the loopback port from `ws_url` and calls `probe_cdp_ws_url(port, timeout_s)`.
   - If `read_browser_metadata()` returns a live PID whose CDP endpoint fails `is_cdp_endpoint_alive()`, drain/stop the stale process, clear metadata, and respawn cleanly.

3. **Headed default & long-lived browser (`config.py`, `cli.py`, `runner.py`, `browser_cdp.py`, `backend.py`):**
   - Add `BrowserConfig` on `Config`:
     - `headed_default: bool = True`
     - `keep_alive: bool = True` (do not kill browser after every `ask`; only kill on halt, explicit `gmd browser stop`, or when `keep_alive = false`)
     - `webrtc_js_patch: bool = False` (rely on Chrome flags `--force-webrtc-ip-handling-policy=disable_non_proxied_udp`, `--enforce-webrtc-ip-permission-check`, and `Default/Preferences` `webrtc.*` by default; `WEBRTC_DISABLE_INIT_SCRIPT` is only injected when `webrtc_js_patch = true`, pending manual T8 confirmation).
   - CLI `ask`: replace `--headed` boolean flag with `--headed / --headless` (`bool | None = None`), defaulting to `cfg.browser.headed_default` (`True`).
   - Add `gmd browser stop [--profile <name>] [--all]` and `gmd browser status [--profile <name>]` subcommands to manage long-lived browser processes cleanly.
   - `probe_auth()` in `status` / `doctor` respects `keep_alive` (and uses `headed=cfg.browser.headed_default` unless overridden, avoiding needless headless/headed browser thrashing when a headed browser is already open).

4. **Brave fingerprint advisory (`browser_cdp.py`, `doctor.py`):**
   - Add `check_brave_fingerprinting_note(browser_binary: str) -> str | None`: if `"brave"` is in the resolved binary name, emit a non-fatal advisory noting that Brave Shields per-session fingerprint randomization should be verified via manual test T9 (and set to Standard/Off for `gemini.google.com` if canvas hashes change across restarts).

---

### M3 — Pacing & Single-Tab Reuse

1. **Deterministic pacing engine (`src/gemdelegate/pacing.py`):**
   - Add `PacingConfig` on `Config`:
     - `min_delay_s: float = 5.0` (fixed minimum seconds between prompts on the same profile; `0` disables; **no random jitter**)
     - `daily_cap: int = 50` (max prompts per UTC day per profile; `0` disables)
     - `model_cooldown_s: float = 0.0` (optional fixed cooldown between prompts using the same model on a profile)
     - `wait_for_delay: bool = True` (if `True` and `min_delay_s` / `model_cooldown_s` hasn't elapsed, sleep the exact remaining deterministic delta; if `False`, fail fast with `RATE_LIMITED` / exit 6)
   - Persist per-profile state atomically in `state_dir() / "pacing" / f"{profile_name}.json"` (protected by `FileLock`):
     - `last_prompt_ts: float`
     - `day_utc: str` (`YYYY-MM-DD`)
     - `day_count: int`
     - `model_last_ts: dict[str, float]`
   - `enforce_pacing(profile_name, model, cfg, *, now=None, sleep_fn=time.sleep) -> PacingDecision`:
     - Checks `daily_cap` first; if `day_count >= daily_cap > 0`, raises `GemdelegateError("RATE_LIMITED", ...)` (exit 6) — never sleeps across midnight.
     - Computes exact remaining wait `max(min_delay_remaining, model_cooldown_remaining)`.
     - If `wait_s > 0`: sleeps `wait_s` if `wait_for_delay`, else raises `GemdelegateError("RATE_LIMITED", ...)`.
   - `record_prompt_sent(profile_name, model, *, now=None)` records the prompt timestamp and increments `day_count` once the prompt is actually dispatched.

2. **Single-tab reuse (`backend.py`):**
   - Instead of `ctx.new_page()` + `await page.close()` on every `ask()`, `_acquire_gemini_page(browser, timezone, webrtc_js_patch)` inspects `ctx.pages`:
     - Reuses an existing open page whose URL starts with `https://gemini.google.com/` (or `about:blank` if no Gemini tab exists yet); creates a new page only if none is suitable.
     - Does NOT close the reused Gemini tab in `finally:` when `keep_alive=True` (only detaches Playwright CDP connection via `browser.close()` which in CDP mode disconnects without killing the external Chrome process).
     - Tracks whether the CDP timezone override and optional WebRTC init script were already applied on the page to avoid duplicate listeners/init scripts.

---

### M4 — DOM Hardening & Offline Fixtures

1. **Markdown-preserving DOM extraction (`src/gemdelegate/dom_extract.py`):**
   - Pure-Python HTML→Markdown converter (`html_to_markdown(html: str) -> str`) using stdlib `html.parser` (zero new dependencies):
     - Preserves fenced code blocks (`<pre><code class="language-python">...</code></pre>` → ```` ```python\n...\n``` ````), inline code (`<code>`), headings (`h1`–`h6`), bold/italic, ordered/unordered lists, blockquotes, links (`[text](href)`), and paragraph breaks.
     - Strips non-content UI chrome (`button`, `mat-icon`, `svg`, copy-button labels).
   - `backend.py` reads `inner_html()` from the latest response container and converts via `html_to_markdown()` (falling back to `inner_text()` if `inner_html()` is unavailable or empty).

2. **Model verification after selection (`backend.py`):**
   - After clicking the requested model in `_select_model()`, re-read the model picker button label and verify it reflects the requested model (case-insensitive substring match); if not, raise `GemdelegateError("MODEL_NOT_FOUND", ...)` instead of silently proceeding on the wrong model.

3. **Stale `before_count` fix & active-state awareness (`backend.py`, `selectors.py`):**
   - Snapshot both `before_count` AND the previous last response's text/HTML hash before sending, so `--chat-url` continuations never confuse an existing response for the new turn.
   - Add selectors on `SelectorSet` / `SelectorsConfig`:
     - `tool_activity_indicator`: MCP tool-call spinner / "Calling tool" / "Using Gembridge" chips.
     - `approval_card`: confirmation dialog / card container.
   - Raise default `LimitsConfig.settle_ms` from `600` to `2500` ms so thinking pauses don't cause premature completion.
   - In the polling loop, never treat the response as settled while `stop_button`, `tool_activity_indicator`, or an unhandled `approval_card` is visible.

4. **Offline sanitized HTML fixtures (`tests/fixtures/` + `tests/unit/test_dom_fixtures.py`):**
   - Sanitized HTML snapshots (zero real user data/emails/hostnames):
     - `gemini_logged_in.html` (account button, composer, model picker, Markdown response with fenced code block + list)
     - `gemini_thinking_and_tool.html` (active stop button + tool-call chip)
     - `gemini_login_redirect.html` / `gemini_verification.html` / `gemini_non_english.html`
   - Unit tests verifying `html_to_markdown`, account email extraction, stop-condition detection, and response extraction offline without launching Chrome.

---

### M5 — `gmd mcp-stdio` 2-Tool Bridge & Task Queue

1. **Task Queue (`src/gemdelegate/task_queue.py`):**
   - Persisted under `state_dir() / "tasks"` as atomic per-task JSON files (`<task_id>.json`, `0o600`) protected by `FileLock`.
   - Constants:
     - `MAX_TASK_PROMPT_BYTES = 44_000` (fits safely under `GemBridge`'s 48 KB/block & 64 KB total bridged `stdio` cap).
     - Default TTL: `600` seconds (configurable in `[mcp].task_ttl_s`).
   - Workspace path mapping (`[mcp].workspace_roots`):
     - Default mapping: `{"": "~/projects", "@dev": "~/dev"}` (configurable dict of `mount_prefix -> local_dir`).
     - `map_repo_to_gembridge_path(repo_path: Path, workspace_roots: dict[str, str]) -> str`:
       - If `repo_path` is inside `~/projects` → relative path (e.g. `gembridge-cli`).
       - If `repo_path` is inside `~/dev` → `@dev/<rel>` (or `@dev` if root).
       - Otherwise falls back to resolved path string with a stderr warning.
   - Task lifecycle states: `pending` → `claimed` (single-use claim by `get_pending_task`, prevents replay) → `reported` (by `report_task_done`) | `expired`.
   - Task report fields (from `report_task_done`):
     - `task_id: str`
     - `outcome: Literal["completed", "blocked", "failed"]`
     - `summary: str`
     - `changed_files: list[str]` (default `[]`)
     - `commands_run: list[str]` (default `[]`)
     - Output size cap on `summary` (e.g. 64 KB) to prevent runaway writes.

2. **Stdlib-only MCP `stdio` Server (`src/gemdelegate/mcp_stdio.py`):**
   - Zero new dependencies; implements MCP JSON-RPC 2.0 over newline-delimited `stdin`/`stdout` (logs/errors strictly to `stderr`).
   - Supports methods: `initialize`, `notifications/initialized`, `ping`, `tools/list`, `tools/call`.
   - Exposes exactly 2 tools with honest MCP `annotations`:
     1. `get_pending_task`:
        - `annotations`: `{"readOnlyHint": True, "destructiveHint": False, "idempotentHint": False, "openWorldHint": False}`
        - Input schema: `{"task_id": {"type": "string"}}` (required).
        - Validates single-use non-expired task, marks `claimed`, returns JSON text payload (`task_id`, `repo_path`, `workspace_hint`, `prompt`, `instructions` reminding Gemini to call `gmd__report_task_done` when finished).
     2. `report_task_done`:
        - `annotations`: `{"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}`
        - Input schema: `task_id` (required string), `outcome` (`"completed" | "blocked" | "failed"`, required), `summary` (required string), `changed_files` (array of strings, optional), `commands_run` (array of strings, optional).
        - Validates `task_id` exists and is not expired, writes report atomically, returns `{"ok": true, "task_id": ...}`.
   - CLI subcommand: `gmd mcp-stdio` (long-running stdio loop for `GemBridge`'s Local MCP Hub).

3. **Runner & CLI Integration (`config.py`, `runner.py`, `cli.py`, `output.py`, `doctor.py`):**
   - Add `McpConfig` on `Config`:
     - `enabled: bool = True` (pull mode via `@Gembridge` + `gmd mcp-stdio`)
     - `app_mention: str = "@Gembridge"`
     - `gembridge_health_url: str = "http://127.0.0.1:8787/health"`
     - `task_ttl_s: int = 600`
     - `max_prompt_bytes: int = 44_000`
     - `workspace_roots: dict[str, str] = {"": "~/projects", "@dev": "~/dev"}`
   - Wake-up prompt sent to Gemini in MCP mode:
     ```
     @Gembridge Call gmd__get_pending_task with task_id="<id>" to fetch my task, complete it using your workspace tools, and call gmd__report_task_done with task_id="<id>" when finished.
     ```
   - Polling in `runner.py` / `backend.py`:
     - While waiting for Gemini, check `task_queue.get_task_report(task_id)` on each poll tick.
     - As soon as `report_task_done` arrives → return immediately with `status="ok"`, `outcome`, `summary`, `changed_files`, `commands_run`, `untrusted=True`.
     - If Gemini finishes generating in DOM without calling `report_task_done` → return `status="completed_unreported"`, `outcome="completed"`, `summary=dom_markdown`, `untrusted=True` (no silent loss).
   - `--allow-dom-fallback` flag on `gmd ask`:
     - If `cfg.mcp.enabled` and `GemBridge` local health check fails (capability error): without `--allow-dom-fallback`, fail with `GemdelegateError("MCP_UNAVAILABLE", ..., exit_code=EXIT_NETWORK)`; with `--allow-dom-fallback`, log warning to stderr and fall back to direct DOM prompt mode.
     - NEVER falls back on `NEEDS_HUMAN` / `RATE_LIMITED` / `ACCOUNT_MISMATCH` / `UNRECOGNIZED_CARD` / `PROFILE_HALTED`.
   - Updated `AskResult` & `output.py`:
     - Fields: `response`, `model`, `profile`, `profile_type`, `chat_url`, `repo_path`, `elapsed_ms`, `completed_at`, `status` (`"ok" | "completed_unreported" | "partial"`), `outcome` (`"completed" | "blocked" | "failed"`), `task_id` (`str | None`), `summary` (`str`), `changed_files` (`list[str]`), `commands_run` (`list[str]`), `untrusted` (`bool = True`).
     - Human default prints `summary` (which equals `response` in DOM mode); `--json` emits all fields with `untrusted: true`.
   - `doctor.py`: adds `gembridge_hub` check probing `cfg.mcp.gembridge_health_url` (non-blocking warning or failure when `cfg.mcp.enabled` is true; mocked cleanly in offline unit tests).

---

### M5b — Approval Card Engine

1. **Policy & Audit Engine (`src/gemdelegate/approvals.py`):**
   - Add `ApprovalsConfig` on `Config`:
     - `default_mode: Literal["always_allow", "allow_once", "manual"] = "always_allow"`
     - `per_tool: dict[str, Literal["always_allow", "allow_once", "manual"]] = {}`
     - `allowed_apps: list[str] = ["Gembridge"]`
     - `max_auto_approvals_per_ask: int = 25`
     - `max_same_tool_always_repeats: int = 2` (fail-closed if "Always allow" was clicked more than twice for the same tool in one ask — indicates button/UI loop)
     - `click_delay_ms: int = 250` (fixed deterministic delay before click, no jitter)
     - `manual_timeout_s: float = 120.0` (wait time in manual mode before `NEEDS_HUMAN`)
   - `CardInfo` dataclass: `app_name: str`, `tool_name: str`, `buttons: list[str]` (normalized labels).
   - `ApprovalDecision`: `action: Literal["click_always", "click_once", "wait_manual", "halt"]`, `reason: str`.
   - `ApprovalTracker` (per-ask stateful guard):
     - Verifies `card.app_name` matches `allowed_apps` (case-insensitive); if not → `halt` (`UNRECOGNIZED_CARD`).
     - Resolves effective mode: CLI `--approval-mode` override > `per_tool[tool_name]` > `default_mode`.
     - Checks `total_auto_clicks < max_auto_approvals_per_ask` and (for `always_allow`) `always_clicks_per_tool[tool_name] < max_same_tool_always_repeats`; on overflow → `halt` (`UNRECOGNIZED_CARD`).
     - Verifies the exact target button (`"Always allow"` or `"Allow once"`) is present unambiguously in `card.buttons`; if ambiguous or missing → `halt` (`UNRECOGNIZED_CARD`).
     - Writes every decision to `state_dir() / "approvals_audit.jsonl"` (`timestamp`, `profile`, `task_id`, `app_name`, `tool_name`, `mode`, `action`, `reason`).
   - CLI flag on `gmd ask`: `--approval-mode [always_allow|allow_once|manual]`.
   - `backend.py` polling loop invokes card detection when `approval_card` is visible:
     - If `halt` → raises `GemdelegateError("UNRECOGNIZED_CARD", ...)` (exit 5, triggers `.halted.json` in `runner.py`).
     - If `wait_manual` → waits up to `manual_timeout_s` for the user to click in the headed window; on timeout raises `GemdelegateError("UNRECOGNIZED_CARD", "manual approval timed out", ...)`.
     - If `click_always` / `click_once` → fixed `click_delay_ms` sleep, clicks the matched button, continues polling without settling.

---

### M6 — Docs, CLI Help Catalog & Supervised M7 Protocol

1. **CLI Help Catalog (`cli_catalog.py`):**
   - Register `mcp-stdio`, `browser` group (`browser status`, `browser stop`), and new `ask` flags (`--headed/--headless`, `--allow-dom-fallback`, `--approval-mode`).
   - Stay within strict help budgets (root ≤120 lines / ≤12,000 chars, group ≤80 lines, leaf ≤55 lines) and pass `scripts/verify-cli`.
2. **Documentation:**
   - `docs/tunnels.md`: Comparison of public ingress options (A: Tailscale Funnel default, B: Cloudflare Tunnel, C: ngrok reserved domain, D: VPS reverse proxy over WireGuard/Tailscale/SSH `-R`, E: Private-only VPN caveat explaining why public ingress is required, F: Router port-forward + DDNS with CGNAT/IP caveats). **Strictly placeholder hostnames only (`https://<your-host>.ts.net/mcp`) — zero real hostnames.**
   - `docs/mcp-hub-setup.md`: Step-by-step guide to register `gmd mcp-stdio` in `GemBridge` (`127.0.0.1:8787/ui` → Local MCP Hub → Direct mode, server name `gmd`), workspace root mapping (`~/projects`, `@dev` → `~/dev`), and the **M7 Supervised Live Test Protocol** (T3 approval cards, T6 payload size & `report_task_done`, T7 account email DOM verification, T8 WebRTC leak check, T9 Brave fingerprint stability, daily live budget = 10 prompts).
   - Update `README.md` and `AGENTS.md` (keep `AGENTS.md` ≤12,000 chars).

---

## 3. Verification Strategy

All M2–M6 changes are verified **100% offline** via `make check`:
- `uv run ruff check .`
- `uv run -- mypy src/`
- `uv run -- pytest --cov=gemdelegate --cov-report=term-missing --cov-fail-under=75 tests`
- `./scripts/verify-cli .venv/bin/gmd "profile list" "profile remove demo"`

No live Google calls or real browser launches are executed during automated tests.
