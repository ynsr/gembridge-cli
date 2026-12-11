"""cli_profile.py: profile management subcommands for gemdelegate CLI."""

from __future__ import annotations

import json
import os
from typing import Annotated, cast

import typer

from .cli_help import RichHelpGroup
from .config import (
    ProfileConfig,
    ProfileType,
    add_profile,
    load_config,
    remove_profile,
    resolve_profile_dir,
    use_profile,
)
from .errors import GemdelegateError
from .output import emit_records

PROFILE_COLUMNS = ["name", "type", "default_model", "max_concurrency", "enabled", "user_data_dir", "imported"]


def _is_imported_profile(prof: ProfileConfig) -> bool:
    """Return True for legacy profiles created by the removed import-brave command."""
    return prof.password_store == "auto" and "brave" in prof.browser_binary.lower()

profile_app = typer.Typer(
    cls=RichHelpGroup,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="Manage Gemini browser profiles.",
)


def complete_profiles(incomplete: str = "") -> list[str]:
    try:
        cfg = load_config()
        return [name for name in cfg.profiles if name.startswith(incomplete)]
    except Exception:
        return []


def is_no_color() -> bool:
    return bool(os.environ.get("NO_COLOR")) or os.environ.get("TERM") == "dumb"


def set_no_color(value: bool) -> None:
    if value:
        os.environ["NO_COLOR"] = "1"


def parse_profile_type(value: str | None) -> ProfileType | None:
    if value is None:
        return None
    low = value.strip().lower()
    if low not in {"free", "paid"}:
        raise GemdelegateError("INVALID_INPUT", f"invalid profile type {value!r}", "use 'free' or 'paid'")
    return cast(ProfileType, low)


NoColor = Annotated[
    bool,
    typer.Option(
        "--no-color",
        callback=set_no_color,
        is_eager=True,
        help="Disable styling (honors NO_COLOR/TERM=dumb)",
    ),
]
OutputOpt = Annotated[str | None, typer.Option("--output", "-o", help="Output format", envvar="GEMDELEGATE_OUTPUT")]
JsonFlag = Annotated[bool, typer.Option("--json", help="Emit JSON output")]


@profile_app.command("list")
def profile_list(
    output: OutputOpt = None,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """List configured browser profiles."""
    cfg = load_config()
    rows = [
        {
            "name": name,
            "type": prof.type,
            "default_model": prof.default_model or "",
            "max_concurrency": prof.max_concurrency,
            "enabled": prof.enabled,
            "user_data_dir": str(resolve_profile_dir(name, prof)),
            "imported": _is_imported_profile(prof),
        }
        for name, prof in cfg.profiles.items()
    ]
    fmt = (output or ("json" if as_json else "table")).lower()
    emit_records(rows, fmt, columns=PROFILE_COLUMNS, no_color=is_no_color())


@profile_app.command("show")
def profile_show(
    name: Annotated[str, typer.Argument(help="Profile name", autocompletion=complete_profiles)],
    output: OutputOpt = None,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Show details for a single profile."""
    cfg = load_config()
    if name not in cfg.profiles:
        raise GemdelegateError(
            "PROFILE_NOT_FOUND", f"profile {name!r} does not exist", "run `gemdelegate profile list`"
        )
    prof = cfg.profiles[name]
    record = {
        "name": name,
        "type": prof.type,
        "default_model": prof.default_model or "",
        "proxy": prof.proxy or cfg.proxy.url,
        "timezone": prof.timezone or cfg.proxy.timezone,
        "max_concurrency": prof.max_concurrency,
        "enabled": prof.enabled,
        "default": name == cfg.default_profile,
        "password_store": prof.password_store,
        "user_data_dir": str(resolve_profile_dir(name, prof)),
    }
    fmt = (output or ("json" if as_json else "table")).lower()
    if fmt == "json":
        print(json.dumps(record, indent=2))
    else:
        emit_records([record], fmt, no_color=is_no_color())


@profile_app.command("add")
def profile_add(
    name: Annotated[str, typer.Argument(help="Profile name")],
    profile_type: Annotated[str, typer.Option("--type", help="Profile type (free|paid)")] = "free",
    model: Annotated[
        str | None,
        typer.Option("--model", "-m", "--default-model", help="Default Gemini model"),
    ] = None,
    proxy: Annotated[str | None, typer.Option("--proxy", help="Profile proxy override")] = None,
    timezone: Annotated[str | None, typer.Option("--timezone", help="Profile timezone override")] = None,
    max_concurrency: Annotated[
        int, typer.Option("--max-concurrency", min=1, max=3, help="Max concurrent slots (1..3)")
    ] = 3,
    user_data_dir: Annotated[str, typer.Option("--user-data-dir", help="Custom browser profile directory")] = "",
    browser_binary: Annotated[str, typer.Option("--browser-binary", help="Custom browser binary path")] = "",
    set_default: Annotated[
        bool,
        typer.Option("--default", "--set-default", help="Set as default profile"),
    ] = False,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Add a new browser profile."""
    ptype = parse_profile_type(profile_type)
    assert ptype is not None
    cfg, prof_dir = add_profile(
        name,
        ptype,
        default_model=model,
        proxy=proxy,
        timezone=timezone,
        max_concurrency=max_concurrency,
        user_data_dir_override=user_data_dir,
        browser_binary=browser_binary,
        set_default=set_default,
    )
    if as_json:
        print(
            json.dumps(
                {"name": name, "type": ptype, "default": cfg.default_profile == name, "user_data_dir": str(prof_dir)}
            )
        )
    else:
        print(f"Added profile '{name}' ({ptype}) at {prof_dir}")


@profile_app.command("use")
def profile_use(
    name: Annotated[str, typer.Argument(help="Profile name", autocompletion=complete_profiles)],
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Set the default profile."""
    use_profile(name)
    if as_json:
        print(json.dumps({"default_profile": name}))
    else:
        print(f"Default profile set to '{name}'.")


@profile_app.command("remove")
def profile_remove(
    name: Annotated[str | None, typer.Argument(help="Profile name to remove", autocompletion=complete_profiles)] = None,
    delete_data: Annotated[bool, typer.Option("--delete-data", help="Also delete browser user_data_dir")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Preview removal without making changes")] = False,
    yes: Annotated[bool, typer.Option("--yes", "--force", help="Confirm removal without prompting")] = False,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Remove a profile (--dry-run previews; --yes/--force executes)."""
    if name is None:
        raise GemdelegateError(
            "INVALID_INPUT",
            "profile name is required",
            "run `gemdelegate profile remove <name> --dry-run` (see `gemdelegate profile list`)",
        )
    if dry_run:
        cfg = load_config()
        exists = name in cfg.profiles
        prof_dir = str(resolve_profile_dir(name, cfg.profiles[name])) if exists else ""
        if as_json:
            print(
                json.dumps(
                    {
                        "action": "remove",
                        "profile": name,
                        "exists": exists,
                        "delete_data": delete_data,
                        "user_data_dir": prof_dir,
                    }
                )
            )
        else:
            status_note = f"exists: true ({prof_dir})" if exists else "exists: false (nothing to remove)"
            print(f"dry-run: would remove profile '{name}' [{status_note}]")
        return
    if not yes:
        raise GemdelegateError(
            "INVALID_INPUT",
            f"refusing to remove profile {name!r} without --yes/--force",
            "pass --dry-run to preview or --yes to confirm",
        )
    _, removed_dir = remove_profile(name, delete_data=delete_data)
    if as_json:
        print(json.dumps({"removed": name, "deleted_data_dir": str(removed_dir) if removed_dir else None}))
    else:
        print(f"Removed profile '{name}'.")
