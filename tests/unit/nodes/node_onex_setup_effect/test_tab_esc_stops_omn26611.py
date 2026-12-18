# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26611 AC2 (amendment 4, 2026-12-14): on a tab, a read or test that waits
shows the busy chip with "esc cancel" within 0.4 s plus one frame, and Esc stops
it while the tab stays open; a save shows no "esc cancel" and Esc lets it finish.

Failure modes each test catches: the chip offers "esc cancel" on a wait Esc
cannot stop; Esc on a running test does nothing or closes the tab; a stopped
test still reports its result; a save stopped part-way.
"""

from __future__ import annotations

import asyncio
from typing import cast

import pytest

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_action_feedback_omn26620 import (
    _app as _feedback_app,
)
from tests.unit.nodes.node_onex_setup_effect.test_action_feedback_omn26620 import (
    _chip_in_place,
)

pytestmark = pytest.mark.unit

_ACTION_SECONDS = 5.0


def _chip_text(the_app: cli_tui.OnexTui) -> str:
    return sup.text_in(the_app, the_app.screen.query("#job-chip").first())


def _notes(the_app: cli_tui.OnexTui) -> list[str]:
    return [str(n.message) for n in the_app._notifications]


@pytest.mark.parametrize(
    ("tab", "screen"),
    [("model", cli_tui.ModelPickScreen), ("config", cli_tui.ProvidersScreen)],
)
async def test_esc_stops_a_running_test_and_the_tab_stays(
    tab: str, screen: type
) -> None:
    the_app = _feedback_app(fail=False)
    async with the_app.run_test(size=(120, 34), notifications=True) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, tab)
        cast(sup.Backend, the_app._runner).delay = _ACTION_SECONDS
        loop = asyncio.get_running_loop()
        pressed = loop.time()
        await pilot.press("t")
        while not _chip_in_place(the_app):
            assert loop.time() - pressed < _ACTION_SECONDS, "no busy chip"
            await pilot.pause(0.02)
        # When the chip shows is test_onex_tui_timing_omn26611's busy-chip test;
        # here, what it says and what Esc does (a loaded runner makes a second
        # timing check here flaky without proving more).
        assert "esc cancel" in _chip_text(the_app), _chip_text(the_app)
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert isinstance(the_app.screen, screen), "Esc closed the tab"
        assert not the_app.screen.query("#job-chip"), "the chip stayed after Esc"
        note = the_app.screen.query_one(the_app.screen.NOTE)
        stopped = cli_tui._say("action_stopped")
        assert stopped in sup.text_in(the_app, note), "no stopped note"
        before = len(_notes(the_app))
        await pilot.pause(_ACTION_SECONDS + 0.5)
        assert len(_notes(the_app)) == before, _notes(the_app)


async def test_a_save_offers_no_esc_cancel_and_esc_lets_it_finish() -> None:
    """The control: making a model 1st is a save; its chip has no "esc cancel",
    Esc says it is still working, and the save runs to its end."""
    the_app = _feedback_app(fail=False)
    async with the_app.run_test(size=(120, 34), notifications=True) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "model")
        backend = cast(sup.Backend, the_app._runner)
        backend.delay = _ACTION_SECONDS
        before = len(backend.calls)
        loop = asyncio.get_running_loop()
        pressed = loop.time()
        await pilot.press("enter")
        while not _chip_in_place(the_app):
            assert loop.time() - pressed < _ACTION_SECONDS, "no busy chip on the save"
            await pilot.pause(0.02)
        assert "esc cancel" not in _chip_text(the_app), _chip_text(the_app)
        await pilot.press("escape")
        await pilot.pause(0.3)
        assert isinstance(the_app.screen, cli_tui.ModelPickScreen)
        assert the_app.screen.query("#job-chip"), "Esc stopped a save"
        await pilot.pause(_ACTION_SECONDS + 0.5)
        assert not the_app.screen.query("#job-chip"), "the save never finished"
        assert len(backend.calls) > before, "the save never ran"
