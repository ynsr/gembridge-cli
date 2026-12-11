# gemdelegate

CLI bridge to Gemini Web (`gemini.google.com`) via a standalone Chrome/Chromium/Brave process controlled over loopback CDP (`connect_over_cdp`), with standalone headed login (no CDP flags), mandatory proxy, and GeoIP timezone verification.

## Install

```bash
./install.sh     # uv tool install --editable . + shell completions + cli-hub register (idempotent)
./uninstall.sh   # reverses install.sh
```

Dev: `uv sync` (venv + deps), then `make check` (`ruff`, `mypy`, `pytest --cov`, `scripts/verify-cli`).
Tests run offline with mocked browser/network transports.

## Quick start

```bash
gemdelegate profile add work --type paid               # create a profile
gemdelegate login --profile work                       # open headed browser to sign in
gemdelegate doctor                                     # check environment and profiles (status: ok|missing)
gemdelegate ask 'Explain this diff'                    # send a prompt
gemdelegate ask --prompt-file prompt.txt --output json # read prompt from file, emit JSON
gemdelegate status --json                              # inspect proxy, timezone, auth, and slot status
gemdelegate profile list                               # list configured profiles
gemdelegate profile use work                           # set default profile
gemdelegate profile remove work --dry-run              # preview removal; add --yes to execute
gemdelegate schema                                     # emit JSON Schema for config and result types
gemdelegate completions show bash                      # bash|zsh|fish (also installed by install.sh)
```

## Commands

- `ask` — Send a prompt to Gemini Web (`--file`/`-f`/`--prompt-file`, `--repo`/`--repo-path`, `--profile`/`-p`, `--model`/`-m`, `--stream`, `--output`/`-o`, `--json`).
- `login` — Open a headed browser to authenticate a profile (`--profile`/`-p`, `--expected-email`, `--proxy`, `--timezone`, `--timeout`).
- `status` — Inspect proxy, timezone, auth, and slot status (`--profile`/`-p`, `--output`/`-o`, `--json`).
- `doctor` — Run health checks (`--output`/`-o`, `--json`, `--refresh-timezone`).
- `schema` — Emit JSON Schema for config and result types.
- `profile` — Manage profiles (`add`, `list`, `show`, `use`, `rotate`, `resume`, `remove`).
- `completions` — Generate shell completion scripts (`show bash|zsh|fish`).

## Contract

- stdout carries data only; logs, prompts, and errors go to stderr.
- Output formats: `--output text|markdown|json|csv|tsv` (`--json` alias for JSON).
- Help modes: `-h`/`--help` prints plain-text agent help; `-hc`/`--help-compact` prints Rich compact help; `--help-json` emits JSON. Override with `GEMDELEGATE_HELP=full|compact`.
- Exit codes: `0` success · `1` error · `2` usage/config · `3` network/proxy · `4` partial · `5` `NEEDS_HUMAN` · `6` `RATE_LIMITED`.
- `NO_COLOR`, `TERM=dumb`, and `--no-color` suppress styling.
- Config directory defaults to platformdirs user config dir; override with `GEMDELEGATE_CONFIG_DIR`.
