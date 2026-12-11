"""Fixture-based tests for post-click pacing, single-op prompt insertion, and fail-closed dialog handling."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from pydantic import ValidationError

from gemdelegate.backend import PlaywrightBackend
from gemdelegate.config import LimitsConfig
from gemdelegate.dom_extract import ensure_task_mode
from gemdelegate.errors import EXIT_NEEDS_HUMAN, GemdelegateError
from gemdelegate.safety import HALT_ERROR_CODES


class _FakeList:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    async def count(self) -> int:
        return len(self._items)

    def nth(self, idx: int) -> Any:
        return self._items[idx]


class _FakeButton:
    def __init__(self, label: str, *, on_click: Any = None, visible: bool = True) -> None:
        self.label = label
        self._on_click = on_click
        self._visible = visible
        self.clicked = False

    async def is_visible(self) -> bool:
        return self._visible

    async def is_enabled(self) -> bool:
        return True

    async def wait_for(self, *, state: str = "visible", timeout: int = 3000) -> None:
        return None

    async def inner_text(self) -> str:
        return self.label

    async def click(self) -> None:
        self.clicked = True
        if self._on_click is not None:
            self._on_click()


class _FakeDialogFixture:
    def __init__(self, text: str, buttons: list[_FakeButton], *, visible: bool = True) -> None:
        self.text = text
        self.buttons = buttons
        self.visible = visible

    async def is_visible(self) -> bool:
        return self.visible

    async def inner_text(self) -> str:
        return self.text

    def locator(self, sel: str) -> _FakeList:
        if "button" in sel:
            return _FakeList(self.buttons)
        return _FakeList([])


class _FakeKeyboard:
    def __init__(self) -> None:
        self.inserted: list[str] = []
        self.pressed: list[str] = []

    async def insert_text(self, text: str) -> None:
        self.inserted.append(text)

    async def press(self, key: str) -> None:
        self.pressed.append(key)


class _FakeDialogPage:
    def __init__(self, dialogs: list[_FakeDialogFixture]) -> None:
        self.dialogs = dialogs
        self.keyboard = _FakeKeyboard()

    def locator(self, sel: str) -> _FakeList:
        if sel == "mat-dialog-container":
            return _FakeList(self.dialogs)
        return _FakeList([])


def test_limits_config_pace_after_click_and_typing_mode_defaults():
    lim = LimitsConfig()
    assert lim.pace_after_click_s == 2.0
    assert lim.typing_mode == "insert"
    assert lim.type_delay_ms == 45
    with pytest.raises(ValidationError):
        LimitsConfig(pace_after_click_s=-0.1)
    with pytest.raises(ValidationError):
        LimitsConfig(typing_mode="fast")  # type: ignore[arg-type]


def test_unknown_dialog_is_in_halt_error_codes():
    assert "UNKNOWN_DIALOG" in HALT_ERROR_CODES
    assert "TOS_REQUIRED" in HALT_ERROR_CODES


@pytest.mark.parametrize(
    ("dialog_text", "button_labels", "expected_code"),
    [
        # Generic unknown dialog
        ("New Gemini feature available\nTry it now or cancel.", ["OK", "Cancel"], "UNKNOWN_DIALOG"),
        # Consent / Terms screen (even if a "Not now" button is present)
        (
            "Updated Terms of Service and Privacy Policy\nPlease review and accept to continue.",
            ["I agree", "Not now"],
            "TOS_REQUIRED",
        ),
        # Purchase / Checkout prompt (even if a "Not now" button is present)
        (
            "Complete purchase\nConfirm your payment method ($19.99/month).",
            ["Confirm purchase", "Not now"],
            "UNKNOWN_DIALOG",
        ),
    ],
)
def test_unknown_consent_and_purchase_dialogs_are_never_clicked(
    dialog_text: str, button_labels: list[str], expected_code: str
):
    be = PlaywrightBackend(pace_after_click_s=2.0)
    buttons = [_FakeButton(lbl) for lbl in button_labels]
    dlg = _FakeDialogFixture(dialog_text, buttons)
    page = _FakeDialogPage([dlg])

    with pytest.raises(GemdelegateError) as exc_info:
        asyncio.run(be._handle_known_or_unknown_dialogs(page))

    assert exc_info.value.code == expected_code
    assert exc_info.value.exit_code == EXIT_NEEDS_HUMAN == 5
    # Critical safety invariant: ZERO buttons clicked and ZERO Escape presses
    assert all(btn.clicked is False for btn in buttons)
    assert page.keyboard.pressed == []


def test_known_unlock_4_neon_fixture_clicks_only_not_now_and_paces_after():
    events: list[str] = []

    async def _fake_sleep(secs: float) -> None:
        events.append(f"sleep:{secs}")

    be = PlaywrightBackend(pace_after_click_s=2.0, sleep_fn=_fake_sleep)
    btn_upgrade = _FakeButton("Upgrade", on_click=lambda: events.append("click:Upgrade"))
    btn_not_now = _FakeButton("Not now", on_click=lambda: events.append("click:Not now"))
    dlg = _FakeDialogFixture(
        "Unlock 4 Neon\nFrontier-level reasoning delivered fast\n$19.99/month\nUpgrade\nNot now",
        [btn_upgrade, btn_not_now],
    )
    page = _FakeDialogPage([dlg])

    dismissed = asyncio.run(be._handle_known_or_unknown_dialogs(page))
    assert dismissed is True
    assert btn_upgrade.clicked is False
    assert btn_not_now.clicked is True
    assert events == ["click:Not now", "sleep:2.0"]


def test_ensure_task_mode_paces_after_click_not_before():
    events: list[str] = []

    async def _fake_sleep(secs: float) -> None:
        events.append(f"sleep:{secs}")

    class _TaskBtn:
        def __init__(self) -> None:
            self.active = False

        async def wait_for(self, *, state: str = "visible", timeout: int = 3000) -> None:
            events.append("wait_for")

        async def is_enabled(self) -> bool:
            return True

        async def get_attribute(self, name: str) -> str | None:
            return "true" if (name == "aria-pressed" and self.active) else "false"

        async def click(self, timeout: int = 2000) -> None:
            events.append("click:Task")
            self.active = True

    btn = _TaskBtn()

    async def _fv(page: Any, sels: tuple[str, ...], timeout_ms: int = 3000) -> Any:
        return btn

    ok = asyncio.run(
        ensure_task_mode(
            object(),
            ("btn",),
            first_visible=_fv,
            required=True,
            pace_after_click_s=2.0,
            sleep_fn=_fake_sleep,
        )
    )
    assert ok is True
    assert events == ["wait_for", "click:Task", "sleep:2.0"]


def test_input_prompt_uses_insert_text_by_default_and_typed_only_when_enabled():
    events: list[tuple[str, Any]] = []

    class _Composer:
        async def press_sequentially(self, text: str, *, delay: int = 0) -> None:
            events.append(("seq", (text, delay)))

        async def press(self, key: str) -> None:
            events.append(("press", key))

        async def fill(self, text: str) -> None:
            events.append(("fill", text))

    kb = _FakeKeyboard()
    page = type("_P", (), {"keyboard": kb})()
    composer = _Composer()

    # Default typing_mode="insert" -> single-operation Input.insertText
    be_insert = PlaywrightBackend(typing_mode="insert", type_delay_ms=45)
    asyncio.run(be_insert._input_prompt(page, composer, "@Gembridge Call gmd__get_pending_task"))
    assert kb.inserted == ["@Gembridge Call gmd__get_pending_task"]
    assert events == []

    # Optional typing_mode="typed" -> sequential typing with Shift+Enter for newlines
    be_typed = PlaywrightBackend(typing_mode="typed", type_delay_ms=45)
    asyncio.run(be_typed._input_prompt(page, composer, "a\nb"))
    assert events == [("seq", ("a", 45)), ("press", "Shift+Enter"), ("seq", ("b", 45))]
