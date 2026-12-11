"""dom_inspect: sanitizer, ranking, report, dump, config merge, CLI, ask dump-on-failure (offline)."""

from __future__ import annotations

import asyncio
import json
import os
import stat
import tomllib
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from gemdelegate import cli as cli_mod
from gemdelegate import dom_inspect as di
from gemdelegate.backend import PlaywrightBackend
from gemdelegate.cli import app
from gemdelegate.errors import GemdelegateError
from gemdelegate.inspect_runner import configured_selectors

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "gemini_task_toggle_sanitized.html"
RAW = (
    '<html><head><script>var t="ya29.SECRETSECRETSECRETSECRETSECRET1";</script><style>.a{}</style></head><body>'
    '<div _ngcontent-abc-c1="" _nghost-xyz-c2="" jslog="1234;track:click" class="x">'
    '<a href="https://accounts.google.com/x?authuser=0&token=ABCDEF"'
    ' aria-label="Google Account: Jo (jo.doe@example.com)">'
    "jo.doe@example.com</a>"
    '<span class="conversation-title">My secret project plan</span>'
    "<p>" + "long text " * 20 + "</p>"
    '<input value="hunter2" data-csrf-token="abc"><div data-note="SID=abcdef; HSID=zzz">ok</div>'
    "</div></body></html>"
)


class FakeLoc:
    def __init__(self, n: int) -> None:
        self.n = n

    async def count(self) -> int:
        return self.n


class FakePage:
    url = "https://gemini.google.com/app"

    def __init__(self, html: str, matching: set[str] | None = None) -> None:
        self.html, self.matching = html, matching

    async def content(self) -> str:
        return self.html

    def locator(self, sel: str) -> FakeLoc:
        return FakeLoc(1 if self.matching is None or sel in self.matching else 0)


def test_sanitize_strips_sensitive_material() -> None:
    out = di.sanitize_html(RAW)
    for leak in (
        "jo.doe@example.com", "jslog", "_ngcontent", "_nghost", "ya29", "SECRET", "My secret project",
        "hunter2", "csrf", "token=", "authuser", "<script", "<style", "SID=",
        "long text long text long text long text long",
    ):
        assert leak not in out, leak
    assert "[email]" in out and "[title]" in out and 'class="x"' in out


def test_sanitize_keeps_semantic_attrs_and_long_class_names() -> None:
    out = di.sanitize_html(FIXTURE.read_text())
    assert 'class="gem-segmented-button-row-channel"' in out
    assert 'data-value="40"' in out and "<chat-spark-toggle>" in out


def test_ranking_task_toggle_fixture() -> None:
    nodes = di.parse_tree(di.sanitize_html(FIXTURE.read_text()))
    cands = di.generate_candidates("task_mode_button", nodes)
    cands.sort(key=lambda c: -c.score)
    assert cands[0].selector == 'chat-spark-toggle gem-segmented-button[data-value="40"] button'
    sels = {c.selector for c in cands}
    assert 'chat-spark-toggle button:has-text("Task")' in sels
    assert all(di.is_semantic(s) for s in sels)
    assert not any("Chat" in s for s in sels)


@pytest.mark.parametrize("bad", ["a:nth-child(2)", "div#main > a", "x[_ngcontent-abc-c1]", "p[_nghost-a]"])
def test_is_semantic_rejects(bad: str) -> None:
    assert not di.is_semantic(bad)


def test_other_fields_candidates() -> None:
    nodes = di.parse_tree(di.sanitize_html(FIXTURE.read_text()))
    comp = {c.selector for c in di.generate_candidates("composer", nodes)}
    assert 'rich-textarea div[contenteditable="true"]' in comp
    send = {c.selector for c in di.generate_candidates("send_button", nodes)}
    assert 'button[aria-label="Send message"]' in send
    pick = {c.selector for c in di.generate_candidates("model_picker_button", nodes)}
    assert 'button[data-test-id="bard-mode-menu-button"]' in pick
    ident = {c.selector for c in di.generate_candidates(di.IDENTITY_FIELD, nodes)}
    assert 'a[aria-label*="@"]' in ident


def test_build_report_flags_missing_and_proposes() -> None:
    be = PlaywrightBackend()
    conf = configured_selectors(be)
    page = FakePage(FIXTURE.read_text(), matching={'chat-spark-toggle gem-segmented-button[data-value="40"] button'})
    report, sanitized = asyncio.run(di.build_report(page, conf, profile="work"))
    by = {f.name: f for f in report.fields}
    assert by["task_mode_button"].matched is True
    assert by["composer"].matched is False
    assert "jo.doe" not in sanitized
    assert by["task_mode_button"].candidates[0].matches == 1
    assert "task_mode_button" not in report.proposed_toml
    data = json.dumps(report.to_dict()) + di.render_text(report)
    assert "@example.com" not in data and "jo.doe" not in data


