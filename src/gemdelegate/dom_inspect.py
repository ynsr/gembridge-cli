"""dom_inspect.py: sanitize Gemini DOM, rank semantic selector candidates, render TOML, dump HTML."""

from __future__ import annotations

import contextlib
import datetime
import html as html_lib
import os
import re
import sys
import tempfile
import tomllib
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pydantic
import tomli_w

from .config import Config, config_path
from .errors import GemdelegateError

IDENTITY_SELECTORS: tuple[str, ...] = (
    'a[href*="accounts.google.com"]',
    'button[aria-label*="@"]',
    "[data-email]",
)
IDENTITY_FIELD = "account_identity"
CONFIG_FIELDS: tuple[str, ...] = ("task_mode_button", "composer", "send_button", "model_picker_button")
ALL_FIELDS: tuple[str, ...] = (*CONFIG_FIELDS, IDENTITY_FIELD)
TOP_N = 3

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_LONG_TOKEN_RE = re.compile(r"[A-Za-z0-9_\-./+=]{32,}")
_COOKIE_RE = re.compile(r"\b(?:__Secure-[\w-]+|SID|HSID|SSID|APISID|SAPISID|NID|SIDCC)=[^;\s\"']+")
_SECRET_RE = re.compile(r"(?i)\b(token|cookie|secret|password|authorization|bearer)\b\s*[:=]?\s*\S+")
_DROP_ATTR_RE = re.compile(r"(?i)^(jslog|jsaction|jscontroller|jsname|jsmodel|jsdata|nonce|value|style)$")
_SECRET_ATTR_RE = re.compile(r"(?i)(cookie|token|auth|secret|csrf|session|password)")
_SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "template"})
_VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
)
_TITLE_RE = re.compile(r"(?i)(conversation-title|chat-title|conversation-name)")
_MAX_TEXT = 60
_BAD_SELECTOR_RE = re.compile(r":nth-|:first-child|:last-child|#|_ngcontent|_nghost|ng-tns|cdk-\w+-\d|\bmat-mdc-\w+-\d")


def _redact(value: str) -> str:
    value = _EMAIL_RE.sub("[email]", value)
    value = _COOKIE_RE.sub("[redacted]", value)
    value = _SECRET_RE.sub("[redacted]", value)
    return _LONG_TOKEN_RE.sub(_token_sub, value)


def _token_sub(m: re.Match[str]) -> str:
    tok = m.group(0)
    mixed = any(c.isdigit() for c in tok) or (any(c.isupper() for c in tok) and any(c.islower() for c in tok))
    return "[redacted]" if mixed or len(tok) >= 48 else tok


def _clean_attr(name: str, value: str) -> str | None:
    lname = name.lower()
    if _DROP_ATTR_RE.match(lname) or lname.startswith(("_ngcontent", "_nghost")) or _SECRET_ATTR_RE.search(lname):
        return None
    if lname in {"href", "src", "action"}:
        value = re.split(r"[?#]", value, maxsplit=1)[0]
    return _redact(value)


class _Sanitizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self._stack: list[tuple[str, bool]] = []
        self._skip: str | None = None
        self._skip_depth = 0
        self._title_emitted = False

    def _open(self, tag: str, attrs: list[tuple[str, str | None]], *, selfclose: bool) -> None:
        if self._skip is not None:
            if tag == self._skip and not selfclose:
                self._skip_depth += 1
            return
        if tag in _SKIP_TAGS:
            if not selfclose:
                self._skip, self._skip_depth = tag, 1
            return
        parts = []
        is_title = bool(_TITLE_RE.search(tag))
        for name, raw in attrs:
            val = raw or ""
            if name.lower() in {"class", "data-test-id"} and _TITLE_RE.search(val):
                is_title = True
            cleaned = _clean_attr(name, val)
            if cleaned is not None:
                parts.append(f' {name}="{html_lib.escape(cleaned, quote=True)}"' if raw is not None else f" {name}")
        self.out.append(f"<{tag}{''.join(parts)}>")
        if tag not in _VOID_TAGS and not selfclose:
            self._stack.append((tag, is_title))
            self._title_emitted = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._open(tag, attrs, selfclose=False)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._open(tag, attrs, selfclose=True)

    def handle_endtag(self, tag: str) -> None:
        if self._skip is not None:
            if tag == self._skip:
                self._skip_depth -= 1
                if self._skip_depth == 0:
                    self._skip = None
            return
        if tag in _VOID_TAGS or tag not in [t for t, _ in self._stack]:
            return
        while self._stack:
            top, _ = self._stack.pop()
            self.out.append(f"</{top}>")
            if top == tag:
                break

    def handle_data(self, data: str) -> None:
        if self._skip is not None:
            return
        text = " ".join(data.split())
        if not text:
            return
        if any(is_title for _, is_title in self._stack):
            if not self._title_emitted:
                self.out.append("[title]")
                self._title_emitted = True
            return
        text = _redact(text)
        if len(text) > _MAX_TEXT:
            text = text[:40] + "…"
        self.out.append(html_lib.escape(text, quote=False))


