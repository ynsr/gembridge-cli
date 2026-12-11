"""acceptance.py: Host-side acceptance command runner and redacted retry prompt builder."""

from __future__ import annotations

import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from .dom_inspect import _redact

_TIMEOUT_EXIT_CODE = 124
_DEFAULT_MAX_OUTPUT_CHARS = 4000
_DEFAULT_MAX_ORIGINAL_CHARS = 4000


@dataclass(frozen=True)
class AcceptanceCommandResult:
    command: str
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_s: float


@dataclass(frozen=True)
class AcceptanceRunResult:
    passed: bool
    results: list[AcceptanceCommandResult]


def _coerce_text(raw: str | bytes | None) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return raw


def _bound_tail(text: str, max_chars: int) -> str:
    if max_chars <= 0 or len(text) <= max_chars:
        return text
    return "...[truncated]\n" + text[-max_chars:]


def run_acceptance_commands(
    commands: list[str],
    *,
    cwd: Path,
    timeout_s: float,
) -> AcceptanceRunResult:
    """Run acceptance shell commands deterministically; stop on first failure."""
    results: list[AcceptanceCommandResult] = []
    for cmd in commands:
        start = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                shell=True,
                cwd=cwd,
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            duration_s = round(time.monotonic() - start, 3)
            res = AcceptanceCommandResult(
                command=cmd,
                exit_code=proc.returncode,
                stdout=proc.stdout or "",
                stderr=proc.stderr or "",
                timed_out=False,
                duration_s=duration_s,
            )
            results.append(res)
            if proc.returncode != 0:
                return AcceptanceRunResult(passed=False, results=results)
        except subprocess.TimeoutExpired as exc:
            duration_s = round(time.monotonic() - start, 3)
            res = AcceptanceCommandResult(
                command=cmd,
                exit_code=_TIMEOUT_EXIT_CODE,
                stdout=_coerce_text(exc.stdout),
                stderr=_coerce_text(exc.stderr),
                timed_out=True,
                duration_s=duration_s,
            )
            results.append(res)
            return AcceptanceRunResult(passed=False, results=results)
    return AcceptanceRunResult(passed=True, results=results)


def build_acceptance_retry_prompt(
    original_prompt: str,
    run_result: AcceptanceRunResult,
    *,
    attempt: int,
    max_attempts: int,
    max_output_chars: int = _DEFAULT_MAX_OUTPUT_CHARS,
) -> str:
    """Build a bounded, secret-redacted retry prompt from failed acceptance output."""
    lines: list[str] = [
        f"Acceptance check failed (retry {attempt}/{max_attempts}).",
        "Fix the failing acceptance check(s) and report completion when done.",
        "",
        "Original task:",
        _bound_tail(original_prompt.strip(), _DEFAULT_MAX_ORIGINAL_CHARS),
        "",
        "Failing acceptance output:",
    ]
    for item in run_result.results:
        if item.exit_code == 0 and not item.timed_out:
            continue
        status_note = " (timed out)" if item.timed_out else ""
        lines.append(f"$ {_redact(item.command)}")
        lines.append(f"exit_code={item.exit_code}{status_note} duration_s={item.duration_s}")
        redacted_stdout = _bound_tail(_redact(item.stdout).strip(), max_output_chars)
        redacted_stderr = _bound_tail(_redact(item.stderr).strip(), max_output_chars)
        if redacted_stdout:
            lines.append("stdout:")
            lines.append(redacted_stdout)
        if redacted_stderr:
            lines.append("stderr:")
            lines.append(redacted_stderr)
        lines.append("")
    return "\n".join(lines).strip()
