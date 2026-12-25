# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620 AC9: the sign-in surfaces show a next step without raw errors."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest
from click import ClickException
from rich.text import Text

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import choose
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner, _type

pytestmark = pytest.mark.unit


def leaks(text: str, tmp: Path) -> list[str]:
    flat = "".join(text.split())  # a wrapped path still counts
    return [p for p in (*sup.RAW_PARTS, str(tmp)) if "".join(p.split()) in flat]


def _hide_machine_state(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, signed_in: bool
) -> None:
    monkeypatch.setattr(cli_tui.LaunchStore, "_path", tmp_path / "launches")
    monkeypatch.setattr(cli_tui.ThemeStore, "_path", tmp_path / "theme")
    monkeypatch.setattr(cli_tui, "_default_read_server", lambda *_: {})
    who = "person@example.test" if signed_in else None
    monkeypatch.setattr(cli_tui, "signed_in_account", lambda: who)
    monkeypatch.setattr(cli_tui.OnexTui, "_who", lambda _: Text(""))


class _LogoutCannotStart(_Runner):
    def __init__(self, path: Path) -> None:
        super().__init__([])
        self.path = path

    async def stream(
        self,
        argv: tuple[str, ...],
        emit: Callable[[str], None],
        stdin: str | None = None,
    ) -> int:
        self.calls.append(argv)
        raise OSError(13, "Permission denied", self.path)


@pytest.mark.parametrize("size", sup.SIZES)
@pytest.mark.parametrize(
    ("case", "message", "next_step"),
    [
        # Amended 2026-12-06 (OMN-26620 Amendment 23, item 22): the planted raw
        # cause says "Permission denied", which the sign-in failure now sorts as
        # a cancelled sign-in (AC134) and says so in plain words.
        # Amended 2026-12-24 (AC216): the choice is called With OmniNode there.
        (
            "sign-in",
            "The sign-in was cancelled",
            "Choose “With OmniNode” to try again",
        ),
        ("logout", "The sign-out did not finish", "Try /logout again"),
        ("logout-start", "The sign-out did not finish", "Try /logout again"),
        ("settings", "Your settings could not be read", "open /settings again"),
        ("settings-cli", "Your settings could not be read", "open /settings again"),
    ],
)
async def test_no_raw_text_on_screen(
    case: str,
    message: str,
    next_step: str,
    size: tuple[int, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _hide_machine_state(monkeypatch, tmp_path, signed_in=case != "sign-in")
    raw = sup.raw_text(tmp_path) + " (release-test-environment)"
    runner = _Runner([f"Error: sign-in failed: {raw}"], code=1)
    if case == "logout-start":
        runner = _LogoutCannotStart(sup.planted_path(tmp_path))
    if case.startswith("settings"):

        def boom(*_args: object) -> None:
            if case == "settings-cli":
                raise ClickException(raw)
            raise OSError(13, "Permission denied", sup.planted_path(tmp_path))

        monkeypatch.setattr(cli_tui, "settings_view", boom)

    app = sup.app(runner)
    async with app.run_test(size=size, notifications=True) as pilot:
        await sup.settle(pilot)
        if case == "sign-in":
            await choose(pilot, app, "sign-in")
        else:
            await _type(
                pilot, "/settings" if case.startswith("settings") else "/logout"
            )
            await pilot.press("enter")
        await sup.settle(pilot, 30)
        text = sup.screen_text(app)
        if case.startswith("settings"):
            assert isinstance(app.screen, cli_tui.SettingsScreen)
        else:
            sign_in_calls = [
                call for call in runner.calls if call[0] in ("login", "logout")
            ]
            assert sign_in_calls == [
                ("login", "--code") if case == "sign-in" else ("logout",)
            ]

        assert not leaks(text, tmp_path), text
        assert "release-test-environment" not in text, text
        words = " ".join(text.split())
        assert message in words, text
        assert next_step in words, text


async def test_sign_in_keeps_the_code_and_hides_diagnostics_while_waiting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _hide_machine_state(monkeypatch, tmp_path, signed_in=False)
    emitted, finish = asyncio.Event(), asyncio.Event()

    class Runner(_Runner):
        async def stream(
            self,
            argv: tuple[str, ...],
            emit: Callable[[str], None],
            stdin: str | None = None,
        ) -> int:
            emit(
                "If the link does not open automatically, please visit "
                "https://auth.example.test/device and enter code "
                "WDJB-MJHT to complete sign-in."
            )
            emit("Waiting for sign-in to complete...")
            emit("Error: " + sup.raw_text(tmp_path))
            emitted.set()
            await finish.wait()
            return 1

    app = sup.app(Runner([]))
    async with app.run_test(size=sup.SIZES[0]) as pilot:
        await sup.settle(pilot)
        await choose(pilot, app, "sign-in")
        try:
            await asyncio.wait_for(emitted.wait(), timeout=2)
            await sup.settle(pilot)
            text = sup.screen_text(app)
            assert "WDJB-MJHT" in text, text
            assert "Waiting for sign-in to complete" in text, text
            assert not leaks(text, tmp_path), text
        finally:
            finish.set()