def sanitize_html(raw: str) -> str:
    """Strip emails, jslog, Angular scope attrs, cookies/tokens, long/title text, script/style."""
    parser = _Sanitizer()
    parser.feed(raw)
    parser.close()
    while parser._stack:
        parser.out.append(f"</{parser._stack.pop()[0]}>")
    return "".join(parser.out)


@dataclass
class Node:
    tag: str
    attrs: dict[str, str]
    parent: Node | None = None
    children: list[Node] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)

    def text(self) -> str:
        return " ".join([*self.texts, *(c.text() for c in self.children)]).strip()

    def ancestors(self) -> list[Node]:
        out, cur = [], self.parent
        while cur is not None:
            out.append(cur)
            cur = cur.parent
        return out


class _TreeBuilder(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {})
        self.nodes: list[Node] = []
        self._cur = self.root

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = Node(tag, {k: v or "" for k, v in attrs}, self._cur)
        self._cur.children.append(node)
        self.nodes.append(node)
        if tag not in _VOID_TAGS:
            self._cur = node

    def handle_endtag(self, tag: str) -> None:
        cur: Node | None = self._cur
        while cur is not None and cur.tag != tag:
            cur = cur.parent
        if cur is not None and cur.parent is not None:
            self._cur = cur.parent

    def handle_data(self, data: str) -> None:
        self._cur.texts.append(data.strip())


def parse_tree(sanitized: str) -> list[Node]:
    builder = _TreeBuilder()
    builder.feed(sanitized)
    builder.close()
    return builder.nodes


@dataclass
class Candidate:
    selector: str
    score: int
    evidence: dict[str, str]
    matches: int | None = None

    def rank(self) -> int:
        penalty = 50 if self.matches == 0 else (10 if (self.matches or 0) > 1 else 0)
        return self.score - penalty

    def to_dict(self) -> dict[str, Any]:
        return {"selector": self.selector, "score": self.score, "matches": self.matches, "evidence": self.evidence}


@dataclass
class FieldReport:
    name: str
    configured: list[dict[str, Any]]
    matched: bool
    candidates: list[Candidate]


@dataclass
class InspectReport:
    profile: str
    url: str
    fields: list[FieldReport]
    proposed_toml: str = ""
    dump_path: str | None = None
    config_written: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile": self.profile,
            "url": self.url,
            "fields": {
                f.name: {
                    "matched": f.matched,
                    "configured": f.configured,
                    "candidates": [c.to_dict() for c in f.candidates],
                }
                for f in self.fields
            },
            "proposed_toml": self.proposed_toml,
            "dump_path": self.dump_path,
            "config_written": self.config_written,
        }


def _clickable(n: Node) -> bool:
    return n.tag in {"button", "a"} or n.attrs.get("role") in {"button", "tab", "radio", "menuitem"}


def _attrs_blob(n: Node, *names: str) -> str:
    return " ".join(n.attrs.get(a, "") for a in names).lower()