def test_build_report_proposal_toml_roundtrip() -> None:
    page = FakePage(FIXTURE.read_text(), matching={'button[aria-label="Send message"]'})
    report, _ = asyncio.run(di.build_report(page, {"send_button": ('button[data-x="nope"]',)}, profile="p"))
    toml = tomllib.loads(report.proposed_toml)
    assert toml["selectors"]["send_button"] == ['button[aria-label="Send message"]']
    assert "account_identity" not in toml["selectors"]


def test_dump_permissions(tmp_path: Path) -> None:
    d = tmp_path / "dumps" / "x"
    p = di.dump_sanitized_dom("<p>hi</p>", d)
    assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert p.read_text() == "<p>hi</p>"


def test_write_config_merges_and_preserves(tmp_path: Path) -> None:
    target = tmp_path / "config.toml"
    target.write_text(
        'default_profile = "work"\n[profiles.work]\ntype = "free"\n[selectors]\ncomposer = ["textarea.old"]\n'
    )
    di.write_selectors_config({"composer": ["new-sel", "textarea.old"], "send_button": ["b"]}, target)
    data = tomllib.loads(target.read_text())
    assert data["selectors"]["composer"] == ["new-sel", "textarea.old"]
    assert data["selectors"]["send_button"] == ["b"]
    assert data["default_profile"] == "work" and data["profiles"]["work"]["type"] == "free"
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600
    assert not list(tmp_path.glob(".config-*"))


def test_write_config_rejects_invalid(tmp_path: Path) -> None:
    target = tmp_path / "config.toml"
    target.write_text("[selectors]\nbogus_field = []\n")
    with pytest.raises(GemdelegateError):
        di.write_selectors_config({"composer": ["x"]}, target)


def test_dump_page_dom_never_raises(tmp_path: Path) -> None:
    class Boom:
        async def content(self) -> str:
            raise RuntimeError("x")

    assert asyncio.run(di.dump_page_dom(Boom(), tmp_path / "d")) is None
    p = asyncio.run(di.dump_page_dom(FakePage(RAW), tmp_path / "d"))
    assert p is not None and "jo.doe@example.com" not in p.read_text()


def _report() -> di.InspectReport:
    return di.InspectReport(
        profile="work", url="u",
        fields=[di.FieldReport("composer", [{"selector": "a", "matches": 0}], False,
                               [di.Candidate("b", 70, {"tag": "div"}, 1)])],
        proposed_toml='[selectors]\ncomposer = ["b"]\n',
    )


def test_cli_inspect_dom_json(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: dict[str, Any] = {}

    def fake(cfg: Any, **kw: Any) -> di.InspectReport:
        seen.update(kw)
        return _report()

    monkeypatch.setattr(cli_mod, "execute_inspect", fake)
    res = CliRunner().invoke(app, ["inspect-dom", "--profile", "work", "--json", "--dump-dom", str(tmp_path)])
    assert res.exit_code == 0, res.output
    data = json.loads(res.stdout)
    assert data["fields"]["composer"]["matched"] is False
    assert seen["profile_name"] == "work" and seen["write_config"] is False and seen["dump_dom"] == tmp_path
    res2 = CliRunner().invoke(app, ["inspect-dom", "--write-config"])
    assert seen["write_config"] is True and "Proposed config" in res2.stdout


def test_execute_inspect_writes_only_when_asked(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, make_profile) -> None:
    from gemdelegate import inspect_runner as ir
    from gemdelegate.config import Config, load_config

    make_profile("work")
    cfg: Config = load_config()
    monkeypatch.setattr(ir, "verify_proxy_running", lambda *a, **k: None)
    monkeypatch.setattr(ir, "verify_timezone", lambda *a, **k: type("T", (), {"active_tz": "UTC"})())

    async def fake_inspector(be: Any, **kw: Any) -> tuple[di.InspectReport, str]:
        assert kw["profile_name"] == "work"
        return _report(), "<p>x</p>"

    r = ir.execute_inspect(cfg, profile_name="work", inspector=fake_inspector)
    from gemdelegate.config import config_path

    assert r.config_written is None

    before = config_path().read_text() if config_path().exists() else ""
    assert tomllib.loads(before)["selectors"]["composer"] == []
    r2 = ir.execute_inspect(cfg, profile_name="work", inspector=fake_inspector, write_config=True,
                            dump_dom=tmp_path / "dd")
    assert r2.config_written and "composer" in tomllib.loads(config_path().read_text())["selectors"]
    assert r2.dump_path and Path(r2.dump_path).exists()
    assert "work" in tomllib.loads(config_path().read_text())["profiles"]


def _fake_playwright(monkeypatch: pytest.MonkeyPatch, page: Any, browser_closes: list[bool]) -> list[bool]:
    import sys
    import types

    import gemdelegate.backend as be_mod
    import gemdelegate.inspect_runner as ir
    from gemdelegate.locking import BrowserMetadata

    headed: list[bool] = []

    class _Browser:
        async def close(self) -> None:
            browser_closes.append(True)

    class _Chromium:
        executable_path = "/fake/chrome"

        async def connect_over_cdp(self, ws_url: str) -> _Browser:
            return _Browser()

    class _PW:
        chromium = _Chromium()

        async def __aenter__(self) -> _PW:
            return self

        async def __aexit__(self, *a: object) -> None:
            return None

    mod = types.ModuleType("playwright.async_api")
    mod.async_playwright = lambda: _PW()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "playwright.async_api", mod)

    def _ensure(pdir: Any, **kw: Any) -> BrowserMetadata:
        headed.append(bool(kw["headed"]))
        return BrowserMetadata(pid=1, ws_url="ws://127.0.0.1:1/1", proxy_url="socks5://127.0.0.1:1", timezone="UTC")

    monkeypatch.setattr(be_mod, "ensure_cdp_browser", _ensure)
    monkeypatch.setattr(ir, "ensure_cdp_browser", _ensure)
    return headed


