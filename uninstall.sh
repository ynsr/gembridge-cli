#!/usr/bin/env bash
# Uninstall gemdelegate (entrypoints: gmd, gemdelegate) — reverses install.sh. Idempotent: safe to re-run.
set -euo pipefail

PKG="gemdelegate"
CMDS=("gmd" "gemdelegate")
env -u http_proxy -u https_proxy -u all_proxy -u HTTP_PROXY -u HTTPS_PROXY -u ALL_PROXY \
    uv tool uninstall "$PKG" 2>/dev/null || echo "  (not installed: $PKG)"
for TOOL in "${CMDS[@]}"; do
    rm -f "$HOME/.local/share/bash-completion/completions/$TOOL" \
          "$HOME/.config/fish/completions/$TOOL.fish" \
          "$HOME/.local/share/zsh/site-functions/_$TOOL"
    command -v cli-hub &>/dev/null && cli-hub unregister "$TOOL" --yes 2>/dev/null || true
done
echo "  ✔ $PKG (gmd, gemdelegate) uninstalled."
