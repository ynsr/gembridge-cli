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
        "jo.doe@example.com", "Jo (", "jslog", "_ngcontent", "_nghost", "ya29", "SECRET", "My secret project",
        "hunter2", "csrf", "token=", "authuser", "<script", "<style", "SID=",
        "long text long text long text long text long",
    ):
        assert leak not in out, leak
    assert 'aria-label="Google Account"' in out
    assert "[title]" in out and 'class="x"' in out


def test_sanitize_hardenings_accounts_titles_editable_secrets_and_urls() -> None:
    raw = (
        '<a href=" https://accounts.google.com/SignOutOptions?hl=en&auth=XYZ#frag "'
        ' aria-label="Google Account: Alice Example (alice@example.com)">Account</a>'
        '<a href="https://accounts.google.com"'
        ' aria-label="Compte Google : Jean (Work) (jean@example.com) - active">Fr</a>'
        '<a href="https://accounts.google.com"'
        ' aria-label="Google-Konto: Max Mustermann\nmax@example.com">De</a>'
        '<a data-url="https://x.test/cb?access_token=abc#f1"'
        ' data-href="/go?api_key=k1#f2"'
        ' formaction="https://sub.test/save?client_secret=s1#f3"'
        ' ping="https://p1.test/log?a=1#h https://p2.test/log?b=2">L</a>'
        '<img srcset="https://img.test/a/pic?sz=64&token=t1#x 1x, https://img.test/b/pic?sz=128#y 2x">'
        '<img srcset="a/pic?sz=64 1x,b/pic?sz=128#y 2x">'
        '<span title="Secret Thread" aria-label="Secret Thread" class="conversation-title">'
        '<span>Hidden chat title</span></span>'
        '<div class="chat-title" data-test-id="conversation-name">Another secret title</div>'
        '<div contenteditable="true" role="textbox" aria-label="Enter prompt"><p>Private user draft</p></div>'
        '<textarea aria-label="Notes">Confidential draft</textarea>'
        '<model-response><p>Private assistant output</p></model-response>'
        '<div class="user-query-container">Private query text</div>'
        '<p>access_token=sec_tok api_key=sec_key client_secret=sec_cs access_token_v2=sec_v2</p>'
        '<p>Authorization: Bearer eyJhbGciOi.payload.sig</p>'
        '<p>Authorization: Basic dXNlcjpwYXNz Bearer standalone_tok Bearer: colon_tok</p>'
        '<p>Token limit: 1M</p>'
    )
    out = di.sanitize_html(raw)
    for leak in (
        "Alice Example", "alice@example.com", "Jean", "Work", "jean@example.com",
        "Max Mustermann", "max@example.com", "active",
        "SignOutOptions", "auth=XYZ", "#frag", "#f1", "#f2", "#f3", "#h", "#x", "#y",
        "Secret Thread", "Hidden chat title", "Another secret title",
        "Private user draft", "Confidential draft", "Private assistant output", "Private query text",
        "sec_tok", "sec_key", "sec_cs", "sec_v2", "eyJhbGciOi", "dXNlcjpwYXNz", "standalone_tok", "colon_tok",
        "?a=1", "?b=2", "sz=64", "sz=128",
    ):
        assert leak not in out, leak
    assert 'aria-label="Google Account"' in out
    assert 'aria-label="Compte Google"' in out
    assert 'aria-label="Google-Konto"' in out
    assert 'href="https://accounts.google.com"' in out
    assert 'data-url="https://x.test"' in out
    assert 'data-href="/go"' in out
    assert 'formaction="https://sub.test"' in out
    assert 'ping="https://p1.test https://p2.test"' in out
    assert 'srcset="https://img.test 1x, https://img.test 2x"' in out
    assert 'srcset="a/pic 1x, b/pic 2x"' in out
    assert '<span class="conversation-title"><span>[title]</span></span>' in out
    assert '<div contenteditable="true" role="textbox" aria-label="Enter prompt"><p></p></div>' in out
    assert '<textarea aria-label="Notes"></textarea>' in out
    assert "<model-response><p></p></model-response>" in out
    assert "Token limit: 1M" in out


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


