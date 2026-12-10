# gembridge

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
gembridge profile add work --type paid               # create a profile
gembridge login --profile work                       # open headed browser to sign in
gembridge doctor                                     # check environment and profiles (status: ok|missing)
gembridge ask 'Explain this diff'                    # send a prompt
gembridge ask --prompt-file prompt.txt --output json # read prompt from file, emit JSON
gembridge status --json                              # inspect proxy, timezone, auth, and slot status
gembridge profile list                               # list configured profiles
gembridge profile use work                           # set default profile
gembridge profile remove work --dry-run              # preview removal; add --yes to execute
gembridge schema                                     # emit JSON Schema for config and result types
gembridge completions show bash                      # bash|zsh|fish (also installed by install.sh)
```

## Commands

- `ask` — Send a prompt to Gemini Web (`--file`/`-f`/`--prompt-file`, `--repo`/`--repo-path`, `--profile`/`-p`, `--type`/`--profile-type`/`--tier`, `--model`/`-m`, `--stream`, `--output`/`-o`, `--json`).
- `login` — Open a headed browser to authenticate a profile (`--profile`/`-p`, `--proxy`, `--timezone`, `--timeout`).
- `status` — Inspect proxy, timezone, auth, and slot status (`--profile`/`-p`, `--type`/`--profile-type`/`--tier`, `--output`/`-o`, `--json`).
- `doctor` — Run health checks (`--output`/`-o`, `--json`, `--refresh-timezone`).
- `schema` — Emit JSON Schema for config and result types.
- `profile` — Manage profiles (`add`, `list`, `show`, `use`, `remove`).
- `completions` — Generate shell completion scripts (`show bash|zsh|fish`).

## Contract

- stdout carries data only; logs, prompts, and errors go to stderr.
- Output formats: `--output text|markdown|json|csv|tsv` (`--json` alias for JSON).
- Help modes: `-h`/`--help` prints plain-text agent help; `-hc`/`--help-compact` prints Rich compact help; `--help-json` emits JSON. Override with `GEMBRIDGE_HELP=full|compact`.
- Exit codes: `0` success · `1` error · `2` usage/config · `3` network/proxy/auth · `4` partial.
- `NO_COLOR`, `TERM=dumb`, and `--no-color` suppress styling.
- Config directory defaults to platformdirs user config dir; override with `GEMBRIDGE_CONFIG_DIR`.
