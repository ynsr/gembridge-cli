"""cli.py: Typer CLI entrypoint, commands, schema, completions, and error envelope."""

from __future__ import annotations

import json
import os
import sys
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, cast

import typer
import typer.completion
from typer._click.core import Abort as _ClickAbort
from typer._click.core import Exit as _ClickExit
from typer._click.exceptions import ClickException, NoArgsIsHelpError, UsageError

from . import __version__
from .cli_help import GroupMeta, HelpMeta, RichHelpGroup, register_help_catalog
from .config import (
    Config,
    ProfileType,
    add_profile,
    load_config,
    remove_profile,
    resolve_profile_dir,
    use_profile,
)
from .doctor import run_doctor
from .errors import EXIT_ERROR, GembridgeError
from .login import run_login
from .output import (
    emit_ask_result,
    emit_error,
    emit_records,
    emit_stream_delta,
    emit_stream_done,
    emit_stream_start,
    resolve_output_format,
)
from .pool import resolve_profile_for_status
from .proxy import resolve_proxy_url, verify_proxy_running
from .runner import AskResult, StatusResult, execute_ask, execute_status
from .timezone import resolve_expected_timezone, verify_timezone

PROFILE_COLUMNS = ["name", "type", "default_model", "max_concurrency", "enabled", "user_data_dir"]


class Shell(StrEnum):
    bash = "bash"
    zsh = "zsh"
    fish = "fish"


app = typer.Typer(
    name="gembridge",
    cls=RichHelpGroup,
    add_completion=False,
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    context_settings={"help_option_names": ["-h", "--help"]},
    help=(
        "CLI bridge to Gemini Web via Playwright with proxy, timezone, and profile pool support.\n\n"
        "Exit codes: 0 success, 1 error, 2 usage, 3 network/auth, 4 partial."
    ),
)

profile_app = typer.Typer(
    cls=RichHelpGroup,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="Manage Gemini browser profiles.",
)
app.add_typer(profile_app, name="profile")

completions_app = typer.Typer(
    cls=RichHelpGroup,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="Generate shell completion scripts.",
)
app.add_typer(completions_app, name="completions")


def _complete_profiles(incomplete: str = "") -> list[str]:
    try:
        cfg = load_config()
        return [name for name in cfg.profiles if name.startswith(incomplete)]
    except Exception:
        return []


def _is_no_color() -> bool:
    return bool(os.environ.get("NO_COLOR")) or os.environ.get("TERM") == "dumb"


def _set_no_color(value: bool) -> None:
    if value:
        os.environ["NO_COLOR"] = "1"


def _print_version(value: bool) -> None:
    if value:
        print(f"gembridge {__version__}")
        raise typer.Exit()


def _parse_profile_type(value: str | None) -> ProfileType | None:
    if value is None:
        return None
    low = value.strip().lower()
    if low not in {"free", "paid"}:
        raise GembridgeError("INVALID_INPUT", f"invalid profile type {value!r}", "use 'free' or 'paid'")
    return cast(ProfileType, low)


NoColor = Annotated[
    bool,
    typer.Option(
        "--no-color", callback=_set_no_color, is_eager=True, help="Disable styling (honors NO_COLOR/TERM=dumb)"
    ),
]
OutputOpt = Annotated[str | None, typer.Option("--output", "-o", help="Output format", envvar="GEMBRIDGE_OUTPUT")]
JsonFlag = Annotated[bool, typer.Option("--json", help="Emit JSON output")]


@app.callback()
def _globals(
    version: Annotated[
        bool, typer.Option("--version", callback=_print_version, is_eager=True, help="Print version and exit")
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Verbose stderr logs", envvar="GEMBRIDGE_VERBOSE")
    ] = False,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Suppress hints in errors", envvar="GEMBRIDGE_QUIET")
    ] = False,
    no_input: Annotated[
        bool, typer.Option("--no-input", help="Never prompt; fail instead", envvar="GEMBRIDGE_NO_INPUT")
    ] = False,
    no_color: NoColor = False,
) -> None:
    for flag, var in ((verbose, "GEMBRIDGE_VERBOSE"), (quiet, "GEMBRIDGE_QUIET"), (no_input, "GEMBRIDGE_NO_INPUT")):
        if flag:
            os.environ[var] = "1"


