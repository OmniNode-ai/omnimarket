# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""Delegation tab, mockup page 6 (OMN-26620 AC12).

Failure modes this suite is written against (enumerated before the code):
  D1  Claude Code's switch does not show the state: ON when on, OFF when off
      (OMN-26688, operator 2026-11-26: "i want toogle button").
  D2  the one-line explanation is missing or is an old sentence.
  D3  an agent has more than one control, or there is a Save button or the
      old Turn on / Turn off words (operator 2026-11-26: "one button").
  D4  the Hook line shows when nothing is wrong, or does not show when
      delegation is on and Claude Code lacks the hook.
  D5  (retired 2026-11-26: the tab has no models list; test_delegation_agents
      A2 checks it stays off.)
  D6  Space or a click does not switch at once, or waits for a Save.
  D8  a switch that failed leaves the toggle showing the state it did not
      reach.
  D7  a failed save shows the raw cause (errno, path, exception, env name).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from omnimarket.nodes.node_onex_setup_effect.cli_toggle import ToggleSwitch
from tests.unit.nodes.node_onex_setup_effect import tabs_redesign_support as sup
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _Runner

pytestmark = pytest.mark.unit


def _line(text: str, needle: str) -> str:
    for line in text.splitlines():
        # The page's subtitle names Claude Code too (review R1).
        if needle in line and "hand tasks" not in line:
            return line
    raise AssertionError(f"no line holds {needle!r}:\n{text}")


async def _text(size: tuple[int, int], **kwargs: object) -> str:
    app = sup.app(**kwargs)
    async with app.run_test(size=size) as pilot:
        await sup.open_tab(pilot, app, "delegation")
        return sup.screen_text(app)


@pytest.mark.parametrize("size", sup.SIZES)
async def test_the_toggle_shows_the_state(size: tuple[int, int]) -> None:
    """D1."""
    on = _line(await _text(size), "\u2588\u2588\u2588\u2588")  # the switch's knob
    assert "ON" in on, on
    assert "OFF" not in on, on
    off = _line(
        await _text(size, delegation="off", hooks={"prompt_hook": "missing"}),
        "\u2588\u2588\u2588\u2588",
    )
    assert "OFF" in off, off


@pytest.mark.parametrize("size", sup.SIZES)
async def test_one_line_explanation(size: tuple[int, int]) -> None:
    """D2."""
    # AC76 wraps the explanation at the compact width.
    app = sup.app()
    async with app.run_test(size=size) as pilot:
        await sup.open_tab(pilot, app, "delegation")
        text = sup.screen_text(app)
        about = " ".join(str(app.screen.query_one("#hooks-title").render()).split())
    # Amended 2026-12-06 (OMN-26620, operator: plain plugin words)
    assert about == "Claude Code sends tasks to your models through the onex plugin."
    for old in (
        "Delegation runs through one hook",
        "Claude Code is the fallback",
        "Planning and review stay in Claude.",
        "Small, clear tasks",
    ):
        assert old not in text, (old, text)


@pytest.mark.parametrize("size", sup.SIZES)
async def test_one_toggle_and_no_save(size: tuple[int, int]) -> None:
    """D3."""
    app = sup.app()
    async with app.run_test(size=size) as pilot:
        await sup.open_tab(pilot, app, "delegation")
        switches = [switch.name for switch in app.screen.query(ToggleSwitch)]
        claude = app.screen.query_one("#dturn", ToggleSwitch).name
        buttons = [button.id for button in app.screen.query("#deleg Button")]
        saves = list(app.screen.query("#dsave"))
        text = sup.screen_text(app)
    assert len(switches) == len(set(switches)) == 1, switches
    assert claude == "claude_code", claude
    assert buttons == [], buttons  # review R9: Esc closes, no Close button
    assert saves == [], saves
    for old in ("Turn on", "Turn off", "ctrl+s", "press Save"):
        assert old not in text, (old, text)


@pytest.mark.parametrize("size", sup.SIZES)
async def test_hook_line_only_when_something_is_wrong(size: tuple[int, int]) -> None:
    """D4."""
    # Amended 2026-12-06 (OMN-26620, operator: plain plugin words): the line is the onex plugin's.
    on = await _text(size)
    assert "! not installed" not in on, on
    off = await _text(size, delegation="off", hooks={"prompt_hook": "missing"})
    assert "! not installed" not in off, off
    broken = _line(
        await _text(size, hooks={"prompt_hook": "missing"}), "! not installed"
    )
    assert "onex plugin" in broken, broken
    assert "Hook" not in broken, broken


@pytest.mark.parametrize("how", ["space", "click"])
async def test_space_or_a_click_switches_at_once(how: str) -> None:
    """D6: the flip sends `delegation off` with no Save pressed."""
    run = _Runner([])
    app = sup.app(run)
    async with app.run_test(size=(140, 40)) as pilot:
        await sup.open_tab(pilot, app, "delegation")
        if how == "space":
            await pilot.press("space")
        else:
            await pilot.click("#dturn")
        await sup.settle(pilot, 25)
        text = sup.screen_text(app)
    assert ("delegation", "off", "--json") in run.calls, run.calls
    assert "press Save to apply" not in text, text


async def test_a_failed_switch_shows_the_state_it_stayed_in() -> None:
    """D8."""
    run = _Runner([], code=1, errors="Error: could not change the settings")
    app = sup.app(run)
    async with app.run_test(size=(140, 40)) as pilot:
        await sup.open_tab(pilot, app, "delegation")
        await pilot.press("space")
        await sup.settle(pilot, 25)
        toggle = app.screen.query_one("#dturn", ToggleSwitch)
        label = toggle.drawn.plain
        on = toggle.has_class("-on")
    assert "ON" in label, label
    assert "OFF" not in label, label
    assert on


@pytest.mark.parametrize("size", sup.SIZES)
async def test_no_raw_error_on_screen_when_saving_fails(
    size: tuple[int, int], tmp_path: Path
) -> None:
    """AC9, D7."""
    run = _Runner([], code=1, errors=f"Error: {sup.raw_text(tmp_path)}")
    app = sup.app(run)
    async with app.run_test(size=size) as pilot:
        await sup.open_tab(pilot, app, "delegation")
        await pilot.press("space")  # switches at once (D6)
        await sup.settle(pilot, 25)
        text = sup.screen_text(app)
        note = str(app.screen.query_one("#dnote").render())
    sup.assert_no_raw(text, tmp_path)
    # AC66 gives a plain next action in the warning.
    # Amended 2026-12-06 (OMN-26620, operator report and screen review R1: one plain sentence, the switch agrees) (R1-03)
    assert "onex could not turn off the onex plugin in Claude Code." in " ".join(
        note.split()
    ), note
