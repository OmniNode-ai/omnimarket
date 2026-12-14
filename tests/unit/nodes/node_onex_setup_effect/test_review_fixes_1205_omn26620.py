"""What three independent reviews of the 2026-12-05 work found (OMN-26620,
operator: "verify thrice, no mistakes"). Each was reproduced before its fix.

  F1  capabilities wrap in a 100 to 130 column window: the name kept 30 cells
      and the capabilities gave way, against "capabilities on one line"
      (approved 2026-12-05); a long id folds instead.
  F2  the picker's bottom line says "Nothing ticked yet" before any change
      when the provider has no saved model, and again after tick and untick.
  F3  ctrl+k on the Providers page is taken by the search box (Textual's
      "delete to the end"), so the key the footer names does nothing there.
  F4  the delegation switch's "Reading the new state" step never spins while
      the state is read: the read ran under "Turning on the onex plugin".
  F5  (not changed) Claude Code found gone when the switch turns on: the
      steps fold and the Install sentence says why, whole (W3-W5 of
      test_delegation_walk); a failed check line pushed it out at 80x24.
  F6  the Dashboard's Tokens tile counts a day it could not measure as 0.
  F7  a theme that declares a selected-row tint words cannot be read on
      keeps that tint (the words were fitted to another one).
"""

from __future__ import annotations

import asyncio
from datetime import date

import pytest
from textual.color import Color

from omnimarket.nodes.node_onex_setup_effect import cli_tui
from omnimarket.nodes.node_onex_setup_effect.cli_dashboard_page import week_tiles
from omnimarket.nodes.node_onex_setup_effect.cli_theme import legible
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_usage import ModelTuiDay
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.selection_screen_support import (
    lines_of,
    text_of,
)
from tests.unit.nodes.node_onex_setup_effect.test_delegation_switching_1205_omn26620 import (
    _SIZE as _DELEGATION_SIZE,
)
from tests.unit.nodes.node_onex_setup_effect.test_delegation_switching_1205_omn26620 import (
    _hold_a_switch,
    _ready,
    _spins,
    _steps,
)
from tests.unit.nodes.node_onex_setup_effect.test_picker_columns_1205_omn26620 import (
    _FAILED,
    _LONG,
    _NOVA,
    _shown,
)
from tests.unit.nodes.node_onex_setup_effect.test_provider_picker_omn26620 import (
    _picker,
)

__all__ = ["offline"]
offline = sup.offline
pytestmark = [pytest.mark.unit, pytest.mark.timeout(150)]


def _row(made, rows, model: str) -> list[str]:
    """The row's lines, found by the start of its name (it folds early)."""
    key = next(k for k in rows.rows if str(k.value).endswith("\t" + model))
    lines = [text_of(line) for line in lines_of(made, rows)]
    first = next(i for i, line in enumerate(lines) if model[:8] in line)
    return lines[first : first + rows.rows[key].height]


@pytest.mark.parametrize("size", [(100, 40), (120, 30)])
async def test_capabilities_stay_on_one_line_in_narrower_windows(size) -> None:
    """F1: every row's capabilities on one of its lines, whole."""
    async with _picker(size) as (pilot, made, table, _):
        await _shown(pilot, table)
        rows = table.query_one("#mt-rows")
        for model, caps in (
            (_FAILED, "tools, reason, vision, json"),
            (_NOVA, "tools, reason, vision, files"),
            (_LONG, "tools, reason, vision"),
        ):
            lines = _row(made, rows, model)
            assert any(caps in line for line in lines), (size, model, lines)
        lines = _row(made, rows, _FAILED)
        assert "● Not working" in lines[0], (size, lines)


async def test_no_bottom_line_before_a_change_with_nothing_saved() -> None:
    """F2."""
    async with _picker((150, 44), existing=False) as (pilot, made, table, _):
        await sup.settle(pilot)
        assert not table.ticked
        view = made.screen.query_one("#basket-view")
        said = str(made.screen.query_one("#basket").render())
        assert not view.display, said
        rows = table.query_one("#mt-rows")
        rows.focus()
        await pilot.press("space")
        await sup.settle(pilot)
        assert view.display
        await pilot.press("space")
        await sup.settle(pilot)
        assert not view.display, str(made.screen.query_one("#basket").render())


async def test_ctrl_k_changes_the_key_from_the_providers_search() -> None:
    """F3: the search box holds the keyboard, and ctrl+k still changes the key."""
    app = sup.app()
    async with app.run_test(size=(140, 44)) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "config")
        search = app.screen.query_one("#provider-search")
        search.focus()
        await pilot.press("o", "p", "e", "n", "left")
        await sup.settle(pilot)
        await pilot.press("ctrl+k")
        await sup.settle(pilot)
        assert type(app.screen).__name__ == "KeyScreen", sup.screen_text(app)


async def test_the_read_step_runs_while_the_state_is_read() -> None:
    """F4: the command has run; the one spinner is on "Reading the new state"."""
    the_app = sup.app(delegation="off")
    async with the_app.run_test(size=_DELEGATION_SIZE) as pilot:
        vars(the_app)["claude_code"] = _ready()
        await sup.start(pilot)
        await sup.command(pilot, "delegation")
        await sup.settle(pilot)

        async def ran(_argv) -> tuple[int, str, str]:
            return 0, "{}", ""

        gate = asyncio.Event()
        real = the_app._refresh_status

        async def held() -> None:
            await gate.wait()
            await real()

        vars(the_app._runner)["capture"] = ran
        vars(the_app)["_refresh_status"] = held
        await pilot.press("space")
        await pilot.pause(tui_design().feedback.slow_seconds + 0.5)
        steps = _steps(the_app)
        gate.set()
        await sup.settle(pilot)
    spinning = [s for s in steps if _spins(s)]
    read = cli_tui._say("deleg_step_read")
    assert len(spinning) == 1, steps
    assert read in spinning[0], steps


