# Gemlatch-to-GMD Adoption Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Adopt 6 prioritized `gemlatch` capabilities (`completed_unreported` + deterministic nudge, `--continue`, `--web-model` + mode/model gate, host-side `--acceptance` with bounded retry, `gmd task status|cancel`, and expanded `gmd doctor` checks) plus `gemlatch`-informed DOM selector & `inspect-dom` improvements into `gmd` (`/home/bs/projects/personal/gemdelegate`).

**Architecture:** Three independently shippable phases. Phase 1 upgrades DOM selectors/inspection, adds deterministic idle stability + single nudge + exit `7` for `completed_unreported`, and adds atomic per-(profile, repo) `--continue` sessions. Phase 2 adds candidate-based `--web-model` / Task-mode gating (exit `13`) and host-side `--acceptance` execution with bounded retries delivered via the existing 2-tool MCP pull channel in the same chat tab (exit `8` on exhaustion). Phase 3 adds `gmd task status|cancel` and `PASS|WARN|FAIL|SKIP` `gmd doctor` checks for MCP registration, Funnel/tunnel, and Gemini page language.

**Tech Stack:** Python 3.12+, Typer, Pydantic v2 (`extra="forbid"`), Playwright over loopback CDP, `httpx`, `filelock`, `tomli_w`, `rich`, `pytest`.

## Global Constraints
- Target repository: `/home/bs/projects/personal/gemdelegate`.
- **No write/exec MCP tools:** `gmd mcp-stdio` remains strictly 2-tool (`gmd__get_pending_task`, `gmd__report_task_done`), stateless, and non-blocking.
- **No extra approval auto-clicking:** Do not auto-click approval cards beyond `gmd`'s existing explicit `"always_allow"` setting.
- **Deterministic timing only:** Fixed poll/settle/nudge intervals; zero random jitter.
- **File size budget:** Keep all new/rewritten source files ≤~500 lines; split new logic into focused modules rather than bloating `backend.py` or `cli.py`.
- **Exit code contract:** `0` OK, `1` ERROR, `2` USAGE, `3` NETWORK, `4` PARTIAL, `5` NEEDS_HUMAN, `6` RATE_LIMITED, `7` COMPLETED_UNREPORTED, `8` ACCEPTANCE_FAILED, `13` GATE_MISMATCH.
- **Backwards compatibility:** Existing `config.toml` files remain valid (`extra="forbid"` with safe defaults on all new optional fields).

## Review Focus
1. **Symlink / corrupt session file on `--continue`:** `session.py` must refuse symlinked paths (fail-closed) and raise `INVALID_INPUT` with a clear hint on missing/corrupt session state (pinned in Task 3).
2. **Cancelled task vs `mcp-stdio` race:** Calling `claim_task` or `report_task_done` after `gmd task cancel` must raise `ValueError` and never flip `cancelled` back to `claimed`/`reported` (pinned in Task 6).
3. **Secret leakage in `--acceptance` retry prompt:** Failing command output containing bearer tokens, cookies, or `api_key=...` must be redacted *before* enqueueing the retry task prompt (pinned in Task 5).
4. **Disabled model option in picker:** A matching model option with `disabled` or `aria-disabled="true"` must be skipped in favor of the next `--web-model` candidate, failing closed with exit `13` (`GATE_MISMATCH`) if none are selectable (pinned in Task 4).
5. **Non-fatal `doctor` warnings:** Non-English `html[lang]` or unconfigured Funnel must emit `status="warn"` / `"skip"` with `ok=True` and a `hint`, keeping `gmd doctor` exit `0` unless a hard check fails (pinned in Task 7).

---

## Phase 1: Selectors + `completed_unreported` (with Deterministic Nudge) + `--continue`

### Task 1: Error Codes, Config Extensions, and `gemlatch` Selector Defaults

**Files:**
- Modify: `src/gemdelegate/errors.py:7-44`
- Modify: `src/gemdelegate/config.py:108-132`
- Modify: `src/gemdelegate/selectors.py:25-88`
- Modify: `src/gemdelegate/dom_inspect.py:24-32`
- Test: `tests/test_selectors_and_inspect.py`

**Interfaces:**
- Produces:
  - `errors.EXIT_COMPLETED_UNREPORTED = 7`, `EXIT_ACCEPTANCE_FAILED = 8`, `EXIT_GATE_MISMATCH = 13`
  - `McpConfig.nudge_enabled: bool = True`, `nudge_wait_s: float = 30.0`, `acceptance_timeout_s: float = 120.0`, `acceptance_retries: int = 1`, `tunnel_url: str = ""`
  - Updated `_DEFAULTS` in `selectors.py` and `CONFIG_FIELDS` / `IDENTITY_SELECTORS` in `dom_inspect.py`

- [ ] **Step 1: Write failing tests in `tests/test_selectors_and_inspect.py`**
- [ ] **Step 2: Run `pytest tests/test_selectors_and_inspect.py -v` to verify failure**
- [ ] **Step 3: Implement changes in `errors.py`, `config.py`, `selectors.py`, and `dom_inspect.py`**
- [ ] **Step 4: Run `pytest tests/test_selectors_and_inspect.py -v` to verify pass**
- [ ] **Step 5: Commit**

