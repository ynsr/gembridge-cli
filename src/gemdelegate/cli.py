"""cli.py: Typer CLI entrypoint, commands, schema, completions, and error envelope."""

from __future__ import annotations

import json
import os
import sys
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
import typer.completion
from typer._click.core import Abort as _ClickAbort
from typer._click.core import Exit as _ClickExit
from typer._click.exceptions import ClickException, NoArgsIsHelpError, UsageError

from . import __version__
from .browser_cdp import close_profile_browser, is_cdp_endpoint_alive
from .cli_catalog import register_cli_help_catalog
from .cli_help import RichHelpGroup
from .cli_profile import (
    PROFILE_COLUMNS,
    JsonFlag,
    NoColor,
    OutputOpt,
    complete_profiles,
    is_no_color,
    profile_app,
)
from .config import Config, load_config, resolve_profile_dir
from .doctor import run_doctor
from .errors import EXIT_ERROR, GemdelegateError
from .locking import active_slot_count, read_browser_metadata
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
from .safety import read_identity_marker
from .timezone import resolve_expected_country, resolve_expected_timezone, verify_timezone


class Shell(StrEnum):
    bash = "bash"
    zsh = "zsh"
    fish = "fish"


app = typer.Typer(
    name="gemdelegate",
    cls=RichHelpGroup,
    add_completion=False,
    no_args_is_help=True,
    pretty_exceptions_enable=False,
    context_settings={"help_option_names": ["-h", "--help"]},
    help=(
        "CLI bridge to Gemini Web via standalone Chrome/Chromium/Brave + loopback CDP.\n\n"
        "Exit codes: 0 success, 1 error, 2 usage/config, 3 network/proxy, 4 partial, "
        "5 needs_human, 6 rate_limited."
    ),
)
app.add_typer(profile_app, name="profile")

browser_app = typer.Typer(
    cls=RichHelpGroup,
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="Inspect and stop long-lived profile browser processes.",
)
app.add_typer(browser_app, name="browser")

completions_app = typer.Typer(
    cls=RichHelpGroup,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="Generate shell completion scripts.",
)
app.add_typer(completions_app, name="completions")


def _print_version(value: bool) -> None:
    if value:
        print(f"gemdelegate {__version__}")
        raise typer.Exit()


@app.callback()
def _globals(
    version: Annotated[
        bool, typer.Option("--version", callback=_print_version, is_eager=True, help="Print version and exit")
    ] = False,
    verbose: Annotated[
        bool, typer.Option("--verbose", "-v", help="Verbose stderr logs", envvar="GEMDELEGATE_VERBOSE")
    ] = False,
    quiet: Annotated[
        bool, typer.Option("--quiet", "-q", help="Suppress hints in errors", envvar="GEMDELEGATE_QUIET")
    ] = False,
    no_input: Annotated[
        bool, typer.Option("--no-input", help="Never prompt; fail instead", envvar="GEMDELEGATE_NO_INPUT")
    ] = False,
    no_color: NoColor = False,
) -> None:
    for flag, var in (
        (verbose, "GEMDELEGATE_VERBOSE"),
        (quiet, "GEMDELEGATE_QUIET"),
        (no_input, "GEMDELEGATE_NO_INPUT"),
    ):
        if flag:
            os.environ[var] = "1"