@app.command("ask")
def ask_cmd(
    prompt: Annotated[str | None, typer.Argument(help="Prompt text (or pipe via stdin / --file)")] = None,
    file: Annotated[Path | None, typer.Option("--file", "-f", help="Read prompt from file")] = None,
    repo: Annotated[Path | None, typer.Option("--repo", help="Repository path for prompt prefix")] = None,
    no_prefix: Annotated[bool, typer.Option("--no-prefix", help="Disable repo context prefix")] = False,
    profile: Annotated[
        str | None, typer.Option("--profile", "-p", help="Profile name", autocompletion=_complete_profiles)
    ] = None,
    profile_type: Annotated[str | None, typer.Option("--type", help="Profile type filter (free|paid)")] = None,
    model: Annotated[str | None, typer.Option("--model", "-m", help="Gemini model name")] = None,
    chat_url: Annotated[str | None, typer.Option("--chat-url", help="Existing Gemini chat URL")] = None,
    proxy: Annotated[str | None, typer.Option("--proxy", help="Proxy URL override")] = None,
    timezone: Annotated[str | None, typer.Option("--timezone", help="Expected IANA timezone")] = None,
    refresh_timezone: Annotated[bool, typer.Option("--refresh-timezone", help="Bypass GeoIP timezone cache")] = False,
    timeout: Annotated[float | None, typer.Option("--timeout", help="Response timeout in seconds")] = None,
    headed: Annotated[bool, typer.Option("--headed", help="Launch visible browser window")] = False,
    stream: Annotated[bool, typer.Option("--stream", help="Stream response deltas")] = False,
    output: OutputOpt = None,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Send a prompt to Gemini Web and print the response."""
    cfg = load_config()
    ptype = _parse_profile_type(profile_type)
    fmt = resolve_output_format(output, as_json, stream, sys.stdout.isatty())
    seq = 0

    def _on_start(mdl: str | None, prof: str, pt: str, rp: str | None) -> None:
        if stream:
            emit_stream_start(model=mdl, profile=prof, profile_type=pt, repo_path=rp, fmt=fmt)

    def _on_delta(chunk: str) -> None:
        nonlocal seq
        if stream:
            seq += 1
            emit_stream_delta(chunk, seq=seq, fmt=fmt)

    result = execute_ask(
        cfg,
        prompt_arg=prompt,
        prompt_file=file,
        repo_path=repo,
        no_prefix=no_prefix,
        no_input=bool(os.environ.get("GEMBRIDGE_NO_INPUT")),
        profile_name=profile,
        profile_type=ptype,
        cli_model=model,
        chat_url=chat_url,
        cli_proxy=proxy,
        cli_timezone=timezone,
        refresh_timezone=refresh_timezone,
        timeout_s=timeout,
        headed=headed,
        on_start=_on_start if stream else None,
        on_delta=_on_delta if stream else None,
    )
    if stream:
        emit_stream_done(result, fmt=fmt)
    else:
        emit_ask_result(result, fmt, no_color=_is_no_color())


@app.command("login")
def login_cmd(
    profile: Annotated[
        str | None, typer.Option("--profile", "-p", help="Profile name", autocompletion=_complete_profiles)
    ] = None,
    proxy: Annotated[str | None, typer.Option("--proxy", help="Proxy URL override")] = None,
    timezone: Annotated[str | None, typer.Option("--timezone", help="Expected IANA timezone")] = None,
    refresh_timezone: Annotated[bool, typer.Option("--refresh-timezone", help="Bypass GeoIP timezone cache")] = False,
    timeout: Annotated[float | None, typer.Option("--timeout", help="Login timeout in seconds")] = None,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Open a headed browser to sign in to Gemini for a profile."""
    cfg = load_config()
    name, prof, pdir = resolve_profile_for_status(cfg, profile_name=profile)
    proxy_url = resolve_proxy_url(proxy, prof, cfg)
    verify_proxy_running(proxy_url, timeout_s=cfg.proxy.connect_timeout_s)
    expected_tz = resolve_expected_timezone(timezone, prof, cfg)
    tz_res = verify_timezone(proxy_url, expected_tz, cfg, refresh=refresh_timezone)
    run_login(
        name,
        pdir,
        proxy_url=proxy_url,
        timezone=tz_res.active_tz,
        max_concurrency=prof.max_concurrency,
        timeout_s=timeout if timeout is not None else float(cfg.limits.login_timeout_s),
        browser_binary=prof.browser_binary,
        extra_args=prof.extra_args,
    )
    if as_json:
        print(json.dumps({"profile": name, "authenticated": True, "timezone": tz_res.active_tz}))
    else:
        print(f"Authenticated profile '{name}' (timezone={tz_res.active_tz}).")


@app.command("status")
def status_cmd(
    profile: Annotated[
        str | None, typer.Option("--profile", "-p", help="Profile name", autocompletion=_complete_profiles)
    ] = None,
    profile_type: Annotated[str | None, typer.Option("--type", help="Profile type filter (free|paid)")] = None,
    proxy: Annotated[str | None, typer.Option("--proxy", help="Proxy URL override")] = None,
    timezone: Annotated[str | None, typer.Option("--timezone", help="Expected IANA timezone")] = None,
    refresh_timezone: Annotated[bool, typer.Option("--refresh-timezone", help="Bypass GeoIP timezone cache")] = False,
    output: OutputOpt = None,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Check proxy, timezone, authentication, and active slots for a profile."""
    cfg = load_config()
    ptype = _parse_profile_type(profile_type)
    res = execute_status(
        cfg,
        profile_name=profile,
        profile_type=ptype,
        cli_proxy=proxy,
        cli_timezone=timezone,
        refresh_timezone=refresh_timezone,
    )
    fmt = (output or ("json" if as_json else "table")).lower()
    if fmt == "json":
        print(json.dumps(res._asdict(), indent=2))
    else:
        emit_records([res._asdict()], fmt, no_color=_is_no_color())


@app.command("doctor")
def doctor_cmd(
    refresh_timezone: Annotated[bool, typer.Option("--refresh-timezone", help="Bypass GeoIP timezone cache")] = False,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Self-check dependencies, config, proxy, timezone, and auth (prints status: ok|missing)."""
    cfg = load_config()
    ok, checks = run_doctor(cfg, refresh_timezone=refresh_timezone)
    status = "ok" if ok else "missing"
    if as_json:
        print(json.dumps({"status": status, "checks": checks}, indent=2))
    else:
        print(f"status: {status}")
        for chk in checks:
            tag = "OK" if chk["ok"] else "FAIL"
            print(f"  {tag} {chk['name']}: {chk['detail']}")
    if not ok:
        raise typer.Exit(code=EXIT_ERROR)


@app.command("schema")
def schema_cmd(no_color: NoColor = False) -> None:
    """Output JSON Schema for config, ask/status results, and field discovery."""
    payload: dict[str, Any] = {
        "name": "gembridge",
        "version": __version__,
        "config_schema": Config.model_json_schema(),
        "ask_result_fields": list(AskResult._fields),
        "status_result_fields": list(StatusResult._fields),
        "field_discovery": {
            "profiles": list(PROFILE_COLUMNS),
            "ask": list(AskResult._fields),
            "status": list(StatusResult._fields),
        },
    }
    print(json.dumps(payload, indent=2))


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
        }
        for name, prof in cfg.profiles.items()
    ]
    fmt = (output or ("json" if as_json else "table")).lower()
    emit_records(rows, fmt, columns=PROFILE_COLUMNS, no_color=_is_no_color())