---

### Task 2: `ReplyStability`, Deterministic Nudge, and `completed_unreported` (Exit `7`)

**Files:**
- Create: `src/gemdelegate/model_match.py` (`ReplyStability`, `excerpt_text`)
- Modify: `src/gemdelegate/backend.py:57-140, 336-445`
- Modify: `src/gemdelegate/runner.py:37-53, 82-290`
- Modify: `src/gemdelegate/cli.py:122-206`
- Test: `tests/test_completed_unreported.py`

**Interfaces:**
- Produces:
  - `model_match.ReplyStability(required_samples: int = 3, min_interval_s: float = 2.0)` with `.observe(text: str, *, busy: bool, now: float) -> bool` and `.reset() -> None`
  - `model_match.excerpt_text(text: str, max_chars: int = 1500) -> str`
  - `AskResult.reply_excerpt: str = ""`
  - `GeminiBackend.ask(..., nudge_prompt: str | None = None, nudge_wait_s: float = 0.0)`
  - `gmd ask --no-nudge` flag; `ask_cmd` exits `EXIT_COMPLETED_UNREPORTED (7)` when `result.status == "completed_unreported"`.

- [ ] **Step 1: Write failing tests in `tests/test_completed_unreported.py`**
- [ ] **Step 2: Run `pytest tests/test_completed_unreported.py -v` to verify failure**
- [ ] **Step 3: Implement `model_match.py` and wire `backend.py`, `runner.py`, `cli.py`**
- [ ] **Step 4: Run `pytest tests/test_completed_unreported.py -v` to verify pass**
- [ ] **Step 5: Commit**

---

### Task 3: `--continue` Saved Chat Sessions

**Files:**
- Create: `src/gemdelegate/session.py`
- Modify: `src/gemdelegate/task_queue.py:239-247`
- Modify: `src/gemdelegate/backend.py:59-68, 336-390`
- Modify: `src/gemdelegate/runner.py:82-290`
- Modify: `src/gemdelegate/cli.py:122-206`
- Test: `tests/test_continue_session.py`

**Interfaces:**
- Produces:
  - `session.ChatSession` (`chat_url`, `mentioned_app`, `task_mode`, `model`, `updated_at`)
  - `session.is_continuable_chat_url(url: str) -> bool`
  - `session.session_path_for(profile: str, repo_path: str | None) -> Path`
  - `session.load_session(profile: str, repo_path: str | None) -> ChatSession | None`
  - `session.save_session(profile: str, repo_path: str | None, session: ChatSession) -> Path`
  - `task_queue.build_wakeup_prompt(task_id: str, app_mention: str = "@Gembridge", *, include_mention: bool = True) -> str`
  - `GeminiBackend.ask(..., is_continuation: bool = False)`
  - `gmd ask --continue` flag (mutually exclusive with `--chat-url`).

