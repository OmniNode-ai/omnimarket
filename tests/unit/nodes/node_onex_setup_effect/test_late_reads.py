# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""AC7: a late read never undoes a newer one.

Failure modes:
- LR1: a slow start-up status read lands after a newer one and overwrites the status bar.
- LR2: a late identical model list clears the ticks made meanwhile.
- LR3: Enter in the URL field searches at once, but the typing-scheduled search still runs.
- LR4: a read ends after onex closed its screens and its line raises (OMN-23393).
"""

from __future__ import annotations

import asyncio
import json

import pytest
from textual.pilot import Pilot
from textual.widgets import Input, Static

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_model_table import entry_key
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiStatus,
    OnexTui,
    SetupScreen,
    StatusStore,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
    tui_design,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _Runner,
    _wait_for_models,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui_local_servers import (
    _app,
    _open,
    _rows,
)

pytestmark = pytest.mark.unit

_FOUND = json.dumps({"status": "ready", "models": ["llama3.2"]})


def _discovers(runner: _Runner) -> int:
    return sum(1 for call in runner.calls if call[:2] == ("models", "discover"))


async def _config_on_local(pilot: Pilot[int], app: OnexTui) -> SetupScreen:
    await _open(pilot, "/config")
    screen = app.screen
    assert isinstance(screen, SetupScreen)
    screen.query_one("#provider").value = "local"
    await pilot.pause()
    screen.query_one("#url").value = "http://vllm.test:8000"
    await pilot.pause()
    return screen


async def test_a_slow_first_status_read_never_overwrites_a_newer_one() -> None:
    """LR1."""
    release = asyncio.Event()
    reads = 0

    async def load() -> ModelTuiStatus:
        nonlocal reads
        reads += 1
        if reads == 1:
            await release.wait()
            return ModelTuiStatus(model="Old-Model", models=1, delegation="off")
        return ModelTuiStatus(model="New-Model", models=2, delegation="hook")

    app = OnexTui(load_status=load)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await app._refresh_status()  # the read after an action
        release.set()
        for _ in range(6):
            await pilot.pause()
        assert reads == 2
        assert app._status.model == "New-Model"
        assert "New-Model" in str(app.query_one("#status", Static).render())
    assert StatusStore.load().model == "New-Model"


async def test_a_late_identical_list_keeps_the_ticks() -> None:
    """LR2."""
    runner = _Runner(
        [],
        by_command={
            ("models", "list"): _rows(),
            ("models", "discover"): _FOUND,
        },
    )
    app = _app(runner)
    async with app.run_test(size=(170, 46)) as pilot:
        screen = await _config_on_local(pilot, app)
        await _wait_for_models(pilot)
        table = screen.query_one("#found")
        keys = [entry_key(e) for e in table.entries]
        assert keys
        table.set_ticked(keys)
        await screen._fetch(
            screen.query_one("#note", Static),
            screen._provider(),
            screen._source(),
        )
        assert [entry_key(e) for e in table.ticked] == keys


async def test_enter_in_the_url_field_replaces_the_pending_search() -> None:
    """LR3."""
    runner = _Runner(
        [],
        by_command={
            ("models", "list"): _rows(),
            ("models", "discover"): _FOUND,
        },
    )
    app = _app(runner)
    async with app.run_test(size=(170, 46)) as pilot:
        screen = await _config_on_local(pilot, app)
        url: Input = screen.query_one("#url")
        url.focus()
        await pilot.press("enter")
        await _wait_for_models(pilot)
        assert _discovers(runner) == 1, runner.calls


class _SlowDiscoverRunner(_Runner):
    """A runner whose discovery stays in flight until the test lets it finish."""

    def __init__(self, by_command: dict[tuple[str, ...], str]) -> None:
        super().__init__([], by_command=by_command)
        self.release = asyncio.Event()

    async def capture(
        self, argv: tuple[str, ...], stdin: str | None = None
    ) -> tuple[int, str, str]:
        if argv[:2] == ("models", "discover"):
            self.calls.append(argv)
            await self.release.wait()
            return 0, _FOUND, ""
        return await super().capture(argv, stdin)


async def test_enter_while_the_same_search_is_in_flight_starts_no_second_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LR4: the typing-scheduled search fired before Enter (a loaded runner)."""
    design = tui_design().model_copy(update={"auto_find_seconds": 0.01})
    monkeypatch.setattr(cli_tui, "tui_design", lambda: design)
    runner = _SlowDiscoverRunner({("models", "list"): _rows()})
    app = _app(runner)
    async with app.run_test(size=(170, 46)) as pilot:
        screen = await _config_on_local(pilot, app)
        for _ in range(100):  # the scheduled search starts and stays in flight
            if _discovers(runner):
                break
            await pilot.pause(0.05)
        assert _discovers(runner) == 1, runner.calls
        screen.query_one("#url", Input).focus()
        await pilot.press("enter")
        await pilot.pause(0.1)
        runner.release.set()
        await pilot.pause(0.3)
        assert _discovers(runner) == 1, runner.calls


async def test_a_line_written_after_onex_closed_is_dropped() -> None:
    """LR4."""

    async def load() -> ModelTuiStatus:
        return ModelTuiStatus(model="New-Model", models=1, delegation="off")

    app = OnexTui(load_status=load)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
    assert app._write("late") == "late"
