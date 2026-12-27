# SPDX-FileCopyrightText: 2026 OmniNode.ai Inc.
# SPDX-License-Identifier: MIT
"""OMN-26620, operator request 2026-12-06 (E5, "make it animated"): the
welcome's motion, run by cli_welcome_motion.

Failure modes this catches:
  M1  the timer never starts: Motion is on and the welcome shows, yet no
      frame follows another.
  M2  the timer runs with Motion off: a frame advances, or the screen is not
      the still drawing the welcome has without motion.
  M3  it runs while the welcome is hidden (a task was sent), while the input
      has text, or while another page is open; or a frame fired after the app
      closed raises.
  M4  a frame moves or reflows text, changes a part's size, or overflows the
      screen at 80x24 or 120x40.
  M5  the Motion switch is not saved beside the other settings, not restored
      at the next start, or does not stop the timer when turned off.
  M6  a step already done pulses its border, the next step never pulses, or
      the setup arrows do not light one at a time in turn.
"""

from __future__ import annotations

import json
import re
from typing import Any

import pytest
from textual.widgets import Button

from omnimarket.nodes.node_onex_setup_effect.cli_feedback import NotificationStore
from omnimarket.nodes.node_onex_setup_effect.cli_tui import (
    ModelTuiStatus,
    OnexTui,
    SettingsScreen,
)
from omnimarket.nodes.node_onex_setup_effect.models.model_tui_design import tui_design
from tests.unit.nodes.node_onex_setup_effect import dplus_support as sup
from tests.unit.nodes.node_onex_setup_effect.dplus_support import (
    command,
    offline,
    one,
    screen_lines,
    settle,
    start,
)
from tests.unit.nodes.node_onex_setup_effect.test_onex_tui import _root

__all__ = ["offline"]

pytestmark = [pytest.mark.unit, pytest.mark.timeout(120)]

QWEN = "Qwen3.8-27B"
#: The parts f25's welcome draws, by widget id.
PARTS = ("#guide-wrap", "#guide", "#diagram-title", "#diagram", "#prompt")