def _is_field(name: str, n: Node) -> bool:
    text = n.text().lower()
    blob = _attrs_blob(n, "aria-label", "data-test-id", "title")
    if name == "task_mode_button":
        return _clickable(n) and len(text) <= 20 and (text == "task" or "task" in blob)
    if name == "composer":
        return n.attrs.get("contenteditable") == "true" or n.tag == "textarea" or n.attrs.get("role") == "textbox"
    if name == "send_button":
        return _clickable(n) and ("send" in blob or "submit" in blob)
    if name == "model_picker_button":
        hosts = " ".join(a.tag for a in n.ancestors())
        return _clickable(n) and "task" not in blob and (
            any(k in blob for k in ("model", "mode-menu", "mode menu"))
            or any(k in hosts for k in ("mode-switcher", "model-picker"))
        )
    return any("[email]" in v for k, v in n.attrs.items() if k in {"aria-label", "title", "data-email"}) or (
        n.tag == "a" and "accounts.google.com" in n.attrs.get("href", "")
    )


def _selectors_for(name: str, n: Node) -> list[tuple[str, int]]:
    t, a = n.tag, n.attrs
    out: list[tuple[str, int]] = []
    custom = [x for x in n.ancestors() if "-" in x.tag][:3]
    root = custom[-1] if custom else None
    if a.get("data-test-id"):
        out.append((f'{t}[data-test-id="{a["data-test-id"]}"]', 95))
    label = a.get("aria-label", "")
    if "[email]" in label or "[email]" in a.get("title", ""):
        out.append((f'{t}[aria-label*="@"]', 85))
    elif label and len(label) <= 60:
        out.append((f'{t}[aria-label="{label}"]', 90))
    if root is not None:
        dv = next((x for x in custom if x.attrs.get("data-value")), None)
        if dv is not None:
            scope = f"{root.tag} " if dv is not root else ""
            out.append((f'{scope}{dv.tag}[data-value="{dv.attrs["data-value"]}"] {t}', 96))
    text = n.text()
    if name not in {"composer", IDENTITY_FIELD} and 0 < len(text) <= 24 and '"' not in text:
        if root is not None:
            out.append((f'{root.tag} {t}:has-text("{text}")', 88))
        if a.get("role"):
            out.append((f'{t}[role="{a["role"]}"]:text-is("{text}")', 80))
    if a.get("contenteditable") == "true" and custom:
        out.append((f'{custom[0].tag} {t}[contenteditable="true"]', 75))
    if a.get("contenteditable") == "true" and a.get("role"):
        out.append((f'{t}[contenteditable="true"][role="{a["role"]}"]', 70))
    if a.get("role") and root is not None:
        out.append((f'{root.tag} {t}[role="{a["role"]}"]', 60))
    elif a.get("role"):
        out.append((f'{t}[role="{a["role"]}"]', 45))
    if t == "a" and "accounts.google.com" in a.get("href", ""):
        out.append(('a[href*="accounts.google.com"]', 70))
    if "-" in t:
        out.append((t, 30))
    if root is not None:
        out.append((f"{root.tag} {t}", 30))
    return out


def is_semantic(selector: str) -> bool:
    return not _BAD_SELECTOR_RE.search(selector)


def generate_candidates(name: str, nodes: list[Node]) -> list[Candidate]:
    best: dict[str, Candidate] = {}
    for n in [x for x in nodes if _is_field(name, x)][:8]:
        evidence = {
            k: v for k, v in (
                ("tag", n.tag), ("text", n.text()[:24] if name != "composer" else ""),
                ("aria-label", n.attrs.get("aria-label", "")), ("role", n.attrs.get("role", "")),
                ("data-test-id", n.attrs.get("data-test-id", "")), ("data-value", n.attrs.get("data-value", "")),
            ) if v
        }
        for sel, score in _selectors_for(name, n):
            if is_semantic(sel) and (sel not in best or best[sel].score < score):
                best[sel] = Candidate(sel, score, evidence)
    return list(best.values())


async def _count(page: Any, selector: str) -> int | None:
    with contextlib.suppress(Exception):
        return int(await page.locator(selector).count())
    return None


