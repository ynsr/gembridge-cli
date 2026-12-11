"""Tests for host-side --acceptance runner, redaction, bounded retry loop, and exit 8."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from gemdelegate.acceptance import (
    AcceptanceCommandResult,
    AcceptanceRunResult,
    build_acceptance_retry_prompt,
    run_acceptance_commands,
)
from gemdelegate.backend import AskResponse, GeminiBackend
from gemdelegate.cli import app
from gemdelegate.config import Config, ProfileConfig, resolve_profile_dir
from gemdelegate.errors import EXIT_ACCEPTANCE_FAILED, EXIT_PARTIAL, EXIT_RATE_LIMITED, GemdelegateError
from gemdelegate.runner import AskResult, execute_ask
from gemdelegate.safety import read_halt_state
from gemdelegate.task_queue import _read_record, _task_paths, report_task_done


class _FakeBackend(GeminiBackend):
    """Fake backend that records calls and writes MCP task reports."""

    def __init__(self, *, chat_url: str = "https://gemini.google.com/app/chat-acc-1") -> None:
        self.calls: list[dict[str, Any]] = []
        self._chat_url = chat_url

    async def ask(self, **kwargs: Any) -> AskResponse:
        self.calls.append(kwargs)
        task_id = kwargs.get("task_id")
        if task_id:
            report_task_done(
                task_id,
                outcome="completed",
                summary=f"done call {len(self.calls)}",
                changed_files=["app.py"],
                commands_run=[],
            )
            on_poll = kwargs.get("on_poll")
            if on_poll is not None:
                polled = on_poll()
                if polled is not None:
                    return AskResponse(
                        response=polled.response,
                        model=polled.model,
                        chat_url=self._chat_url,
                    )
        return AskResponse(response=f"reply {len(self.calls)}", model="Pro", chat_url=self._chat_url)

    async def probe_auth(self, **kwargs: Any) -> bool:
        return True

    async def headed_login(self, **kwargs: Any) -> None:
        return None

    def close_profile_browser(self, profile_dir: Path) -> bool:
        return False

    def shutdown_if_idle(self, profile_dir: Path, max_concurrency: int) -> bool:
        return False


def _make_cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Config:
    monkeypatch.setenv("GEMDELEGATE_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("GEMDELEGATE_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr("gemdelegate.runner.verify_proxy_running", lambda *a, **kw: None)
    monkeypatch.setattr("gemdelegate.runner.enforce_pacing", lambda *a, **kw: None)
    monkeypatch.setattr("gemdelegate.runner.record_prompt_sent", lambda *a, **kw: None)
    cfg = Config(
        default_profile="work",
        profiles={"work": ProfileConfig(type="paid", default_model="Pro")},
    )
    cfg.mcp.enabled = True
    cfg.mcp.workspace_roots = {"": str(tmp_path)}
    return cfg


def _ok_transports() -> tuple[httpx.MockTransport, httpx.MockTransport]:
    geo = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"timezone": "UTC", "countryCode": "US"})
    )
    hub = httpx.MockTransport(lambda req: httpx.Response(200, json={"status": "ok"}))
    return geo, hub


def test_run_acceptance_commands_all_pass(tmp_path: Path) -> None:
    res = run_acceptance_commands(
        [f"{sys.executable} -c 'print(\"ok1\")'", f"{sys.executable} -c 'print(\"ok2\")'"],
        cwd=tmp_path,
        timeout_s=10.0,
    )
    assert res.passed is True
    assert len(res.results) == 2
    assert res.results[0].exit_code == 0
    assert "ok1" in res.results[0].stdout
    assert res.results[1].exit_code == 0


def test_run_acceptance_commands_stops_on_first_failure(tmp_path: Path) -> None:
    res = run_acceptance_commands(
        [
            f"{sys.executable} -c 'import sys; sys.stderr.write(\"boom\"); sys.exit(2)'",
            f"{sys.executable} -c 'print(\"should not run\")'",
        ],
        cwd=tmp_path,
        timeout_s=10.0,
    )
    assert res.passed is False
    assert len(res.results) == 1
    assert res.results[0].exit_code == 2
    assert res.results[0].timed_out is False
    assert "boom" in res.results[0].stderr


def test_run_acceptance_commands_timeout(tmp_path: Path) -> None:
    res = run_acceptance_commands(
        [f"{sys.executable} -c 'import time; time.sleep(5)'"],
        cwd=tmp_path,
        timeout_s=0.1,
    )
    assert res.passed is False
    assert len(res.results) == 1
    assert res.results[0].timed_out is True
    assert res.results[0].exit_code == 124


def test_build_acceptance_retry_prompt_redacts_secrets_and_bounds_output() -> None:
    secret_stdout = (
        "Authorization: Bearer sk-live-secret-token-9876543210\n"
        "Cookie: __Secure-1PSID=supersecretcookievalue123; SID=anothersecretval\n"
        "config api_key=my_very_secret_api_key_value\n"
        + ("x" * 6000)
    )
    run_res = AcceptanceRunResult(
        passed=False,
        results=[
            AcceptanceCommandResult(
                command="pytest -q",
                exit_code=1,
                stdout=secret_stdout,
                stderr="Bearer another_secret_token_abc123 failed",
                timed_out=False,
                duration_s=0.5,
            )
        ],
    )
    prompt = build_acceptance_retry_prompt(
        "Fix the unit tests",
        run_res,
        attempt=1,
        max_attempts=2,
    )
    assert "sk-live-secret-token-9876543210" not in prompt
    assert "supersecretcookievalue123" not in prompt
    assert "anothersecretval" not in prompt
    assert "my_very_secret_api_key_value" not in prompt
    assert "another_secret_token_abc123" not in prompt
    assert "[redacted]" in prompt
    assert len(prompt.encode("utf-8")) < 12_000


def test_execute_ask_acceptance_passes_first_try(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_cfg(tmp_path, monkeypatch)
    geo, hub = _ok_transports()
    be = _FakeBackend()

    result = execute_ask(
        cfg,
        prompt_arg="Implement feature",
        repo_path=tmp_path,
        cli_timezone="UTC",
        acceptance=[f"{sys.executable} -c 'print(\"pass\")'"],
        backend=be,
        geoip_transport=geo,
        hub_transport=hub,
    )
    assert result.status == "ok"
    assert result.acceptance_passed is True
    assert result.acceptance_attempts == 1
    assert len(be.calls) == 1


def test_execute_ask_acceptance_retries_and_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_cfg(tmp_path, monkeypatch)
    geo, hub = _ok_transports()
    be = _FakeBackend()
    marker = tmp_path / "fixed.flag"

    # First acceptance run fails with a secret in stderr; second run creates/checks marker
    run_count = 0

    def _fake_run(commands: list[str], *, cwd: Path, timeout_s: float) -> AcceptanceRunResult:
        nonlocal run_count
        run_count += 1
        if run_count == 1:
            return AcceptanceRunResult(
                passed=False,
                results=[
                    AcceptanceCommandResult(
                        command=commands[0],
                        exit_code=1,
                        stdout="api_key=leak_me_not_12345",
                        stderr="AssertionError: expected 2",
                        timed_out=False,
                        duration_s=0.1,
                    )
                ],
            )
        marker.write_text("ok")
        return AcceptanceRunResult(
            passed=True,
            results=[
                AcceptanceCommandResult(
                    command=commands[0],
                    exit_code=0,
                    stdout="1 passed",
                    stderr="",
                    timed_out=False,
                    duration_s=0.1,
                )
            ],
        )

    monkeypatch.setattr("gemdelegate.runner.run_acceptance_commands", _fake_run)

    result = execute_ask(
        cfg,
        prompt_arg="Fix bug",
        repo_path=tmp_path,
        cli_timezone="UTC",
        acceptance=["pytest -q"],
        acceptance_retries=1,
        backend=be,
        geoip_transport=geo,
        hub_transport=hub,
    )
    assert result.status == "ok"
    assert result.acceptance_passed is True
    assert result.acceptance_attempts == 2
    assert len(be.calls) == 2

    # Second call reuses chat_url, is_continuation=True, and omits @Gembridge mention
    retry_call = be.calls[1]
    assert retry_call["chat_url"] == "https://gemini.google.com/app/chat-acc-1"
    assert retry_call["is_continuation"] is True
    assert "@Gembridge" not in retry_call["prompt"]

    # Enqueued retry task prompt MUST have redacted the secret
    retry_task_path, _ = _task_paths(retry_call["task_id"])
    retry_task = _read_record(retry_task_path)
    assert retry_task is not None
    assert "leak_me_not_12345" not in retry_task.prompt
    assert "[redacted]" in retry_task.prompt


def test_execute_ask_acceptance_exhausted_returns_acceptance_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_cfg(tmp_path, monkeypatch)
    geo, hub = _ok_transports()
    be = _FakeBackend()

    result = execute_ask(
        cfg,
        prompt_arg="Fix bug",
        repo_path=tmp_path,
        cli_timezone="UTC",
        acceptance=[f"{sys.executable} -c 'import sys; sys.exit(1)'"],
        acceptance_retries=1,
        backend=be,
        geoip_transport=geo,
        hub_transport=hub,
    )
    assert result.status == "acceptance_failed"
    assert result.acceptance_passed is False
    assert result.acceptance_attempts == 2
    assert len(be.calls) == 2


def test_cli_ask_exits_8_on_acceptance_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_result = AskResult(
        response="done",
        model="Pro",
        profile="work",
        profile_type="paid",
        chat_url="https://gemini.google.com/app/abc",
        repo_path=None,
        elapsed_ms=100,
        completed_at="2026-12-12T00:00:00Z",
        status="acceptance_failed",
        acceptance_passed=False,
        acceptance_attempts=2,
    )
    monkeypatch.setattr("gemdelegate.cli.load_config", lambda: Config())
    monkeypatch.setattr("gemdelegate.cli.execute_ask", lambda *a, **kw: fake_result)

    runner = CliRunner()
    res = runner.invoke(app, ["ask", "Fix it", "--acceptance", "pytest", "--json"])
    assert res.exit_code == EXIT_ACCEPTANCE_FAILED == 8


@pytest.mark.parametrize("bad_timeout", [0.0, -1.5, float("nan")])
def test_execute_ask_rejects_non_positive_acceptance_timeout_before_asking(
    bad_timeout: float, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_cfg(tmp_path, monkeypatch)
    geo, hub = _ok_transports()
    be = _FakeBackend()

    with pytest.raises(GemdelegateError) as exc_info:
        execute_ask(
            cfg,
            prompt_arg="Implement feature",
            repo_path=tmp_path,
            cli_timezone="UTC",
            acceptance=[f"{sys.executable} -c 'print(\"pass\")'"],
            acceptance_timeout_s=bad_timeout,
            backend=be,
            geoip_transport=geo,
            hub_transport=hub,
        )
    assert exc_info.value.code == "INVALID_INPUT"
    assert "acceptance_timeout_s must be > 0" in exc_info.value.message
    assert len(be.calls) == 0


def test_execute_ask_acceptance_retry_halts_profile_and_handles_partial_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMDELEGATE_DATA_DIR", str(tmp_path / "data"))
    cfg = _make_cfg(tmp_path, monkeypatch)
    geo, hub = _ok_transports()
    pdir = resolve_profile_dir("work", cfg.profiles["work"])

    class _RetryFailBackend(_FakeBackend):
        def __init__(self, error: GemdelegateError, *, emit_chunk_on_retry: bool = False) -> None:
            super().__init__()
            self._error = error
            self._emit_chunk_on_retry = emit_chunk_on_retry

        async def ask(self, **kwargs: Any) -> AskResponse:
            if len(self.calls) == 1:
                self.calls.append(kwargs)
                if self._emit_chunk_on_retry and kwargs.get("on_delta") is not None:
                    kwargs["on_delta"]("partial retry output")
                raise self._error
            return await super().ask(**kwargs)

    close_calls: list[Path] = []
    monkeypatch.setattr(
        "gemdelegate.browser_cdp.close_profile_browser",
        lambda profile_dir: close_calls.append(profile_dir) or True,
    )

    be_rate_limited = _RetryFailBackend(
        GemdelegateError("RATE_LIMITED", "HTTP 429 during retry", "wait and retry")
    )
    with pytest.raises(GemdelegateError) as exc_info:
        execute_ask(
            cfg,
            prompt_arg="Fix bug",
            repo_path=tmp_path,
            cli_timezone="UTC",
            acceptance=[f"{sys.executable} -c 'import sys; sys.exit(1)'"],
            acceptance_retries=1,
            backend=be_rate_limited,
            geoip_transport=geo,
            hub_transport=hub,
        )
    assert exc_info.value.code == "RATE_LIMITED"
    assert exc_info.value.exit_code == EXIT_RATE_LIMITED
    assert len(be_rate_limited.calls) == 2
    assert close_calls == [pdir]
    halt_state = read_halt_state(pdir)
    assert halt_state is not None
    assert halt_state.code == "RATE_LIMITED"
    assert halt_state.profile == "work"

    # Clear halt state and verify mid-stream failure on retry also halts AND promotes to PARTIAL_RESPONSE (exit 4)
    from gemdelegate.safety import clear_halt_state

    clear_halt_state(pdir)
    close_calls.clear()
    geo2, hub2 = _ok_transports()
    be_partial_verify = _RetryFailBackend(
        GemdelegateError("VERIFICATION_REQUIRED", "captcha challenge", "solve manually"),
        emit_chunk_on_retry=True,
    )
    deltas: list[str] = []
    with pytest.raises(GemdelegateError) as exc_partial:
        execute_ask(
            cfg,
            prompt_arg="Fix bug",
            repo_path=tmp_path,
            cli_timezone="UTC",
            acceptance=[f"{sys.executable} -c 'import sys; sys.exit(1)'"],
            acceptance_retries=1,
            backend=be_partial_verify,
            geoip_transport=geo2,
            hub_transport=hub2,
            on_delta=deltas.append,
        )
    assert exc_partial.value.code == "PARTIAL_RESPONSE"
    assert exc_partial.value.exit_code == EXIT_PARTIAL
    assert deltas == ["partial retry output"]
    assert close_calls == [pdir]
    halt_state2 = read_halt_state(pdir)
    assert halt_state2 is not None
    assert halt_state2.code == "VERIFICATION_REQUIRED"


def test_execute_ask_acceptance_retry_unreported_returns_completed_unreported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = _make_cfg(tmp_path, monkeypatch)
    geo, hub = _ok_transports()

    class _RetryUnreportedBackend(_FakeBackend):
        async def ask(self, **kwargs: Any) -> AskResponse:
            if len(self.calls) == 1:
                self.calls.append(kwargs)
                return AskResponse(response="unreported retry", model="Pro", chat_url=self._chat_url)
            return await super().ask(**kwargs)

    res = execute_ask(
        cfg,
        prompt_arg="Fix bug",
        repo_path=tmp_path,
        cli_timezone="UTC",
        acceptance=[f"{sys.executable} -c 'import sys; sys.exit(1)'"],
        acceptance_retries=1,
        backend=_RetryUnreportedBackend(),
        geoip_transport=geo,
        hub_transport=hub,
    )
    assert res.status == "completed_unreported"
    assert res.acceptance_passed is False
    assert res.acceptance_attempts == 1
    assert res.reply_excerpt == "unreported retry"