class _LivePage(FakePage):
    async def goto(self, *a: object, **kw: object) -> None:
        return None

    async def close(self) -> None:
        return None


def test_ask_dumps_dom_on_selector_failure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    page = _LivePage(RAW)
    closes: list[bool] = []
    _fake_playwright(monkeypatch, page, closes)
    be = PlaywrightBackend()

    async def _acq(browser: Any, tz: str, **kw: Any) -> tuple[Any, bool]:
        return page, False

    async def _noop(*a: Any, **k: Any) -> Any:
        return "x"

    async def _none(*a: Any, **k: Any) -> None:
        return None

    monkeypatch.setattr(be, "_acquire_page", _acq)
    monkeypatch.setattr(be, "_check_page_state", _noop)
    monkeypatch.setattr(be, "_verify_page_identity", _noop)
    monkeypatch.setattr(be, "_first_visible", _none)
    kw: dict[str, Any] = dict(
        prompt="p", profile_dir=tmp_path, proxy_url="socks5://127.0.0.1:1", timezone="UTC", model=None,
        chat_url=None, timeout_s=1, poll_interval_ms=10, settle_ms=10, headed=True, max_concurrency=1,
    )
    with pytest.raises(GemdelegateError) as ei:
        asyncio.run(be.ask(dump_dom_dir=tmp_path / "ask", **kw))
    assert ei.value.code == "UI_SELECTOR_FAILED"
    files = list((tmp_path / "ask").iterdir())
    assert len(files) == 1 and "jo.doe@example.com" not in files[0].read_text()
    assert stat.S_IMODE(os.stat(files[0]).st_mode) == 0o600
    # no flag -> no dump
    with pytest.raises(GemdelegateError):
        asyncio.run(be.ask(**kw))
    assert len(list((tmp_path / "ask").iterdir())) == 1


def test_browse_and_inspect_headed_identity_first_and_shutdown(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from gemdelegate import inspect_runner as ir
    from gemdelegate.config import Config, ProfileConfig

    page = _LivePage(FakePage(FIXTURE.read_text()).html)
    closes: list[bool] = []
    headed = _fake_playwright(monkeypatch, page, closes)
    be = PlaywrightBackend()
    order: list[str] = []
    shutdowns: list[bool] = []

    async def _acq(browser: Any, tz: str, **kw: Any) -> tuple[Any, bool]:
        return page, False

    async def _state(p: Any, st: Any = None) -> None:
        order.append("state")

    async def _ident(p: Any, pd: Any, forbidden: Any = None) -> str:
        order.append("identity")
        return "ok"

    async def _fv(p: Any, sels: Any, timeout_ms: int = 0) -> Any:
        order.append("settle")
        return object()

    orig_content = page.content

    async def _content() -> str:
        order.append("read")
        return await orig_content()

    monkeypatch.setattr(page, "content", _content)
    monkeypatch.setattr(be, "_acquire_page", _acq)
    monkeypatch.setattr(be, "_check_page_state", _state)
    monkeypatch.setattr(be, "_verify_page_identity", _ident)
    monkeypatch.setattr(be, "_first_visible", _fv)
    monkeypatch.setattr(be, "shutdown_if_idle", lambda pd, mc: shutdowns.append(True))
    report, _ = asyncio.run(
        ir.browse_and_inspect(
            be, profile_name="w", profile_dir=tmp_path, prof=ProfileConfig(type="free"), cfg=Config(),
            proxy_url="socks5://127.0.0.1:1", timezone="UTC",
        )
    )
    assert headed == [True]
    assert order.index("read") > order.index("identity") > order.index("state")
    assert {f.name for f in report.fields} == set(di.ALL_FIELDS)
    assert shutdowns == []

    async def _bad_state(p: Any, st: Any = None) -> None:
        raise GemdelegateError("LOGIN_REQUIRED", "x", "")

    order.clear()
    monkeypatch.setattr(be, "_check_page_state", _bad_state)
    with pytest.raises(GemdelegateError):
        asyncio.run(
            ir.browse_and_inspect(
                be, profile_name="w", profile_dir=tmp_path, prof=ProfileConfig(type="free"), cfg=Config(),
                proxy_url="socks5://127.0.0.1:1", timezone="UTC",
            )
        )
    assert "read" not in order and shutdowns == [True]
