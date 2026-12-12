#!/usr/bin/env bash
# Install gemdelegate (entrypoints: gmd, gemdelegate): uv-managed editable tool + completion file-drop + cli-hub register. Idempotent.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "$0")" && pwd)"
PKG="gemdelegate"
CMDS=("gmd" "gemdelegate")
command -v uv >/dev/null || { echo "uv is required: https://docs.astral.sh/uv/" >&2; exit 1; }

echo "==> Installing $PKG (editable; re-run to refresh)…"
env -u http_proxy -u https_proxy -u all_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY \
    uv tool install --force --editable "$REPO_DIR"

# Completion file-drop (pairs with uninstall.sh).
mkdir -p "$HOME/.local/share/bash-completion/completions" "$HOME/.config/fish/completions" "$HOME/.local/share/zsh/site-functions"
for TOOL in "${CMDS[@]}"; do
    "$TOOL" completions show bash > "$HOME/.local/share/bash-completion/completions/$TOOL"
    "$TOOL" completions show fish > "$HOME/.config/fish/completions/$TOOL.fish"
    "$TOOL" completions show zsh  > "$HOME/.local/share/zsh/site-functions/_$TOOL"
done
echo "zsh: add  fpath=(\"$HOME/.local/share/zsh/site-functions\" \$fpath)  BEFORE compinit in ~/.zshrc"

# ── Register with cli-hub (best-effort; never fails the install) ─────────────
if command -v cli-hub &>/dev/null; then
    VER="$(gmd --version 2>/dev/null | grep -m1 -oE '[0-9]+(\.[0-9]+)+' || true)"
    if [ -n "$VER" ]; then
        REPO_DIR_Q="$(printf '%q' "$REPO_DIR")"
        for TOOL in "${CMDS[@]}"; do
            cli-hub register "$TOOL" \
                --version "$VER" \
                --description "gemdelegate ($TOOL) — CLI bridge to Gemini Web via CDP/Playwright with proxy, timezone, and profile support." \
                --group "misc" \
                --source-path "$REPO_DIR" \
                --uninstall "uv tool uninstall $PKG" \
                --reinstall "uv tool install --editable $REPO_DIR_Q" \
                --yes || true
        done
    fi
fi

# ── Register gmd mcp-stdio in Antigravity mcp_config.json (best-effort) ──────
gmd setup || true

echo "==> Done. Try: gmd --help  (or: gemdelegate --help)"