@pytest.mark.parametrize(
    "bad",
    [
        "a:nth-child(2)",
        "div#main > a",
        "x[_ngcontent-abc-c1]",
        "p[_nghost-a]",
        'button[aria-label="x[redacted]"]',
        'button[aria-label="x[email]"]',
        'button[aria-label="bad\nline"]',
        'button[aria-label="unclosed]',
        'button[aria-label="a"b"]',
    ],
)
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
    assert 'a[href*="accounts.google.com"]' in ident

    bare_href_nodes = di.parse_tree(di.sanitize_html('<a href="https://accounts.google.com">Account</a>'))
    bare_ident = {c.selector for c in di.generate_candidates(di.IDENTITY_FIELD, bare_href_nodes)}
    assert 'a[href*="accounts.google.com"]' in bare_ident

    long_acct_nodes = di.parse_tree(
        di.sanitize_html('<a href="https://accounts.google.com/v3/SignOutOptionsMixedCaseToken123456">Acct</a>')
    )
    assert 'a[href*="accounts.google.com"]' in {
        c.selector for c in di.generate_candidates(di.IDENTITY_FIELD, long_acct_nodes)
    }

    email_btn_nodes = di.parse_tree(di.sanitize_html('<button aria-label="side@example.com">Acct</button>'))
    assert 'button[aria-label*="@"]' in {c.selector for c in di.generate_candidates(di.IDENTITY_FIELD, email_btn_nodes)}


def test_generate_candidates_rejects_quotes_newlines_and_placeholders() -> None:
    raw = '<button data-test-id="send[redacted]" aria-label=\'send"quote\nnext\' role="button">Click [email]</button>'
    nodes = di.parse_tree(di.sanitize_html(raw))
    sels = [c.selector for c in di.generate_candidates("send_button", nodes)]
    assert 'button[role="button"]' in sels
    assert all(di.is_semantic(s) for s in sels)
    assert not any("[redacted]" in s or "quote" in s or "[email]" in s or "\n" in s for s in sels)


def test_proposals_rejects_none_zero_broad_and_unsafe() -> None:
    rep = di.InspectReport(
        profile="work",
        url="u",
        fields=[
            di.FieldReport(
                "task_mode_button",
                [{"selector": "old", "matches": 0}],
                False,
                [
                    di.Candidate("chat-spark-toggle button", 95, {}, 2),
                    di.Candidate('button[data-test-id="none"]', 90, {}, None),
                    di.Candidate('button[data-test-id="zero"]', 85, {}, 0),
                    di.Candidate('button[aria-label="bad[redacted]"]', 99, {}, 1),
                    di.Candidate('button[data-test-id="task"]', 75, {}, 1),
                ],
            ),
        ],
    )
    assert di.proposals(rep) == {"task_mode_button": ['button[data-test-id="task"]']}


def test_build_report_visible_count_sanitizes_url_and_drops_broad_proposals() -> None:
    class _NthLoc:
        def __init__(self, vis: list[bool]) -> None:
            self._vis = vis

        async def count(self) -> int:
            return len(self._vis)

        def nth(self, idx: int) -> Any:
            visible = self._vis[idx]

            class _El:
                async def is_visible(self) -> bool:
                    return visible

            return _El()

    class _VisPage(FakePage):
        url = "https://gemini.google.com/app/AbCdEfGhIjKlMnOpQrStUvWxYz123456?usp=sharing&token=XYZ#frag"

        def locator(self, sel: str) -> Any:
            if sel == 'chat-spark-toggle gem-segmented-button[data-value="40"] button':
                return _NthLoc([False, True])
            if sel == "chat-spark-toggle button":
                return _NthLoc([True, True])
            return _NthLoc([])

    html = FIXTURE.read_text()
    report, _ = asyncio.run(
        di.build_report(_VisPage(html), {"task_mode_button": ('button[data-x="nope"]',)}, profile="p")
    )
    assert report.url == "https://gemini.google.com/app/[redacted]"
    by = {f.name: f for f in report.fields}
    cands = {c.selector: c.matches for c in by["task_mode_button"].candidates}
    assert cands['chat-spark-toggle gem-segmented-button[data-value="40"] button'] == 1
    assert cands.get("chat-spark-toggle button", 2) in (2, None) or "chat-spark-toggle button" not in di.proposals(
        report
    )
    assert "chat-spark-toggle button" not in di.render_toml(di.proposals(report))
    assert tomllib.loads(report.proposed_toml)["selectors"]["task_mode_button"] == [
        'chat-spark-toggle gem-segmented-button[data-value="40"] button'
    ]
    assert asyncio.run(di._count(_VisPage(html), "div.all-hidden")) == 0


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