@pytest.fixture(autouse=True)
def saved(tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Each test keeps its switches in its own file."""
    path = tmp_path / "tui-notifications.json"
    monkeypatch.setattr(NotificationStore, "_path", staticmethod(lambda: path))
    return path


def _home(
    models: int = 2, model: str | None = QWEN, delegation: str = "hook"
) -> OnexTui:
    async def status() -> ModelTuiStatus:
        return ModelTuiStatus(
            model=model,
            models=models,
            delegation=delegation,
            hooks={"prompt_hook": "installed"} if delegation == "hook" else {},
            signed_in=True,
            account="sample.person@example.test",
        )

    async def load_usage() -> Any:
        return sup.no_usage()

    the_app = OnexTui(
        root=_root, runner=sup.Backend(), load_status=status, load_usage=load_usage
    )
    # Amended 2026-12-23 (OMN-26620 AC200: the motion ends after some seconds):
    # these tests are about its frames, so its clock stands still.
    the_app.welcome_motion.clock = lambda: 0.0
    return the_app


def _cells(the_app: OnexTui) -> list[list[tuple[str, str]]]:
    """Every cell of the main screen: its character and its whole style."""
    rows = []
    for strip in the_app.screen_stack[0]._compositor.render_strips():
        row: list[tuple[str, str]] = []
        for segment in strip:
            row.extend((char, str(segment.style)) for char in segment.text)
        rows.append(row)
    return rows


def _welcome(the_app: OnexTui) -> list[list[tuple[str, str]]]:
    """The cells of the setup guide and the flow, their rule lines included."""
    top = one(the_app, "#guide-wrap").region.y
    return _cells(the_app)[top : one(the_app, "#diagram").region.bottom]


def _held(the_app: OnexTui) -> None:
    """Hold the real timer so each frame is the test's own; the motion stays on."""
    timer = the_app.welcome_motion._timer
    assert timer is not None, "Motion is on and the welcome shows, but no timer runs"
    timer.pause()


async def _frame(the_app: OnexTui, pilot: Any) -> None:
    the_app.welcome_motion.advance()
    await settle(pilot, 2)


# M1 ---------------------------------------------------------------------------


async def test_m1_the_timer_starts_and_advances_frames() -> None:
    the_app = _home()
    async with the_app.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        assert the_app.welcome_motion.running
        tick, drawn = the_app.welcome_motion.frame, screen_lines(the_app)
        for _ in range(600):  # a busy computer draws it a little later
            await pilot.pause(0.05)
            if screen_lines(the_app) != drawn:
                break
        assert the_app.welcome_motion.frame > tick
        assert screen_lines(the_app) != drawn


def test_m1_one_loop_of_the_dot_takes_about_two_seconds() -> None:
    seconds = tui_design().welcome.diagram.pulse_seconds
    assert 1.6 <= 14 * seconds <= 2.4, seconds


# M2 ---------------------------------------------------------------------------


async def test_m2_motion_off_runs_no_timer_and_draws_the_still_welcome(
    saved: Any,
) -> None:
    assert NotificationStore.save(True)
    assert NotificationStore.save_motion(False)
    the_app = _home()
    async with the_app.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        assert not the_app.welcome_motion.running
        tick, first = the_app.welcome_motion.frame, _welcome(the_app)
        await pilot.pause(0.8)
        assert the_app.welcome_motion.frame == tick
        assert _welcome(the_app) == first
        # The still flow keeps its dot on the junction (E4), no arrow lit.
        diagram = one(the_app, "#diagram")
        lines = screen_lines(the_app)
        rows = lines[diagram.region.y : diagram.region.bottom]
        dot = tui_design().glyphs.dot_on
        assert [i for i, row in enumerate(rows) if dot in row] == [4], rows


async def test_m2_turning_motion_off_leaves_the_same_still_screen() -> None:
    still = _home()
    async with still.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        still.welcome_motion.set_on(False)
        await settle(pilot, 2)
        reference = _welcome(still)
    assert NotificationStore.save_motion(True)
    moving = _home()
    async with moving.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        _held(moving)
        for _ in range(5):
            await _frame(moving, pilot)
        assert _welcome(moving) != reference, "frame 5 already looks still"
        assert moving.welcome_motion.set_on(False)
        await settle(pilot, 2)
        assert not moving.welcome_motion.running
        assert _welcome(moving) == reference


# M3 ---------------------------------------------------------------------------


async def test_m3_a_sent_task_hides_the_welcome_and_stops_the_timer() -> None:
    the_app = _home()
    async with the_app.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        assert the_app.welcome_motion.running
        the_app._finish_welcome()
        await settle(pilot, 2)
        assert not the_app.welcome_motion.running
        tick = the_app.welcome_motion.frame
        the_app.welcome_motion.advance()
        await pilot.pause(0.5)
        assert the_app.welcome_motion.frame == tick


async def test_m3_text_in_the_input_pauses_the_frames() -> None:
    the_app = _home()
    async with the_app.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        await pilot.press("a")
        await settle(pilot, 2)
        tick = the_app.welcome_motion.frame
        await pilot.pause(0.6)
        assert the_app.welcome_motion.frame == tick
        await pilot.press("backspace")
        await pilot.pause(0.6)
        assert the_app.welcome_motion.frame > tick, "the frames never came back"


async def test_m3_another_page_pauses_the_frames() -> None:
    the_app = _home()
    async with the_app.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        await command(pilot, "settings")
        assert the_app.screen is not the_app.screen_stack[0]
        tick = the_app.welcome_motion.frame
        await pilot.pause(0.6)
        assert the_app.welcome_motion.frame == tick


async def test_m3_a_frame_after_the_app_closed_does_nothing() -> None:
    the_app = _home()
    async with the_app.run_test(size=(120, 40)) as pilot:
        await start(pilot)
    the_app.welcome_motion.advance()
    assert not the_app.welcome_motion.running


# M4 ---------------------------------------------------------------------------


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
async def test_m4_frames_never_move_text_or_change_a_size(
    size: tuple[int, int],
) -> None:
    design = tui_design()
    moving = {
        design.glyphs.dot_on,
        design.drawing.line,
        design.drawing.junction,
        design.drawing.branch,
        " ",
    }
    the_app = _home(models=0, model=None, delegation="off")
    async with the_app.run_test(size=size) as pilot:
        await start(pilot)
        _held(the_app)

        def regions() -> dict[str, Any]:
            return {
                name: w.region
                for name in PARTS
                for w in the_app.screen_stack[0].query(name)
            }

        first, sizes = [line.rstrip() for line in screen_lines(the_app)], regions()
        for _ in range(30):
            await _frame(the_app, pilot)
            now = [line.rstrip() for line in screen_lines(the_app)]
            assert len(now) == len(first) == size[1]
            assert regions() == sizes
            for before, after in zip(first, now, strict=True):
                assert len(before) == len(after), (before, after)
                assert len(after) <= size[0]
                changed = {(p, q) for p, q in zip(before, after, strict=True) if p != q}
                assert all({p, q} <= moving for p, q in changed), changed
        screen = the_app.screen_stack[0]
        assert screen.max_scroll_y == 0
        assert one(the_app, "#prompt").region.bottom <= size[1]


# M5 ---------------------------------------------------------------------------


def _settings(the_app: OnexTui) -> SettingsScreen:
    assert isinstance(the_app.screen, SettingsScreen)
    return the_app.screen


def _press(the_app: OnexTui) -> None:
    button = one(the_app, "#settings-motion")
    assert isinstance(button, Button)
    button.press()


async def test_m5_the_settings_switch_is_saved_and_restored(saved: Any) -> None:
    assert NotificationStore.save(False)  # the switch already in the file
    the_app = _home()
    async with the_app.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        assert the_app.welcome_motion.running, "Motion is on by default"
        await command(pilot, "settings")
        shown = _settings(the_app).shown_text()
        # Amended 2026-12-06 (OMN-26620, screen review R1-16)
        assert re.search(r"Motion\s+On", shown), shown
        assert "Turn motion off" in shown, shown
        _press(the_app)
        await settle(pilot, 4)
        assert not the_app.welcome_motion.running
        shown = _settings(the_app).shown_text()
        # Amended 2026-12-06 (OMN-26620, screen review R1-16)
        assert re.search(r"Motion\s+Off", shown), shown
        assert "Turn motion on" in shown, shown
    assert json.loads(saved.read_text()) == {"desktop": False, "motion": False}
    again = _home()
    async with again.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        assert not again.welcome_motion.on
        assert not again.welcome_motion.running
        await command(pilot, "settings")
        _press(again)
        await settle(pilot, 4)
        await pilot.press("escape")
        await settle(pilot, 4)
        assert again.welcome_motion.running
    assert json.loads(saved.read_text()) == {"desktop": False, "motion": True}


# M6 ---------------------------------------------------------------------------


async def _card_styles(
    status: dict[str, Any], frames: int = 24
) -> tuple[list[set[str]], list[set[str]], list[list[str]]]:
    """Each card's top left corner style, and each arrow's, over ``frames``."""
    the_app = _home(**status)
    corners: list[set[str]] = [set(), set(), set(), set()]
    arrows: list[set[str]] = [set(), set(), set()]
    per_frame: list[list[str]] = []
    async with the_app.run_test(size=(120, 40)) as pilot:
        await start(pilot)
        _held(the_app)
        guide = one(the_app, "#guide").region
        for _ in range(frames):
            await _frame(the_app, pilot)
            rows = _cells(the_app)
            top = rows[guide.y]
            title = rows[guide.y + 1]
            at = [x for x, (char, _) in enumerate(top) if char == "╭"]
            assert len(at) == 4, "".join(c for c, _ in top)
            for index, x in enumerate(at):
                corners[index].add(top[x][1])
            ats = [
                x
                for x, (char, _) in enumerate(title)
                if char == tui_design().drawing.flow_arrow
            ]
            assert len(ats) == 3, "".join(c for c, _ in title)
            for index, x in enumerate(ats):
                arrows[index].add(title[x][1])
            per_frame.append([title[x][1] for x in ats])
    return corners, arrows, per_frame


async def test_m6_only_the_next_step_pulses() -> None:
    corners, _, _ = await _card_styles({"models": 2, "delegation": "off"})
    assert len(corners[2]) == 2, "step 3 (next, not done) never pulses"
    for index in (0, 1, 3):
        assert len(corners[index]) == 1, f"step {index + 1} pulses"


async def test_m6_no_card_pulses_once_every_step_is_done() -> None:
    corners, _, _ = await _card_styles({"models": 2, "delegation": "hook"})
    assert all(len(seen) == 1 for seen in corners), corners


async def test_m6_the_arrows_light_one_at_a_time_in_turn() -> None:
    _, arrows, per_frame = await _card_styles({"models": 2, "delegation": "hook"})
    assert all(len(seen) == 2 for seen in arrows), arrows
    order: list[int] = []
    for styles in per_frame:
        odd = [i for i, s in enumerate(styles) if styles.count(s) == 1]
        assert len(odd) == 1, styles  # exactly one lit
        if not order or order[-1] != odd[0]:
            order.append(odd[0])
    assert order[:4] in ([0, 1, 2, 0], [1, 2, 0, 1], [2, 0, 1, 2]), order