def test_a_day_not_measured_is_not_zero_tokens() -> None:
    """F6: like Saved and Spent, a week with an unmeasured day says so."""
    days = [
        ModelTuiDay(day=date(2026, 12, 4), tasks=3, tokens=None),
        ModelTuiDay(day=date(2026, 12, 5), tasks=2, tokens=1200),
    ]
    tiles = {
        name: figure for name, _, figure, _, _ in week_tiles(days, say=cli_tui._say)
    }
    assert tiles["tokens"] == cli_tui._say("config_not_measured"), tiles
    measured = [ModelTuiDay(day=date(2026, 12, 5), tasks=2, tokens=1200)]
    tiles = {
        name: figure for name, _, figure, _, _ in week_tiles(measured, say=cli_tui._say)
    }
    assert tiles["tokens"] == "1.2k", tiles


def _ratio(one: str, two: str) -> float:
    def lum(c: Color) -> float:
        def part(v: int) -> float:
            s = v / 255
            return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

        return 0.2126 * part(c.r) + 0.7152 * part(c.g) + 0.0722 * part(c.b)

    a, b = sorted((lum(Color.parse(one)), lum(Color.parse(two))), reverse=True)
    return (a + 0.05) / (b + 0.05)


def test_a_declared_tint_words_cannot_read_on_is_replaced() -> None:
    """F7: onex-dark told to paint its selected row in its own light blue."""
    theme = tui_design().theme.model_copy(update={"select_tint": "#60A5FA"})
    made = legible(theme)
    assert made.select_tint, made
    assert made.select_tint.upper() != "#60A5FA", made.select_tint
    assert _ratio(made.foreground, made.select_tint) >= 4.5, made.select_tint
    assert legible(made) == made


async def test_ctrl_s_after_a_failed_switch_shows_no_old_steps() -> None:
    """R2-1: the hidden ctrl+s save starts no steps, so none of a failed
    switch's steps come back with a spinner that never stops."""
    failed = tui_design().glyphs.failed
    the_app = sup.app(delegation="off")
    async with the_app.run_test(size=_DELEGATION_SIZE) as pilot:
        gate = await _hold_a_switch(pilot, the_app, said=failed + " not switched")
        gate.set()
        await sup.settle(pilot, 12)
        assert any(s.startswith(failed) for s in _steps(the_app)), _steps(the_app)
        await pilot.press("ctrl+s")
        await sup.settle(pilot, 12)
        steps = _steps(the_app)
    assert not steps, steps


async def test_every_step_shows_in_a_small_window() -> None:
    """R2-2: 80x24 with recent tasks: no step is scrolled out of sight."""
    the_app = sup.app(delegation="off")
    async with the_app.run_test(size=(80, 24)) as pilot:
        gate = await _hold_a_switch(pilot, the_app)
        box = the_app.screen.query_one("#dsays")
        steps = _steps(the_app)
        hidden = box.max_scroll_y
        gate.set()
        await sup.settle(pilot)
    assert len(steps) == 3, steps
    assert hidden == 0, hidden


async def test_an_open_task_says_no_enter(monkeypatch: pytest.MonkeyPatch) -> None:
    """R2-7: with a past task open, the footer names no key that does nothing;
    back on the list it says enter open again."""
    from omnimarket.nodes.node_onex_setup_effect.cli_shell import HintLine

    task = cli_tui.PastTask(
        at=None,
        prompt="a past task",
        answer="its answer",
        model="m",
        ok=True,
        saved_usd=None,
    )
    monkeypatch.setattr(cli_tui, "read_history", lambda: (task,))
    the_app = sup.app()
    async with the_app.run_test(size=(140, 40)) as pilot:
        await sup.start(pilot)
        await sup.command(pilot, "resume")
        await pilot.press("down", "enter")
        await sup.settle(pilot)
        opened = str(the_app.screen.query(HintLine).first().render())
        await pilot.press("escape")
        await sup.settle(pilot)
        listed = str(the_app.screen.query(HintLine).first().render())
    assert "its answer" not in listed
    assert "enter" not in opened, opened
    assert "enter open" in listed, listed


def test_folding_counts_wide_letters_in_cells() -> None:
    """R2-9: a line of wide letters is no wider than the room."""
    from rich.cells import cell_len

    from omnimarket.nodes.node_onex_setup_effect.cli_model_page import fold

    for value in ("模型模型模型模型模型.example", "模型" * 9, "ab模型cd模型ef"):
        lines = fold(value, 8)
        assert all(cell_len(line) <= 8 for line in lines), lines
        assert "".join(lines).replace(" ", "") == value.replace(" ", ""), lines


def test_the_waiting_mark_comes_from_the_design_file() -> None:
    """R2-10: glyphs live in tui_design.yaml; the model holds no fallback."""
    from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import (
        ModelTuiDelegation,
    )

    assert ModelTuiDelegation.model_fields["step_waiting"].is_required()


async def test_onex_light_paints_its_own_page() -> None:
    """Operator 2026-12-06 (current vs proposed approved): onex-light paints
    its own white page and light panels, so it reads in a dark terminal too."""
    the_app = sup.app()
    async with the_app.run_test(size=(100, 30)) as pilot:
        await sup.start(pilot, "onex-light")
        found = the_app.get_css_variables()
    assert found["background"].upper() == "#FFFFFF", found["background"]
    assert found["surface"].upper() == "#F4F5F8", found["surface"]
    assert found["panel"].upper() == "#F4F5F8", found["panel"]