@app.command("ask")
def ask_cmd(
    prompt: Annotated[str | None, typer.Argument(help="Prompt text (or pipe via stdin / --file)")] = None,
    file: Annotated[
        Path | None,
        typer.Option("--file", "-f", "--prompt-file", help="Read prompt from file"),
    ] = None,
    repo: Annotated[
        Path | None,
        typer.Option("--repo", "--repo-path", help="Repository path for prompt prefix"),
    ] = None,
    no_prefix: Annotated[bool, typer.Option("--no-prefix", help="Disable repo context prefix")] = False,
    profile: Annotated[
        str | None,
        typer.Option("--profile", "-p", help="Profile name", autocompletion=complete_profiles),
    ] = None,
    model: Annotated[str | None, typer.Option("--model", "-m", help="Gemini model name")] = None,
    chat_url: Annotated[str | None, typer.Option("--chat-url", help="Existing Gemini chat URL")] = None,
    proxy: Annotated[str | None, typer.Option("--proxy", help="Proxy URL override")] = None,
    timezone: Annotated[str | None, typer.Option("--timezone", help="Expected IANA timezone")] = None,
    refresh_timezone: Annotated[bool, typer.Option("--refresh-timezone", help="Bypass GeoIP timezone cache")] = False,
    timeout: Annotated[float | None, typer.Option("--timeout", help="Response timeout in seconds")] = None,
    headed: Annotated[
        bool | None,
        typer.Option("--headed/--headless", help="Run visible (default) or headless browser"),
    ] = None,
    stream: Annotated[bool, typer.Option("--stream", help="Stream response deltas")] = False,
    output: OutputOpt = None,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Send a prompt to Gemini Web and print the response."""
    cfg = load_config()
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
        no_input=bool(os.environ.get("GEMDELEGATE_NO_INPUT")),
        profile_name=profile,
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
        emit_ask_result(result, fmt, no_color=is_no_color())


@app.command("login")
def login_cmd(
    profile: Annotated[
        str | None, typer.Option("--profile", "-p", help="Profile name", autocompletion=complete_profiles)
    ] = None,
    expected_email: Annotated[
        str | None, typer.Option("--expected-email", help="Expected Google side-account email for identity guard")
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
    email = expected_email
    if not email:
        existing = read_identity_marker(pdir)
        if existing is not None:
            email = existing.expected_email
        elif not os.environ.get("GEMDELEGATE_NO_INPUT") and sys.stdin.isatty():
            email = typer.prompt(f"Expected Google side-account email for profile '{name}'").strip()
        else:
            raise GemdelegateError(
                "INVALID_INPUT",
                "expected side-account email is required to record the profile identity marker",
                f"pass --expected-email <email> to `gmd login --profile {name}`",
            )
    proxy_url = resolve_proxy_url(proxy, prof, cfg)
    verify_proxy_running(proxy_url, timeout_s=cfg.proxy.connect_timeout_s)
    expected_tz = resolve_expected_timezone(timezone, prof, cfg)
    expected_country = resolve_expected_country(prof, cfg)
    tz_res = verify_timezone(proxy_url, expected_tz, cfg, expected_country=expected_country, refresh=refresh_timezone)
    run_login(
        name,
        pdir,
        proxy_url=proxy_url,
        timezone=tz_res.active_tz,
        max_concurrency=prof.max_concurrency,
        timeout_s=timeout if timeout is not None else float(cfg.limits.login_timeout_s),
        browser_binary=prof.browser_binary,
        extra_args=prof.extra_args,
        password_store=prof.password_store,
        expected_email=email,
    )
    if as_json:
        print(json.dumps({"profile": name, "authenticated": True, "timezone": tz_res.active_tz, "identity": email}))
    else:
        print(f"Authenticated profile '{name}' (timezone={tz_res.active_tz}, identity={email}).")


@app.command("status")
def status_cmd(
    profile: Annotated[
        str | None, typer.Option("--profile", "-p", help="Profile name", autocompletion=complete_profiles)
    ] = None,
    proxy: Annotated[str | None, typer.Option("--proxy", help="Proxy URL override")] = None,
    timezone: Annotated[str | None, typer.Option("--timezone", help="Expected IANA timezone")] = None,
    refresh_timezone: Annotated[bool, typer.Option("--refresh-timezone", help="Bypass GeoIP timezone cache")] = False,
    output: OutputOpt = None,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Check proxy, timezone, authentication, and active slots for a profile."""
    cfg = load_config()
    res = execute_status(
        cfg,
        profile_name=profile,
        cli_proxy=proxy,
        cli_timezone=timezone,
        refresh_timezone=refresh_timezone,
    )
    fmt = (output or ("json" if as_json else "table")).lower()
    if fmt == "json":
        print(json.dumps(res._asdict(), indent=2))
    else:
        emit_records([res._asdict()], fmt, no_color=is_no_color())


@app.command("doctor")
def doctor_cmd(
    refresh_timezone: Annotated[bool, typer.Option("--refresh-timezone", help="Bypass GeoIP timezone cache")] = False,
    output: OutputOpt = None,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Self-check dependencies, config, proxy, timezone, and auth (prints status: ok|missing)."""
    cfg = load_config()
    ok, checks = run_doctor(cfg, refresh_timezone=refresh_timezone)
    status = "ok" if ok else "missing"
    emit_json = as_json or (output or "").strip().lower() == "json"
    if emit_json:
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
        "name": "gemdelegate",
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


@browser_app.command("status")
def browser_status_cmd(
    profile: Annotated[
        str | None,
        typer.Option("--profile", "-p", help="Profile name (omit for all)", autocompletion=complete_profiles),
    ] = None,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Show running CDP browser status for one or all configured profiles."""
    cfg = load_config()
    if profile is not None:
        if profile not in cfg.profiles:
            raise GemdelegateError(
                "PROFILE_NOT_FOUND",
                f"profile {profile!r} does not exist",
                "run `gmd profile list` to see available profiles",
            )
        targets = [(profile, cfg.profiles[profile])]
    else:
        targets = list(cfg.profiles.items())

    rows: list[dict[str, Any]] = []
    for name, prof in targets:
        pdir = resolve_profile_dir(name, prof)
        meta = read_browser_metadata(pdir)
        cdp_alive = is_cdp_endpoint_alive(meta.ws_url) if meta is not None else False
        rows.append(
            {
                "profile": name,
                "running": meta is not None,
                "pid": meta.pid if meta is not None else None,
                "headed": meta.headed if meta is not None else None,
                "cdp_alive": cdp_alive,
                "proxy_url": meta.proxy_url if meta is not None else "",
                "timezone": meta.timezone if meta is not None else "",
                "active_slots": active_slot_count(pdir, prof.max_concurrency),
            }
        )
    if as_json:
        print(json.dumps(rows, indent=2))
    elif not rows:
        print("No profiles configured.")
    else:
        emit_records(rows, "table", no_color=is_no_color())


@browser_app.command("stop")
def browser_stop_cmd(
    profile: Annotated[
        str | None,
        typer.Option("--profile", "-p", help="Profile name", autocompletion=complete_profiles),
    ] = None,
    stop_all: Annotated[
        bool,
        typer.Option("--all", help="Stop browsers for all configured profiles"),
    ] = False,
    as_json: JsonFlag = False,
    no_color: NoColor = False,
) -> None:
    """Stop the long-lived CDP browser process for a profile (or all profiles)."""
    cfg = load_config()
    if stop_all:
        targets = list(cfg.profiles.items())
    elif profile is not None:
        if profile not in cfg.profiles:
            raise GemdelegateError(
                "PROFILE_NOT_FOUND",
                f"profile {profile!r} does not exist",
                "run `gmd profile list` to see available profiles",
            )
        targets = [(profile, cfg.profiles[profile])]
    elif cfg.default_profile and cfg.default_profile in cfg.profiles:
        targets = [(cfg.default_profile, cfg.profiles[cfg.default_profile])]
    else:
        raise GemdelegateError(
            "NO_PROFILE_AVAILABLE",
            "no profile specified and no default profile configured",
            "pass --profile <name> or --all",
        )

    results: list[dict[str, Any]] = []
    for name, prof in targets:
        pdir = resolve_profile_dir(name, prof)
        was_running = read_browser_metadata(pdir) is not None
        close_profile_browser(pdir)
        results.append({"profile": name, "stopped": was_running})

    if as_json:
        print(json.dumps(results, indent=2))
    elif not results:
        print("No profiles configured.")
    else:
        for item in results:
            if item["stopped"]:
                print(f"Stopped browser for '{item['profile']}'.")
            else:
                print(f"Browser for '{item['profile']}' was not running.")


@completions_app.command("show")
def completions_show(
    shell: Annotated[Shell, typer.Argument(help="Shell type (bash|zsh|fish)")],
) -> None:
    """Print shell completion script for bash, zsh, or fish."""
    script = typer.completion.get_completion_script(
        prog_name="gemdelegate",
        complete_var="_GEMDELEGATE_COMPLETE",
        shell=shell.value,
    )
    print(script)


register_cli_help_catalog()


def _want_json_error() -> bool:
    if not sys.stderr.isatty():
        return True
    if "--json" in sys.argv:
        return True
    if os.environ.get("GEMDELEGATE_OUTPUT", "").strip().lower() in {"json", "jsonl"}:
        return True
    for idx, arg in enumerate(sys.argv):
        if arg in {"-o", "--output"} and idx + 1 < len(sys.argv):
            if sys.argv[idx + 1].strip().lower() in {"json", "jsonl"}:
                return True
        elif arg.startswith(("-o=", "--output=")):
            if arg.split("=", 1)[1].strip().lower() in {"json", "jsonl"}:
                return True
    return False


def _fail(err: GemdelegateError) -> None:
    if os.environ.get("GEMDELEGATE_QUIET"):
        err = GemdelegateError(err.code, err.message, "", exit_code=err.exit_code)
    emit_error(err, json_mode=_want_json_error(), no_color=is_no_color())
    raise SystemExit(err.exit_code)


def main() -> None:
    """Console entrypoint with structured error handling."""
    typer.completion.completion_init()
    try:
        rv = app(standalone_mode=False)
        if isinstance(rv, int) and rv != 0:
            raise SystemExit(rv)
    except (_ClickExit, typer.Exit) as exc:
        raise SystemExit(getattr(exc, "exit_code", 0)) from exc
    except NoArgsIsHelpError:
        _fail(GemdelegateError("INVALID_INPUT", "no command given", "run `gemdelegate --help` for usage"))
    except UsageError as exc:
        _fail(
            GemdelegateError(
                "INVALID_INPUT", str(exc).strip() or "invalid usage", "run `gemdelegate --help` for usage"
            )
        )
    except ClickException as exc:
        _fail(GemdelegateError("INVALID_INPUT", str(exc).strip() or "command error", "run `gemdelegate --help`"))
    except (typer.Abort, _ClickAbort, EOFError):
        _fail(GemdelegateError("INVALID_INPUT", "aborted", "", exit_code=EXIT_ERROR))
    except GemdelegateError as exc:
        _fail(exc)
    except KeyboardInterrupt:
        raise SystemExit(130) from None
    except Exception as exc:
        if os.environ.get("GEMDELEGATE_VERBOSE"):
            import traceback

            traceback.print_exc(file=sys.stderr)
        _fail(
            GemdelegateError(
                "INTERNAL_ERROR", str(exc) or repr(exc), "re-run with -v for a traceback", exit_code=EXIT_ERROR
            )
        )