- [ ] **Step 1: Write failing tests in `tests/test_continue_session.py` (including Review Focus #1)**
- [ ] **Step 2: Run `pytest tests/test_continue_session.py -v` to verify failure**
- [ ] **Step 3: Implement `session.py` and wire `task_queue.py`, `backend.py`, `runner.py`, `cli.py`**
- [ ] **Step 4: Run `pytest tests/test_continue_session.py -v` to verify pass**
- [ ] **Step 5: Commit**

---

## Phase 2: `--web-model` Gate (Exit `13`) + Host-Side `--acceptance` (Exit `8`)

### Task 4: Model Candidate Matching & Mode/Model Gate Enforcement (Exit `13`)

**Files:**
- Modify: `src/gemdelegate/model_match.py`
- Modify: `src/gemdelegate/dom_extract.py:318-374`
- Modify: `src/gemdelegate/backend.py:291-335, 384-395`
- Modify: `src/gemdelegate/cli.py:138`
- Test: `tests/test_web_model_gate.py`

**Interfaces:**
- Produces:
  - `model_match.parse_model_candidates(raw: str | list[str] | None) -> list[str]`
  - `model_match.tokenize_model_label(label: str) -> list[str]`
  - `model_match.match_model_candidate(candidates: list[str], available: list[tuple[str, bool]]) -> int | None`
  - `model_match.extract_picker_model_label(inner_text: str, aria_label: str) -> str`
  - `dom_extract.ensure_task_mode` raises `GemdelegateError("GATE_MISMATCH", ...)` (exit `13`) when `required=True` and mode cannot be activated.
  - `cli.py` `--model` / `-m` / `--web-model` alias.

- [ ] **Step 1: Write failing tests in `tests/test_web_model_gate.py` (including Review Focus #4)**
- [ ] **Step 2: Run `pytest tests/test_web_model_gate.py -v` to verify failure**
- [ ] **Step 3: Implement candidate matching and gate checks**
- [ ] **Step 4: Run `pytest tests/test_web_model_gate.py -v` to verify pass**
- [ ] **Step 5: Commit**

---

### Task 5: Host-Side `--acceptance` Runner & Bounded Retry Loop (Exit `8`)

**Files:**
- Create: `src/gemdelegate/acceptance.py`
- Modify: `src/gemdelegate/runner.py:37-53, 82-305`
- Modify: `src/gemdelegate/cli.py:122-206`
- Test: `tests/test_acceptance.py`

**Interfaces:**
- Consumes: `dom_inspect._redact`, `task_queue.enqueue_task`, `task_queue.build_wakeup_prompt(include_mention=False)`
- Produces:
  - `acceptance.AcceptanceCommandResult`, `acceptance.AcceptanceRunResult`
  - `acceptance.run_acceptance_commands(commands: list[str], *, cwd: Path, timeout_s: float) -> AcceptanceRunResult`
  - `acceptance.build_acceptance_retry_prompt(original_prompt: str, run_result: AcceptanceRunResult, *, attempt: int, max_attempts: int) -> str`
  - `AskResult.acceptance_passed: bool | None = None`, `AskResult.acceptance_attempts: int = 0`
  - `gmd ask --acceptance <cmd>`, `--acceptance-retries <N>`, `--acceptance-timeout <S>`; exits `EXIT_ACCEPTANCE_FAILED (8)` when `result.status == "acceptance_failed"`.

- [ ] **Step 1: Write failing tests in `tests/test_acceptance.py` (including Review Focus #3)**
- [ ] **Step 2: Run `pytest tests/test_acceptance.py -v` to verify failure**
- [ ] **Step 3: Implement `acceptance.py` and wire retry loop into `runner.py` & `cli.py`**
- [ ] **Step 4: Run `pytest tests/test_acceptance.py -v` to verify pass**
- [ ] **Step 5: Commit**

---

## Phase 3: `gmd task status|cancel` + `gmd doctor` Upgrades

### Task 6: Task Lifecycle (`cancelled`) and `gmd task status` / `gmd task cancel`

**Files:**
- Modify: `src/gemdelegate/task_queue.py:25-48, 174-237`
- Create: `src/gemdelegate/cli_task.py`
- Modify: `src/gemdelegate/cli.py:80-89`
- Test: `tests/test_task_cli.py`

**Interfaces:**
- Produces:
  - `TaskStatus = Literal["pending", "claimed", "reported", "cancelled"]`
  - `TaskRecord.cancelled_at: float | None = None`, `TaskRecord.cancel_reason: str = ""`
  - `task_queue.get_task(task_id: str) -> TaskRecord | None`
  - `task_queue.list_tasks(*, include_expired: bool = True, limit: int = 20) -> list[TaskRecord]`
  - `task_queue.cancel_task(task_id: str, *, reason: str = "cancelled by user", now: float | None = None) -> TaskRecord`
  - `cli_task.task_app` mounted as `gmd task`.

- [ ] **Step 1: Write failing tests in `tests/test_task_cli.py` (including Review Focus #2)**
- [ ] **Step 2: Run `pytest tests/test_task_cli.py -v` to verify failure**
- [ ] **Step 3: Implement `task_queue.py` extensions and `cli_task.py`**
- [ ] **Step 4: Run `pytest tests/test_task_cli.py -v` to verify pass**
- [ ] **Step 5: Commit**

---

### Task 7: `gmd doctor` Upgrades (MCP Registration, Funnel/Tunnel, Page Language)

**Files:**
- Modify: `src/gemdelegate/backend.py:456-492`
- Modify: `src/gemdelegate/doctor.py:33-207`
- Modify: `src/gemdelegate/cli.py:319-340`
- Test: `tests/test_doctor_checks.py`

**Interfaces:**
- Produces:
  - Normalized check dict in `doctor.py`: `{"name": str, "status": "pass"|"warn"|"fail"|"skip", "ok": bool, "detail": str, "hint": str}` where `ok = status != "fail"`.
  - `_check_mcp_registration(mcp_config_path: Path | None = None) -> dict[str, Any]`
  - `_check_tunnel_funnel(tunnel_url: str, *, transport: httpx.BaseTransport | None = None) -> dict[str, Any]`
  - `_check_gemini_language(lang: str | None) -> dict[str, Any]`

- [ ] **Step 1: Write failing tests in `tests/test_doctor_checks.py` (including Review Focus #5)**
- [ ] **Step 2: Run `pytest tests/test_doctor_checks.py -v` to verify failure**
- [ ] **Step 3: Implement `doctor.py` upgrades and CLI rendering**
- [ ] **Step 4: Run `pytest tests/test_doctor_checks.py -v` to verify pass**
- [ ] **Step 5: Commit**

---

### Task 8: Docs, Help Text, Changelog, and Full Suite Verification

**Files:**
- Modify: `src/gemdelegate/cli.py:74-78`
- Modify: `README.md`
- Create/Update: `CHANGELOG.md`

- [ ] **Step 1: Update `cli.py` help text, `README.md`, and `CHANGELOG.md`**
- [ ] **Step 2: Run `pytest -v && ruff check src tests`**
- [ ] **Step 3: Commit**
