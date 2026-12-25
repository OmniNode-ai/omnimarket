"""OMN-26620: a new user's first minutes, and keys pressed while a tab opens
(real-terminal sweep, 2026-11-25).

  F1  the first tab waits for the setup read (seconds): keys pressed meanwhile
      are lost or land on the wrong screen; Esc then /delegation opens nothing.
  F2  a tab opened while the setup is read never fills in when the read lands.
  F3  a task typed with no model set up runs, and prints an internal error
      code, a file path and an exit code.
  F4  the Model tab tells a user already in the tabs to "Type /config".
  F5  /metering on a new install says "Could not read your usage", as if
      something were broken, when nothing has been delegated yet.
"""

from __future__ import annotations

import asyncio

import pytest
from click.testing import CliRunner
from textual.widgets import DataTable, Static

from omnimarket.cli.cli_metering import metering_command
from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    DelegationScreen,
    ModelPickScreen,
    ModelTuiStatus,
    OnexTui,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.tui_output import OutputPane
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import (
    _root,
    _Runner,
    _selected_rows,
    _type,
)

# A tab that never opens hangs rather than fails: each test has a deadline.
pytestmark = pytest.mark.timeout(30)


async def _status_two() -> ModelTuiStatus:
    return ModelTuiStatus(models=2, delegation="off")


def _gated_app(gate: asyncio.Event) -> OnexTui:
    """An app whose setup read waits for ``gate``, like a slow CLI."""
    app = OnexTui(
        root=_root,
        runner=_Runner([], by_command=_selected_rows(connection=False)),
        load_status=_status_two,
    )
    original = app.load_selection

    async def slow():
        await gate.wait()
        return await original()

    app.load_selection = slow
    return app


async def _settle(pilot, times: int = 4) -> None:
    for _ in range(times):
        await pilot.pause()


async def test_a_tab_opens_at_once_and_keys_work_while_the_setup_is_read() -> None:
    """F1."""
    gate = asyncio.Event()
    app = _gated_app(gate)
    async with app.run_test(size=(120, 36)) as pilot:
        await _type(pilot, "/model")
        await pilot.press("enter")
        await _settle(pilot)
        assert isinstance(app.screen, ModelPickScreen), app.screen
        assert app.screen.query_one("#models").loading
        await pilot.press("tab")
        await _settle(pilot)
        assert isinstance(app.screen, DelegationScreen), app.screen
        gate.set()


async def test_esc_then_another_command_while_the_setup_is_read() -> None:
    """F1: /dashboard, Esc, /delegation."""
    gate = asyncio.Event()
    app = _gated_app(gate)
    async with app.run_test(size=(120, 36)) as pilot:
        await _type(pilot, "/dashboard")
        await pilot.press("enter")
        await _settle(pilot, 2)
        await pilot.press("escape")
        await _settle(pilot, 2)
        await _type(pilot, "/delegation")
        await pilot.press("enter")
        await _settle(pilot)
        assert isinstance(app.screen, DelegationScreen), app.screen
        gate.set()


async def test_the_open_tab_fills_in_when_the_read_lands() -> None:
    """F2."""
    import time

    gate = asyncio.Event()
    app = _gated_app(gate)
    async with app.run_test(size=(120, 36)) as pilot:
        await _type(pilot, "/model")
        await pilot.press("enter")
        await _settle(pilot)
        gate.set()
        table = app.screen.query_one("#models")
        deadline = time.monotonic() + 10.0
        while table.loading:
            assert time.monotonic() < deadline, "selection_read never cleared loading"
            await pilot.pause(0.05)
        assert table.query_one(DataTable).row_count > 0
        note = str(app.screen.query_one("#pnote", Static).render())
        assert cli_tui._say("nothing_set_up") not in note, note


async def test_a_task_with_no_model_set_up_says_so_and_runs_nothing() -> None:
    """F3."""
    import time

    async def none_set_up() -> ModelTuiStatus:
        return ModelTuiStatus(models=0, delegation="off")

    runner = _Runner([])
    app = OnexTui(root=_root, runner=runner, load_status=none_set_up)
    async with app.run_test(size=(120, 36)) as pilot:
        await _settle(pilot)
        await _type(pilot, "hello there")
        await pilot.press("enter")
        await _settle(pilot)
        shown = " ".join(
            "".join(segment.text for segment in strip)
            for strip in app.screen._compositor.render_strips()
        )
        # Amended 2026-12-23 (OMN-26620 AC191): Providers opens itself and, once it has
        # read what is set up, says the task is kept; no hint has to name /config.
        note = app.screen.query_one("#note", Static)
        deadline = time.monotonic() + 10.0
        while not str(note.render()) and time.monotonic() < deadline:
            await pilot.pause(0.05)
        said = " ".join(str(note.render()).split())
    assert not [call for call in runner.calls if call[:1] == ("delegate",)], (
        runner.calls
    )
    assert "ONEX_CORE" not in shown
    assert said == tui_design().words["providers_task_kept"], shown


def test_the_model_tab_points_to_the_config_tab() -> None:
    """F4."""
    words = cli_tui._say("nothing_set_up")
    assert "Type /config" not in words, words
    # AC67 renamed the Config tab to Providers.
    # Amended 2026-12-06 (OMN-26620, operator ruling: /config and /model only): the menu and every hint name /config and /model, not /providers or /models.
    assert "on Providers (/config)" in words, words


def test_the_cli_refusal_on_a_new_install_reads_as_never_used(tmp_path) -> None:
    """F5: the real CLI's answer when nothing was ever delegated."""
    result = CliRunner().invoke(
        metering_command, ["--db", str(tmp_path / "absent.sqlite")]
    )
    assert result.exit_code != 0
    assert cli_tui.metering_never_used(result.output)
    assert not cli_tui.metering_never_used("database is locked")


async def test_metering_on_a_new_install_says_no_usage_yet(tmp_path) -> None:
    """F5."""
    refusal = (
        CliRunner()
        .invoke(metering_command, ["--db", str(tmp_path / "absent.sqlite")])
        .output
    )
    runner = _Runner([], code=1, errors=refusal)
    app = OnexTui(root=_root, runner=runner, load_status=_status_two)
    async with app.run_test(size=(120, 36)) as pilot:
        await _type(pilot, "/metering")
        await pilot.press("enter")
        await _settle(pilot, 8)
        # AC206: it prints the numbers under the prompt, or says there are none.
        assert len(app.screen_stack) == 1, app.screen
        said = " ".join(app.query_one("#output", OutputPane).blocks[-1].plain.split())
    assert cli_tui._say("problem_metering") not in said, said
    assert cli_tui._say("metering_empty") in said, said
