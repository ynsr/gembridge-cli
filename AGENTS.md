# Commands, architecture, and module map for AI agents working on gemdelegate.

Primary audience: Humans — colorful Rich compact help and readable responses by default, with --json/--help-json for agents.

## Build / test / run

```bash
env -u http_proxy -u https_proxy -u all_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY uv sync
make check     # ruff + mypy + pytest (>=75% cov) + scripts/verify-cli (probe: "profile list"; destructive: "profile remove demo")
uv run pytest -q
```

All default tests pass offline — Playwright and HTTP are mocked; live tests are marked `@pytest.mark.live`.

## Architecture

1. `cli.py` — Typer root app (`ask`, `login`, `status`, `doctor`, `schema`, `profile`, `completions`) and `main()` console entry with structured stderr error handling and exit codes `0/1/2/3/4/5/6` (`5=NEEDS_HUMAN`, `6=RATE_LIMITED`).
2. `cli_profile.py` — `profile` subcommand group (`add`, `list`, `show`, `use`, `rotate`, `resume`, `remove` with `--dry-run`/`--yes`).
3. `cli_catalog.py` & `cli_help.py` — Command metadata catalog, plain-text `full` help, Rich `compact` help, and `--help-json` rendering.
4. `config.py` — Pydantic v2 config & profile models stored under `GEMDELEGATE_CONFIG_DIR` (or platformdirs default).
5. `backend.py`, `browser_cdp.py` & `selectors.py` — Standalone Chrome/Chromium/Brave subprocess + Playwright CDP attach (`connect_over_cdp`) and DOM selectors.
6. `runner.py` & `prompt.py` — Prompt loading/repo context assembly and execution orchestration with pool slot acquisition.
7. `pool.py` & `locking.py` — Profile pool selection (`paid`/`free` tiers) and file-backed concurrency locks.
8. `proxy.py` & `timezone.py` — Proxy URL normalization/validation and IP-based timezone detection with caching.
9. `login.py` — Headed browser authentication flow for profiles.
10. `doctor.py` — Environment and profile health checks (`status: ok|missing`).
11. `output.py` & `errors.py` — Output formatting (`text`/`markdown`/`json`/`csv`/`tsv`), human vs agent error envelopes, and exit-code mapping.

## Conventions

- stdout carries data only; logs, prompts, and errors go to stderr.
- Delete superseded code instead of deprecating; keep every command within the documented exit codes and never accept secrets in CLI flags.
- **Calling agents MUST NEVER switch profiles on `RATE_LIMITED` (exit 6) or `NEEDS_HUMAN` (exit 5).** Stop and report to the human instead.

## CLI Help Contract

- `-h` / `--help` prints the plain-text agent-friendly `full` man-page; `-hc` / `--help-compact` (or `--help --compact`) prints the user-friendly `compact` help. Also support `--help-json` at root and subcommands. Override default mode with `GEMDELEGATE_HELP=full|compact`.
- Strict `full` section order (recursive & root-deduped): root (`NAME:` + `USAGE:` → `WORKFLOWS` → `COMMANDS` → `CONTRACT & GOTCHAS` with inline recovery hints in `Exit codes:`), group at any depth (`NAME:` + `USAGE:` → `SUBCOMMANDS` with child groups as 2-line stubs), leaf at any depth (`NAME:` + `USAGE:` → `SAFETY:` [`idempotent` for safe-to-retry mutations] [+ `| CONSTRAINTS:`] → optional `INPUT:` [required on JSON/YAML/DSL inputs, plus `field_discovery` / `schema` subcommand for dynamic values] → optional `OUTPUT:` → optional `ENV:` → `ARGUMENTS`/`OPTIONS` excluding `-h/--help` and root global flags → `EXAMPLES:`). Omit duplicated root `EXIT CODES:` on groups/leaves unless command-specific.
- One block per command: every direct subcommand gets its own entry in root `COMMANDS` / group `SUBCOMMANDS`, generated from the command tree/metadata (never hand-written, never merged as `a / b`, never omitted); root `COMMANDS` enforced by `scripts/verify-cli` check `1e`, group `SUBCOMMANDS` by generation/unit tests.
- Line/char budgets: root ≤120 lines / ≤12,000 chars, group ≤80 lines / ≤6,500 chars, leaf ≤55 lines / ≤4,500 chars. Any change adding/modifying commands, flags, workflows, or constraints MUST update `cli_help` metadata with sanitized examples and pass `pytest` + `scripts/verify-cli`.

## AI Rules Architecture

- `.agents/rules/` holds relative symlinks to nested `AGENTS.md` guides (single sources of truth).
- Scoped guides carry `trigger: glob` + `globs:` frontmatter; every nested `AGENTS.md` (except root index and `vendored/`) needs a matching symlink plus ≤12,000 chars per file including root — enforced by `tests/test_ai_rules.py` (skips until the first nested scope lands).