async def build_report(
    page: Any, configured: dict[str, tuple[str, ...]], *, profile: str, url: str = ""
) -> tuple[InspectReport, str]:
    """Inspect a live (or fake) page. Returns (report, sanitized_html). Reads page.content() only."""
    sanitized = sanitize_html(await page.content())
    nodes = parse_tree(sanitized)
    fields: list[FieldReport] = []
    for name in ALL_FIELDS:
        conf: list[dict[str, Any]] = []
        for sel in configured.get(name, ()):
            conf.append({"selector": sel, "matches": await _count(page, sel)})
        cands = generate_candidates(name, nodes)
        for c in cands:
            c.matches = await _count(page, c.selector)
        cands.sort(key=lambda c: (-c.rank(), c.selector))
        matched = any((c["matches"] or 0) > 0 for c in conf)
        fields.append(FieldReport(name, conf, matched, cands[:TOP_N]))
    report = InspectReport(profile=profile, url=url or str(getattr(page, "url", "")), fields=fields)
    report.proposed_toml = render_toml(proposals(report))
    return report, sanitized


def proposals(report: InspectReport) -> dict[str, list[str]]:
    """Fields whose configured selectors all miss, with the best live-matching candidates (max 2)."""
    out: dict[str, list[str]] = {}
    for f in report.fields:
        if f.name == IDENTITY_FIELD or f.matched:
            continue
        sels = [c.selector for c in f.candidates if c.matches != 0][:2]
        if sels:
            out[f.name] = sels
    return out


def render_toml(props: dict[str, list[str]]) -> str:
    return tomli_w.dumps({"selectors": props}) if props else ""


def render_text(report: InspectReport) -> str:
    lines = [f"profile: {report.profile}", f"url: {report.url}"]
    for f in report.fields:
        lines.append(f"\n[{f.name}] {'OK' if f.matched else 'NO MATCH'}")
        for cfg_sel in f.configured:
            lines.append(f"  configured: {cfg_sel['selector']}  matches={cfg_sel['matches']}")
        for cand in f.candidates:
            ev = ", ".join(f"{k}={v}" for k, v in cand.evidence.items())
            lines.append(f"  candidate : {cand.selector}  score={cand.score} matches={cand.matches}  ({ev})")
    lines.append("\nProposed config:")
    lines.append(report.proposed_toml.rstrip() or "# all configured selectors match; nothing to change")
    if report.dump_path:
        lines.append(f"\nDOM dump: {report.dump_path}")
    if report.config_written:
        lines.append(f"config updated: {report.config_written}")
    return "\n".join(lines)


def dump_sanitized_dom(sanitized: str, directory: Path, prefix: str = "gemini-dom") -> Path:
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(directory, 0o700)
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = directory / f"{prefix}-{stamp}.html"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(sanitized)
    return path


async def dump_page_dom(page: Any, directory: Path, prefix: str = "gemini-dom-failure") -> Path | None:
    """Best-effort sanitized dump; never raises so it cannot mask the original error."""
    try:
        path = dump_sanitized_dom(sanitize_html(await page.content()), directory, prefix)
    except Exception as exc:
        print(f"warning: DOM dump failed: {type(exc).__name__}", file=sys.stderr)
        return None
    print(f"sanitized DOM dump written: {path}", file=sys.stderr)
    return path


def write_selectors_config(props: dict[str, list[str]], path: Path | None = None) -> Path:
    """Merge proposed selectors (prepended, deduped) into config.toml atomically, keeping other config."""
    target = path or config_path()
    data: dict[str, Any] = {}
    if target.exists():
        try:
            data = tomllib.loads(target.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            raise GemdelegateError("CONFIG_ERROR", f"cannot read {target}: {exc}", f"fix {target}") from exc
    section = data.setdefault("selectors", {})
    for name, sels in props.items():
        section[name] = [*sels, *(s for s in section.get(name, []) if s not in sels)]
    try:
        Config.model_validate(data)
    except pydantic.ValidationError as exc:
        raise GemdelegateError("CONFIG_ERROR", f"merged config invalid: {exc}", f"fix {target}") from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(tomli_w.dumps(data))
        os.chmod(tmp, 0o600)
        os.replace(tmp, target)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    return target
