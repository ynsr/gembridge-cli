"""cli_catalog.py: help metadata catalog registration for gembridge CLI."""

from __future__ import annotations

from .cli_help import GroupMeta, HelpMeta, register_help_catalog


def register_cli_help_catalog() -> None:
    """Register workflows, panels, contract notes, and per-command help metadata."""
    register_help_catalog(
        workflows=(
            (
                "First-Time Setup",
                "gembridge profile add work --type paid -> gembridge login -p work -> gembridge doctor",
            ),
            ("Ask Gemini", "gembridge ask 'Explain this diff' --output json"),
        ),
        panel_order=("Core", "Management"),
        contract_gotchas=(
            (
                "Output:",
                "stdout carries data only; logs and errors go to stderr. Use --output json|csv|tsv|text|markdown.",
            ),
            (
                "Help mode:",
                "-h/--help prints agent-friendly plain text; -hc/--help-compact prints Rich help;"
                " --help-json emits JSON.",
            ),
            (
                "Exit codes:",
                "0=success | 1=error | 2=usage/config | 3=network/proxy/auth | 4=partial.",
            ),
        ),
        group_meta={
            "profile": GroupMeta(
                "Manage Gemini browser profiles.",
                "profile add | profile import-brave -> profile list -> profile use -> profile remove",
            ),
            "completions": GroupMeta(
                "Generate shell completion scripts.",
                "completions show bash|zsh|fish",
            ),
        },
        help_meta={
            "ask": HelpMeta(
                summary="Send a prompt to Gemini Web and emit the response.",
                panel="Core",
                safety=("mutates-remote",),
                key_flags=(
                    "--file/-f/--prompt-file, --repo/--repo-path, --profile/-p,"
                    " --type/--profile-type/--tier, --model/-m, --stream, --output/-o, --json"
                ),
                examples=(
                    "gembridge ask 'Hello'",
                    "gembridge ask --prompt-file prompt.txt --output json",
                ),
            ),
            "login": HelpMeta(
                summary="Open a headed browser to authenticate a profile.",
                panel="Core",
                safety=("mutates-local", "mutates-remote"),
                key_flags="--profile/-p, --proxy, --timezone, --timeout",
                examples=("gembridge login --profile work",),
            ),
            "status": HelpMeta(
                summary="Inspect proxy, timezone, auth, and slot status.",
                panel="Core",
                safety=("read-only",),
                key_flags="--profile/-p, --type/--profile-type/--tier, --output/-o, --json",
                examples=("gembridge status --json",),
            ),
            "doctor": HelpMeta(
                summary="Run health checks (prints status: ok|missing).",
                panel="Management",
                safety=("read-only",),
                key_flags="--output/-o, --json, --refresh-timezone",
                examples=("gembridge doctor --json",),
            ),
            "schema": HelpMeta(
                summary="Emit JSON Schema for config and result types.",
                panel="Management",
                safety=("read-only",),
                examples=("gembridge schema",),
            ),
            "profile": HelpMeta(summary="Manage browser profiles.", panel="Management"),
            "completions": HelpMeta(summary="Generate shell completion scripts.", panel="Management"),
            "profile list": HelpMeta(
                summary="List configured browser profiles.",
                safety=("read-only",),
                key_flags="--output/-o, --json",
                examples=("gembridge profile list -o csv",),
            ),
            "profile show": HelpMeta(
                summary="Show details for a profile.",
                safety=("read-only",),
                required="<name>",
                examples=("gembridge profile show work --json",),
            ),
            "profile add": HelpMeta(
                summary="Add a new browser profile.",
                safety=("mutates-local",),
                required="<name>",
                key_flags="--type, --model/-m/--default-model, --proxy, --default/--set-default",
                examples=("gembridge profile add work --type paid --default",),
            ),
            "profile use": HelpMeta(
                summary="Set the default profile.",
                safety=("mutates-local",),
                required="<name>",
                examples=("gembridge profile use work",),
            ),
            "profile remove": HelpMeta(
                summary="Remove a profile (--dry-run previews; --yes executes).",
                safety=("destructive", "mutates-local"),
                required="<name>",
                key_flags="--dry-run, --yes/--force, --delete-data",
                examples=(
                    "gembridge profile remove demo --dry-run",
                    "gembridge profile remove demo --yes",
                ),
            ),
            "profile import-brave": HelpMeta(
                summary="Clone a logged-in Brave profile into an isolated gembridge profile.",
                safety=("mutates-local",),
                key_flags="--list, --from/-s, --type, --model/-m, --overwrite, --default",
                examples=(
                    "gembridge profile import-brave --list",
                    "gembridge profile import-brave work --from 'Profile 2' --type paid --default",
                ),
            ),
            "completions show": HelpMeta(
                summary="Print shell completion script.",
                safety=("read-only",),
                required="<shell> (bash|zsh|fish)",
                examples=("gembridge completions show bash",),
            ),
        },
    )