def test_dump_permissions_preserves_existing_dir_and_wraps_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    existing = tmp_path / "existing"
    existing.mkdir(mode=0o755)
    os.chmod(existing, 0o755)
    d = existing / "dumps" / "x"
    p = di.dump_sanitized_dom("<p>hi</p>", d)
    assert stat.S_IMODE(os.stat(existing).st_mode) == 0o755
    assert stat.S_IMODE(os.stat(existing / "dumps").st_mode) == 0o700
    assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(p).st_mode) == 0o600
    assert p.read_text() == "<p>hi</p>"

    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x", encoding="utf-8")
    with pytest.raises(GemdelegateError) as ei:
        di.dump_sanitized_dom("<p>hi</p>", blocker / "sub")
    assert ei.value.code == "CONFIG_ERROR"

    target = tmp_path / "cfg.toml"
    monkeypatch.setattr(di.os, "replace", lambda *_a: (_ for _ in ()).throw(PermissionError("ro")))
    with pytest.raises(GemdelegateError) as ei2:
        di.write_selectors_config({"composer": ["x"]}, target)
    assert ei2.value.code == "CONFIG_ERROR"

    bad_toml = tmp_path / "bad.toml"
    bad_toml.write_text("[selectors\nbroken", encoding="utf-8")
    with pytest.raises(GemdelegateError) as ei3:
        di.write_selectors_config({"composer": ["x"]}, bad_toml)
    assert ei3.value.code == "CONFIG_ERROR"

    # Unreadable parent dir causes Path.exists() PermissionError -> CONFIG_ERROR
    if os.geteuid() != 0:
        locked = tmp_path / "locked"
        locked.mkdir(mode=0o700)
        os.chmod(locked, 0o000)
        try:
            with pytest.raises(GemdelegateError) as ei4:
                di.write_selectors_config({"composer": ["x"]}, locked / "cfg.toml")
            assert ei4.value.code == "CONFIG_ERROR"
        finally:
            os.chmod(locked, 0o700)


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

    from gemdelegate.safety import halt_profile

    halt_profile(cfg_dir := (Path(os.environ["GEMDELEGATE_DATA_DIR"]) / "profiles" / "work"),
                 profile="work", code="RATE_LIMITED", reason="429", close_browser=False)
    assert (cfg_dir / ".halted.json").exists()
    with pytest.raises(GemdelegateError) as ei_halt:
        ir.execute_inspect(cfg, profile_name="work", inspector=fake_inspector)
    assert ei_halt.value.code == "PROFILE_HALTED"

    cfg_dis = cfg.model_copy(update={"profiles": {"work": cfg.profiles["work"].model_copy(update={"enabled": False})}})
    with pytest.raises(GemdelegateError) as ei_dis:
        ir.execute_inspect(cfg_dis, profile_name="work", inspector=fake_inspector)
    assert ei_dis.value.code == "NO_PROFILE_AVAILABLE"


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

    # non-UI_SELECTOR_FAILED error -> no dump even with dump_dom_dir
    async def _login_err(*a: Any, **k: Any) -> None:
        raise GemdelegateError("LOGIN_REQUIRED", "sign in", "")

    monkeypatch.setattr(be, "_check_page_state", _login_err)
    with pytest.raises(GemdelegateError) as ei2:
        asyncio.run(be.ask(dump_dom_dir=tmp_path / "ask", **kw))
    assert ei2.value.code == "LOGIN_REQUIRED"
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

    # _verify_page_identity failure prevents page.content() and shuts down idle browser
    order.clear()
    shutdowns.clear()
    slot_active_on_shutdown: list[int] = []
    from gemdelegate.locking import active_slot_count

    async def _bad_ident(p: Any, pd: Any, forbidden: Any = None) -> str:
        raise GemdelegateError("ACCOUNT_MISMATCH", "wrong acct", "")

    monkeypatch.setattr(be, "_check_page_state", _state)
    monkeypatch.setattr(be, "_verify_page_identity", _bad_ident)
    monkeypatch.setattr(
        be, "shutdown_if_idle", lambda pd, mc: slot_active_on_shutdown.append(active_slot_count(pd, mc))
    )
    with pytest.raises(GemdelegateError) as ei:
        asyncio.run(
            ir.browse_and_inspect(
                be, profile_name="w", profile_dir=tmp_path, prof=ProfileConfig(type="free"), cfg=Config(),
                proxy_url="socks5://127.0.0.1:1", timezone="UTC",
            )
        )
    assert ei.value.code == "ACCOUNT_MISMATCH"
    assert "read" not in order and slot_active_on_shutdown == [0]


