# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Desktop notifications and their Settings switch (OMN-26620 AC26, AC28).

The terminal output is captured at the app's own driver, so what is asserted is
what the terminal would receive.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from textual.widgets import Button

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import OnexTui
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import offline

__all__ = ["offline"]

pytestmark = pytest.mark.unit

_TITLE = "Summarise the release notes"
_OK = {("delegate", _TITLE): ""}
_ANSWER = json.dumps(
    {"result": {"response": "done", "model_name": sup.QWEN, "metrics": {}}}
)


@pytest.fixture(autouse=True)
def _every_job_is_long(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    # The switch is saved under HOME: each test gets its own.
    monkeypatch.setenv("HOME", str(tmp_path))
    # Every job in these tests counts as a long one.
    monkeypatch.setattr(cli_tui, "_notify_after_seconds", lambda: 0.0)


def _app(*, fail: bool = False) -> OnexTui:
    replies = {**sup.replies(), ("delegate", _TITLE): _ANSWER}
    return sup.app(
        sup.Backend(by_command=replies, fail=(("delegate",),) if fail else ())
    )


def _capture(the_app: OnexTui, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    written: list[str] = []
    driver = the_app._driver
    assert driver is not None
    real = driver.write

    def write(data: str) -> None:
        written.append(data)
        real(data)

    monkeypatch.setattr(driver, "write", write)
    return written


async def _run_task(*, fail: bool, focused: bool, monkeypatch: Any) -> str:
    the_app = _app(fail=fail)
    async with the_app.run_test(size=(120, 34)) as pilot:
        await sup.start(pilot)
        written = _capture(the_app, monkeypatch)
        the_app.app_focus = focused
        await pilot.pause()
        written.clear()
        await the_app._delegate(_TITLE)
        await sup.settle(pilot)
        return "".join(w for w in written if "\x1b]" in w or w == "\x07")


def _bells(out: str) -> int:
    return out.count("\x07")


async def test_desktop_notification_when_unfocused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = await _run_task(fail=False, focused=False, monkeypatch=monkeypatch)

    assert "\x1b]777;notify;" in out, out
    assert "\x1b]9;" in out, out
    assert _TITLE in out
    # Only the task title: not its answer, model or cost.
    assert sup.QWEN not in out


async def test_no_notification_when_focused(monkeypatch: pytest.MonkeyPatch) -> None:
    out = await _run_task(fail=False, focused=True, monkeypatch=monkeypatch)

    assert out == ""


async def test_bell_only_on_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    good = await _run_task(fail=False, focused=False, monkeypatch=monkeypatch)
    bad = await _run_task(fail=True, focused=False, monkeypatch=monkeypatch)

    assert _bells(good) == 0, repr(good)
    assert _bells(bad) == 1, repr(bad)
    assert "\x1b]777;notify;" in bad


async def test_a_short_job_does_not_notify(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cli_tui, "_notify_after_seconds", lambda: 10.0)

    out = await _run_task(fail=False, focused=False, monkeypatch=monkeypatch)

    assert out == ""


async def test_docker_job_notifies(monkeypatch: pytest.MonkeyPatch) -> None:
    async def start_stack() -> tuple[int, str, str]:
        return 1, "no space left", ""

    monkeypatch.setattr(
        "omnimarket.nodes.node_onex_setup_effect.cli_stack.start_stack", start_stack
    )
    the_app = _app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await sup.start(pilot)
        written = _capture(the_app, monkeypatch)
        the_app.app_focus = False
        await the_app.docker_start()
        out = "".join(written)

    assert "\x1b]777;notify;" in out
    assert "\x07" in written


async def test_a_title_cannot_inject_terminal_codes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    the_app = _app()
    async with the_app.run_test(size=(120, 34)) as pilot:
        await sup.start(pilot)
        written = _capture(the_app, monkeypatch)
        the_app.app_focus = False
        the_app._notify_desktop("a;b\x1b]0;x\x07\nc", ok=True, started=0.0)
        out = "".join(w for w in written if "\x1b]" in w)

    assert out.count("\x1b]") == 2, repr(out)
    assert "\x07" not in out, repr(out)
    assert "\n" not in out, repr(out)


async def test_notifications_switch_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """Settings has the switch; off writes nothing, and it stays off next start."""
    for expected in ("On", "Off"):
        the_app = _app()
        async with the_app.run_test(size=(80, 24)) as pilot:
            await sup.start(pilot)
            await sup.command(pilot, "settings")
            row = sup.one(the_app, "#snotify")
            assert row.region.height == 1, "the notifications row is not shown"
            # The exact words: "Notifications" itself holds the letters "on".
            words = sup.text_in(the_app, row).split()
            assert words == ["Notifications", expected], words
            if expected == "On":
                button = the_app.screen.query_one("#settings-notify", Button)
                # Amended 2026-12-06 (OMN-26620 Amendment 23, item 38): a real
                # button, a rounded box of three rows, as the tabs are.
                assert button.region.height == 3, "the switch is not shown"
                button.press()
                await sup.settle(pilot)
                words = sup.text_in(the_app, row).split()
                assert words == ["Notifications", "Off"], words

    out = await _run_task(fail=True, focused=False, monkeypatch=monkeypatch)
    assert out == ""
