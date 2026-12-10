#!/usr/bin/env bash
# Install gembridge: uv-managed editable tool + completion file-drop + cli-hub register. Idempotent.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
TOOL="gembridge"
command -v uv >/dev/null || { echo "uv is required: https://docs.astral.sh/uv/" >&2; exit 1; }

echo "==> Installing $TOOL (editable; re-run to refresh)…"
env -u http_proxy -u https_proxy -u all_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY \
    uv tool install --force --editable "$REPO_DIR"

# Completion file-drop (pairs with uninstall.sh).
mkdir -p "$HOME/.local/share/bash-completion/completions" "$HOME/.config/fish/completions" "$HOME/.local/share/zsh/site-functions"
"$TOOL" completions show bash > "$HOME/.local/share/bash-completion/completions/$TOOL"
"$TOOL" completions show fish > "$HOME/.config/fish/completions/$TOOL.fish"
"$TOOL" completions show zsh  > "$HOME/.local/share/zsh/site-functions/_$TOOL"
echo "zsh: add  fpath=(\"$HOME/.local/share/zsh/site-functions\" \$fpath)  BEFORE compinit in ~/.zshrc"

# ── Register with cli-hub (best-effort; never fails the install) ─────────────
if command -v cli-hub &>/dev/null; then
    cli-hub register "$TOOL" \
        --version "$("$TOOL" --version 2>/dev/null | grep -m1 -oE '[0-9]+(\.[0-9]+)+')" \
        --description "gembridge — CLI bridge to Gemini Web via Playwright with proxy, timezone, and profile pool support." \
        --group "misc" \
        --source-path "$REPO_DIR" \
        --uninstall "uv tool uninstall $TOOL" \
        --reinstall "uv tool install --editable $REPO_DIR" \
        --yes || true
fi

echo "==> Done. Try: $TOOL --help"
