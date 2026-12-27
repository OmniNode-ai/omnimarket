# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Polish of the current onex TUI from the operator's 2026-12-05 screenshots.

Failure modes, each with a case below:
  P1  saving a local model shows the same wait twice: a spinner on the note
      line ("Testing…") and a "saving" chip at the bottom right.
  P2  the wait does not say which model is being tested, or that it is a
      real task, so a long save looks stuck.
  P3  Models' details panel is 39 columns, so a local server's address
      wraps onto a second line at 180x46.
  P4  the Details fold their words before the layout gave the panel its
      width, and nothing folds them again, so the address stays wrapped in a
      panel that has room for it (OMN-26905, CI run 51440369568: a 54 column
      panel holding words folded for the 39 column one).
"""

from __future__ import annotations

import asyncio
import json

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_model_table import (
    ModelTable,
    entry_key,
)
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelPickScreen,
    ModelTuiSelection,
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    Backend,
    app,
    command,
    model_entry,
    offline,
    screen_text,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _wait_for_models
from tests.unit.nodes.node_onex_setup_effect.test_provider_add_window_omn26620 import (
    _FIRST,
    _enter,
)

__all__ = ["offline"]
pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

_HOST = "model-server-01.lab.example.com:8112"
_ADDRESS = f"http://{_HOST}"
_MODEL = "Qwen3.8-27B"


class _SlowAdd(Backend):
    """``models add`` takes a while, as a real test task does."""

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("models", "add"):
            await asyncio.sleep(2.0)
        return await super().capture(argv, stdin)


def _waits(the_app) -> list[str]:
    """Every place on screen that shows a spinner frame."""
    frames = tuple(tui_design().spinner.frames)
    shown = [str(w.render()) for w in the_app.screen.query("#job-chip")]
    shown += screen_text(the_app).splitlines()
    return [s for s in shown if any(f"{frame} " in s for frame in frames)]


async def test_a_slow_local_save_shows_one_wait_that_names_the_model() -> None:
    """P1, P2."""
    backend = _SlowAdd()
    backend._by_command[("models", "discover")] = json.dumps({"models": [_MODEL]})
    backend._by_command[("models", "add")] = json.dumps(
        {"provider": "local", "status": "passed", "model": _MODEL}
    )
    made = app(
        backend, chosen=lambda: ModelTuiSelection(entries=(model_entry(_FIRST),))
    )
    async with made.run_test(size=(120, 34)) as pilot:
        await _enter(pilot, made, "local")
        made.screen.query_one("#ks-field").value = _ADDRESS
        await pilot.press("enter")
        await _wait_for_models(pilot)
        found = made.screen.query_one("#found", ModelTable)
        found.set_ticked([entry_key(e) for e in found.entries if e.model_id == _MODEL])
        await settle(pilot)
        await pilot.press("ctrl+s")
        await pilot.pause(1.0)

        waits = _waits(made)
        assert len(waits) == 1, waits
        assert _MODEL in waits[0], waits
        assert "real task" in waits[0], waits


def _local_first_app():
    """An app whose one model, tried first, runs on a local server."""
    local = model_entry("Qwen4-35B-A3B", provider="local", url=_ADDRESS)
    made = app(
        Backend(),
        chosen=lambda: ModelTuiSelection(
            entries=(local,), first=("local", "Qwen4-35B-A3B"), first_url=_ADDRESS
        ),
    )
    return made


async def test_the_models_details_keep_a_local_address_on_one_line() -> None:
    """P3."""
    made = _local_first_app()
    async with made.run_test(size=(180, 46)) as pilot:
        await start(pilot)
        await command(pilot, "model")
        await settle(pilot, 12)
        shown = screen_text(made)
        assert any(_HOST in line for line in shown.splitlines()), shown


async def test_ac196_the_models_details_fold_again_when_their_width_changes() -> None:
    """P4: the layout can apply the panel's width after the words were folded."""
    local = model_entry(_MODEL, provider="local", url=_ADDRESS)
    made = app(
        Backend(),
        chosen=lambda: ModelTuiSelection(
            entries=(local,), first=("local", _MODEL), first_url=_ADDRESS
        ),
    )
    async with made.run_test(size=(180, 46)) as pilot:
        await start(pilot)
        await command(pilot, "model")
        await settle(pilot, 12)
        screen = made.screen
        assert isinstance(screen, ModelPickScreen)
        pair = screen.query_one("#pick")
        # The words folded while the panel was still its first, narrow width.
        pair.styles.grid_columns = "1fr 39"
        await settle(pilot, 12)
        screen._show_details()
        await settle(pilot, 12)
        narrow = screen_text(made)
        assert not any(_HOST in line for line in narrow.splitlines()), narrow
        # The panel gets its room; nothing else on the screen changes.
        pair.styles.grid_columns = "1fr 54"
        await settle(pilot, 12)
        wide = screen_text(made)
        assert any(_HOST in line for line in wide.splitlines()), wide


async def test_the_models_details_fold_again_when_their_width_changes() -> None:
    """P3. A width read before the layout settled does not stay on screen."""
    made = _local_first_app()
    async with made.run_test(size=(180, 46)) as pilot:
        await start(pilot)
        await command(pilot, "model")
        await settle(pilot, 12)
        text = made.screen.query_one("#model-text")
        text.styles.width = 30
        await settle(pilot, 4)
        made.screen._show_details()  # the read that lands while it is narrow
        await settle(pilot, 4)
        assert not any(_HOST in line for line in screen_text(made).splitlines())
        text.styles.width = None
        await settle(pilot, 8)
        shown = screen_text(made)
        assert any(_HOST in line for line in shown.splitlines()), shown