@profile_app.command("show")
def profile_show(
    name: Annotated[str, typer.Argument(help="Profile name", autocompletion=_complete_profiles)],
    output: OutputOpt = None,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Show details for a single profile."""
    cfg = load_config()
    if name not in cfg.profiles:
        raise GembridgeError("PROFILE_NOT_FOUND", f"profile {name!r} does not exist", "run `gembridge profile list`")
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
        "user_data_dir": str(resolve_profile_dir(name, prof)),
    }
    fmt = (output or ("json" if as_json else "table")).lower()
    if fmt == "json":
        print(json.dumps(record, indent=2))
    else:
        emit_records([record], fmt, no_color=_is_no_color())


@profile_app.command("add")
def profile_add(
    name: Annotated[str, typer.Argument(help="Profile name")],
    profile_type: Annotated[str, typer.Option("--type", help="Profile type (free|paid)")] = "free",
    model: Annotated[str | None, typer.Option("--model", "-m", help="Default Gemini model")] = None,
    proxy: Annotated[str | None, typer.Option("--proxy", help="Profile proxy override")] = None,
    timezone: Annotated[str | None, typer.Option("--timezone", help="Profile timezone override")] = None,
    max_concurrency: Annotated[
        int, typer.Option("--max-concurrency", min=1, max=3, help="Max concurrent slots (1..3)")
    ] = 3,
    user_data_dir: Annotated[str, typer.Option("--user-data-dir", help="Custom browser profile directory")] = "",
    browser_binary: Annotated[str, typer.Option("--browser-binary", help="Custom browser binary path")] = "",
    set_default: Annotated[bool, typer.Option("--default", help="Set as default profile")] = False,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Add a new browser profile."""
    ptype = _parse_profile_type(profile_type)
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
    name: Annotated[str, typer.Argument(help="Profile name", autocompletion=_complete_profiles)],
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
    name: Annotated[
        str | None, typer.Argument(help="Profile name to remove", autocompletion=_complete_profiles)
    ] = None,
    delete_data: Annotated[bool, typer.Option("--delete-data", help="Also delete browser user_data_dir")] = False,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Preview removal without making changes")] = False,
    yes: Annotated[bool, typer.Option("--yes", "--force", help="Confirm removal without prompting")] = False,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Remove a profile (--dry-run previews; --yes/--force executes)."""
    if name is None:
        raise GembridgeError(
            "INVALID_INPUT",
            "profile name is required",
            "run `gembridge profile remove <name> --dry-run` (see `gembridge profile list`)",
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
        raise GembridgeError(
            "INVALID_INPUT",
            f"refusing to remove profile {name!r} without --yes/--force",
            "pass --dry-run to preview or --yes to confirm",
        )
    _, removed_dir = remove_profile(name, delete_data=delete_data)
    if as_json:
        print(json.dumps({"removed": name, "deleted_data_dir": str(removed_dir) if removed_dir else None}))
    else:
        print(f"Removed profile '{name}'.")


@completions_app.command("show")
def completions_show(
    shell: Annotated[Shell, typer.Argument(help="Shell type (bash|zsh|fish)")],
) -> None:
    """Print shell completion script for bash, zsh, or fish."""
    script = typer.completion.get_completion_script(
        prog_name="gembridge",
        complete_var="_GEMBRIDGE_COMPLETE",
        shell=shell.value,
    )
    print(script)


register_help_catalog(
    workflows=(
        ("First-Time Setup", "gembridge profile add work --type paid -> gembridge login -p work -> gembridge doctor"),
        ("Ask Gemini", "gembridge ask 'Explain this diff' --output json"),
    ),
    panel_order=("Core", "Management"),
    contract_gotchas=(
        ("Output:", "stdout carries data only; logs and errors go to stderr. Use --output json|csv|tsv|text|markdown."),
        (
            "Help mode:",
            "-h/--help prints agent-friendly plain text; -hc/--help-compact prints Rich help; --help-json emits JSON.",
        ),
        ("Exit codes:", "0=success | 1=error | 2=usage/config | 3=network/proxy/auth | 4=partial."),
    ),
    group_meta={
        "profile": GroupMeta(
            "Manage Gemini browser profiles.", "profile add -> profile list -> profile use -> profile remove"
        ),
        "completions": GroupMeta("Generate shell completion scripts.", "completions show bash|zsh|fish"),
    },
    help_meta={
        "ask": HelpMeta(
            summary="Send a prompt to Gemini Web and emit the response.",
            panel="Core",
            safety=("mutates-remote",),
            key_flags="--file/-f, --profile/-p, --model/-m, --stream, --output/-o, --json",
            examples=("gembridge ask 'Hello'", "gembridge ask -f prompt.txt --output json"),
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
            key_flags="--profile/-p, --output/-o, --json",
            examples=("gembridge status --json",),
        ),
        "doctor": HelpMeta(
            summary="Run health checks (prints status: ok|missing).",
            panel="Management",
            safety=("read-only",),
            key_flags="--json, --refresh-timezone",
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
            key_flags="--type, --model, --proxy, --default",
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
            examples=("gembridge profile remove demo --dry-run", "gembridge profile remove demo --yes"),
        ),
        "completions show": HelpMeta(
            summary="Print shell completion script.",
            safety=("read-only",),
            required="<shell> (bash|zsh|fish)",
            examples=("gembridge completions show bash",),
        ),
    },
)


def _want_json_error() -> bool:
    if not sys.stderr.isatty():
        return True
    return "--json" in sys.argv


def _fail(err: GembridgeError) -> None:
    if os.environ.get("GEMBRIDGE_QUIET"):
        err = GembridgeError(err.code, err.message, "", exit_code=err.exit_code)
    emit_error(err, json_mode=_want_json_error(), no_color=_is_no_color())
    raise SystemExit(err.exit_code)


def main() -> None:
    """Console entrypoint with structured error handling."""
    typer.completion.completion_init()
    try:
        app(standalone_mode=False)
    except (_ClickExit, typer.Exit) as exc:
        raise SystemExit(getattr(exc, "exit_code", 0)) from exc
    except NoArgsIsHelpError:
        _fail(GembridgeError("INVALID_INPUT", "no command given", "run `gembridge --help` for usage"))
    except UsageError as exc:
        _fail(GembridgeError("INVALID_INPUT", str(exc).strip() or "invalid usage", "run `gembridge --help` for usage"))
    except ClickException as exc:
        _fail(GembridgeError("INVALID_INPUT", str(exc).strip() or "command error", "run `gembridge --help`"))
    except (typer.Abort, _ClickAbort, EOFError):
        _fail(GembridgeError("INVALID_INPUT", "aborted", "", exit_code=EXIT_ERROR))
    except GembridgeError as exc:
        _fail(exc)
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except Exception as exc:
        if os.environ.get("GEMBRIDGE_VERBOSE"):
            import traceback

            traceback.print_exc(file=sys.stderr)
        _fail(
            GembridgeError(
                "INTERNAL_ERROR", str(exc) or repr(exc), "re-run with -v for a traceback", exit_code=EXIT_ERROR
            )
        )
