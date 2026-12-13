# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26611 AC2 and AC3 (amendment 1, 2026-12-13): how soon the onex TUI shows
that it is working, and how soon the model table shows with a slow provider.

AC2: a wait of slow_seconds or more shows the busy chip by slow_seconds plus one
spinner frame (the 2026-12-05 slow-job rule). Dev's own test only checks the chip
is not shown too early; this one fails when it is shown late.

AC3: once start-up has read the setup, the /model table shows within 1 second
even when the provider takes 3 seconds, because the tab fills from that read.
"""

from __future__ import annotations

import asyncio
import time
from typing import cast

import pytest
from textual.widgets import DataTable

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_action_feedback_omn26620 import (
    _app as _feedback_app,
)
from tests.unit.nodes.node_onex_setup_effect.test_action_feedback_omn26620 import (
    _chip_in_place,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner, _type
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_local_servers import (
    _app as _servers_app,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_local_servers import (
    _rows,
)

# The event loop under a loaded test runner can be late by this much on its own;
# it is an allowance for the harness, not for the TUI.
_SCHEDULING = 0.15
# The slow-job rule of 2026-12-05 (tui_design.yaml feedback.slow_seconds).
_RULE_SECONDS = 0.4
_PROVIDER_SECONDS = 3.0
_TABLE_SECONDS = 1.0


async def _chip_after_press(monkeypatch: pytest.MonkeyPatch) -> float:
    """Seconds from pressing a slow action to the busy chip on the hint line."""
    the_app = _feedback_app(fail=False)
    async with the_app.run_test(size=(120, 34), notifications=True) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "model")
        assert not the_app.screen.query("#job-chip")
        cast(sup.Backend, the_app._runner).delay = 5.0
        loop = asyncio.get_running_loop()
        pressed = loop.time()
        await pilot.press("t")
        while not _chip_in_place(the_app):
            assert loop.time() - pressed < 6.0, "no busy chip while the action ran"
            await pilot.pause(0.02)
        return loop.time() - pressed


async def test_a_slow_action_shows_the_busy_chip_by_the_threshold(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC2: shown by 0.4 s plus one frame, never later. The limit is the rule's
    own number, not the configured one, so raising slow_seconds fails here."""
    most = _RULE_SECONDS + tui_design().spinner.frame_seconds
    shown = await _chip_after_press(monkeypatch)
    assert shown <= most + _SCHEDULING, (
        f"busy chip after {shown:.2f}s, rule is {most:.2f}s"
    )


class _SlowProvider(_Runner):
    """The provider's model list takes 3 seconds, as a slow hosted API does."""

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("models", "list"):
            await asyncio.sleep(_PROVIDER_SECONDS)
        return await super().capture(argv, stdin)


async def _table_after_open(*, start_up_reads: bool = True) -> float:
    """Seconds from opening /model, after start-up has read the setup, to a filled table."""
    runner = _SlowProvider([], by_command={("models", "list"): _rows()})
    app = _servers_app(runner)
    async with app.run_test(size=(170, 46)) as pilot:
        started = time.monotonic()
        while start_up_reads and runner.calls.count(("models", "list", "--json")) < 1:
            assert time.monotonic() - started < 5.0, "start-up never read the setup"
            await pilot.pause(0.05)
        # The start-up read is under way; let it land before the user opens the tab.
        await pilot.pause(_PROVIDER_SECONDS + 0.5)
        await _type(pilot, "/model")
        opened = time.monotonic()
        await pilot.press("enter")
        while True:
            tables = app.screen.query("#models")
            if (
                tables
                and not tables.first().loading
                and tables.first().query_one(DataTable).row_count > 0
            ):
                return time.monotonic() - opened
            assert time.monotonic() - opened < _PROVIDER_SECONDS + 5.0, "no table"
            await pilot.pause(0.05)


async def test_the_model_table_shows_within_a_second_with_a_slow_provider() -> None:
    """AC3: filled from the start-up read, not from a new 3-second read."""
    shown = await _table_after_open()
    assert shown < _TABLE_SECONDS, f"table after {shown:.2f}s with a 3 s provider"


async def test_without_the_start_up_read_the_table_waits_for_the_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC3's control: when the start-up read of the selection fails, the first
    tab reads the provider again and the table takes its 3 seconds, so the
    1-second check above can fail."""
    original = cli_tui.OnexTui.load_selection
    seen = 0

    async def start_up_read_fails(self: cli_tui.OnexTui) -> object:
        nonlocal seen
        seen += 1
        if seen == 1:
            raise RuntimeError("the start-up read is skipped for this control")
        return await original(self)

    monkeypatch.setattr(cli_tui.OnexTui, "load_selection", start_up_read_fails)
    shown = await _table_after_open(start_up_reads=False)
    assert shown >= _TABLE_SECONDS, f"table after {shown:.2f}s with no start-up read"