def test_browse_and_inspect_safety_locks_and_http_statuses(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from filelock import FileLock

    from gemdelegate import inspect_runner as ir
    from gemdelegate.config import Config, ProfileConfig
    from gemdelegate.safety import halt_profile

    be = PlaywrightBackend()
    monkeypatch.setattr(be, "shutdown_if_idle", lambda pd, mc: pytest.fail("should not shutdown when busy/halted"))

    # 1. Busy slot -> PROFILE_BUSY, no browser acquire
    held = FileLock(str(tmp_path / ".slot-0.lock"), timeout=0)
    held.acquire()
    try:
        with pytest.raises(GemdelegateError) as ei_slot:
            asyncio.run(
                ir.browse_and_inspect(
                    be, profile_name="w", profile_dir=tmp_path, prof=ProfileConfig(type="free"), cfg=Config(),
                    proxy_url="socks5://127.0.0.1:1", timezone="UTC",
                )
            )
        assert ei_slot.value.code == "PROFILE_BUSY"
    finally:
        held.release()

    # 2. Busy browser lock -> PROFILE_BUSY
    b_lock = FileLock(str(tmp_path / ".browser.lock"), timeout=0)
    b_lock.acquire()
    try:
        with pytest.raises(GemdelegateError) as ei_bl:
            asyncio.run(
                ir.browse_and_inspect(
                    be, profile_name="w", profile_dir=tmp_path, prof=ProfileConfig(type="free"), cfg=Config(),
                    proxy_url="socks5://127.0.0.1:1", timezone="UTC",
                )
            )
        assert ei_bl.value.code == "PROFILE_BUSY"
    finally:
        b_lock.release()

    # 3. Response listener forwards 429 to _check_page_state
    class _RespPage(_LivePage):
        def __init__(self, html: str) -> None:
            super().__init__(html)
            self._cbs: dict[str, list[Any]] = {}
            self.removed = False

        def on(self, event: str, cb: Any) -> None:
            self._cbs.setdefault(event, []).append(cb)

        def remove_listener(self, event: str, cb: Any) -> None:
            self.removed = True

        async def goto(self, *a: object, **kw: object) -> None:
            resp = type("R", (), {"status": 429, "url": "https://gemini.google.com/api"})()
            for cb in self._cbs.get("response", []):
                cb(resp)

    page = _RespPage("<html></html>")
    closes: list[bool] = []
    _fake_playwright(monkeypatch, page, closes)
    seen_statuses: list[list[tuple[str, int]]] = []
    shutdowns: list[bool] = []

    async def _acq(browser: Any, tz: str, **kw: Any) -> tuple[Any, bool]:
        return page, False

    async def _capture_state(p: Any, statuses: list[tuple[str, int]] | None = None) -> None:
        seen_statuses.append(list(statuses or []))
        if statuses and any(s == 429 for _, s in statuses):
            raise GemdelegateError("RATE_LIMITED", "429", "")

    monkeypatch.setattr(be, "_acquire_page", _acq)
    monkeypatch.setattr(be, "_check_page_state", _capture_state)
    monkeypatch.setattr(be, "shutdown_if_idle", lambda pd, mc: shutdowns.append(True))

    with pytest.raises(GemdelegateError) as ei_429:
        asyncio.run(
            ir.browse_and_inspect(
                be, profile_name="w", profile_dir=tmp_path, prof=ProfileConfig(type="free"), cfg=Config(),
                proxy_url="socks5://127.0.0.1:1", timezone="UTC",
            )
        )
    assert ei_429.value.code == "RATE_LIMITED"
    assert seen_statuses == [[("https://gemini.google.com/api", 429)]]
    assert page.removed and shutdowns == [True]

    # 4. Concurrent max_concurrency=2 with headless live session -> refuses PROFILE_BUSY without shutdown
    from gemdelegate.locking import BrowserMetadata, write_browser_metadata

    write_browser_metadata(
        tmp_path,
        BrowserMetadata(
            pid=os.getpid(), ws_url="ws://127.0.0.1:1/1", proxy_url="socks5://127.0.0.1:1", timezone="UTC",
            headed=False,
        ),
    )
    slot0 = FileLock(str(tmp_path / ".slot-0.lock"), timeout=0)
    slot0.acquire()
    try:
        with pytest.raises(GemdelegateError) as ei_headless:
            asyncio.run(
                ir.browse_and_inspect(
                    be, profile_name="w", profile_dir=tmp_path,
                    prof=ProfileConfig(type="free", max_concurrency=2), cfg=Config(),
                    proxy_url="socks5://127.0.0.1:1", timezone="UTC",
                )
            )
        assert ei_headless.value.code == "PROFILE_BUSY"
        assert shutdowns == [True]
    finally:
        slot0.release()

    # 5. Concurrent max_concurrency=2 with slot 0 held on compatible headed session -> slot 1, reuse_tab=False
    write_browser_metadata(
        tmp_path,
        BrowserMetadata(
            pid=os.getpid(), ws_url="ws://127.0.0.1:1/1", proxy_url="socks5://127.0.0.1:1", timezone="UTC",
            headed=True,
        ),
    )
    seen_reuse: list[bool] = []
    tab_closed: list[bool] = []

    class _TabPage(_RespPage):
        async def close(self) -> None:
            tab_closed.append(True)

    tab_page = _TabPage(FIXTURE.read_text())
    _fake_playwright(monkeypatch, tab_page, closes)

    async def _acq_tab(browser: Any, tz: str, **kw: Any) -> tuple[Any, bool]:
        seen_reuse.append(bool(kw.get("reuse_tab")))
        return tab_page, False

    async def _noop(*a: Any, **k: Any) -> str:
        return "ok"

    monkeypatch.setattr(be, "_acquire_page", _acq_tab)
    monkeypatch.setattr(be, "_check_page_state", _noop)
    monkeypatch.setattr(be, "_verify_page_identity", _noop)
    monkeypatch.setattr(be, "_first_visible", lambda *a, **k: asyncio.sleep(0, result=object()))
    slot0 = FileLock(str(tmp_path / ".slot-0.lock"), timeout=0)
    slot0.acquire()
    try:
        rep, _ = asyncio.run(
            ir.browse_and_inspect(
                be, profile_name="w", profile_dir=tmp_path,
                prof=ProfileConfig(type="free", max_concurrency=2), cfg=Config(),
                proxy_url="socks5://127.0.0.1:1", timezone="UTC",
            )
        )
        assert seen_reuse == [False] and tab_closed == [True] and rep.profile == "w"
    finally:
        slot0.release()

    # 6. Failure in second _check_page_state after _first_visible still triggers shutdown_if_idle
    state_calls = 0

    async def _fail_second_state(p: Any, st: Any = None) -> None:
        nonlocal state_calls
        state_calls += 1
        if state_calls == 2:
            raise GemdelegateError("RATE_LIMITED", "429 late", "")

    monkeypatch.setattr(be, "_check_page_state", _fail_second_state)
    shutdowns.clear()
    with pytest.raises(GemdelegateError) as ei_late:
        asyncio.run(
            ir.browse_and_inspect(
                be, profile_name="w", profile_dir=tmp_path, prof=ProfileConfig(type="free"), cfg=Config(),
                proxy_url="socks5://127.0.0.1:1", timezone="UTC",
            )
        )
    assert ei_late.value.code == "RATE_LIMITED" and shutdowns == [True]

    # 7. Halted profile -> PROFILE_HALTED
    halt_profile(tmp_path, profile="w", code="RATE_LIMITED", reason="429", close_browser=False)
    with pytest.raises(GemdelegateError) as ei_halt:
        asyncio.run(
            ir.browse_and_inspect(
                be, profile_name="w", profile_dir=tmp_path, prof=ProfileConfig(type="free"), cfg=Config(),
                proxy_url="socks5://127.0.0.1:1", timezone="UTC",
            )
        )
    assert ei_halt.value.code == "PROFILE_HALTED"
