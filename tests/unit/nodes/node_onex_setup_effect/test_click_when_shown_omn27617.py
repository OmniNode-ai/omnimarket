# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""click_when_shown waits for a late button, so a starved page does not NoMatch."""

from __future__ import annotations

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Button

from tests.unit.nodes.node_onex_setup_effect.dplus_support import click_when_shown

pytestmark = [pytest.mark.unit, pytest.mark.timeout(60)]


class _Late(App[None]):
    def __init__(self, delay: float) -> None:
        super().__init__()
        self.delay = delay
        self.clicked = False

    def compose(self) -> ComposeResult:
        return iter(())

    def on_mount(self) -> None:
        self.set_timer(self.delay, self._show)

    async def _show(self) -> None:
        await self.mount(Button("go", id="go"))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.clicked = True


async def test_a_button_mounted_late_is_still_clicked() -> None:
    the_app = _Late(0.6)
    async with the_app.run_test() as pilot:
        await click_when_shown(pilot, "#go")
    assert the_app.clicked


async def test_a_button_that_never_shows_fails_by_name() -> None:
    the_app = _Late(60.0)
    async with the_app.run_test() as pilot:
        with pytest.raises(AssertionError, match="#go never showed"):
            await click_when_shown(pilot, "#go", seconds=0.5)
    assert not the_app.clicked
